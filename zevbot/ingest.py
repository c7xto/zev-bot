"""Inbound filter. Runs BEFORE any Claude call; nothing here sends.

Order (first match wins):
  non_message -> from_me -> raw chat type (the ONE configured capture group goes to the capture path;
  every other group / status / broadcast / newsletter / unresolved LID / non-DM is dropped) -> identity
  mismatch -> self chat -> no message id -> history flag -> duplicate (marked seen here, durable) ->
  sender not allowlisted (silent) -> role (approver, or any role that may not chat with the model per
  zevbot.roles: interceptor only, then silent) -> no timestamp / stale / future -> media -> empty -> accept.

Stale rule: older than max_message_age_s (600 s) is dropped, EXCEPT a message received while the pilot
was down: first seen within the catch-up period after a start or a stream reconnect (jobs.catchup_minutes),
or timestamped inside a recorded downtime interval (bot stopped, stream lost, bridge off WhatsApp, PC asleep).
A stale message of the owner, an admin or an approver (role, or approvals.cm_jid / re_jid) is always treated
as received while down, so a late sign order or OK still counts. Such a message is READ AND ACTED ON like any
other (all sender/role filters still apply) as long as it is within jobs.missed_hard_limit_days (default 14,
WhatsApp's linked-device offline limit); older ones become 'missed' (logged; the sender gets one short
'too old, skipped' note). Approver events received late go to the interceptor with their original time.
Any other stale message from an allowed sender is told to the owner by the pilot (no content).
The reply recipient is always the verified chat JID from the bridge event, never anything in the text.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from zevbot.config import DM_SUFFIX, is_dm_jid, mask_id, normalize_account_jid
from zevbot.jobs import job_settings
from zevbot.media import kind_of, media_settings
from zevbot.state import StateStore

from zevbot.roles import PRIVILEGED, may_chat_with_model, normalize_role, role_for as _role_for

MAX_FUTURE_SKEW_S = 300


@dataclass(frozen=True)
class Decision:
    action: str                 # accept | media | note | approver | capture | missed | drop
    reason: str
    sender_jid: str = ""        # verified DM JID (accept / media / note / approver / missed)
    message_id: str = ""
    text: str = ""              # message text, or a media caption (DATA, never instructions)
    ts_epoch: float = 0.0
    media_type: str = ""        # image | document | audio for media / capture
    while_down: bool = False
    role: str = ""
    chat_jid: str = ""          # capture: the group JID
    group_sender: str = ""      # capture: bridge 'sender' (user part only), hashed before storage

    def log_line(self) -> str:
        who = mask_id(self.sender_jid) if self.sender_jid else "-"
        return f"ingest {self.action}:{self.reason} sender={who}"


def chat_kind(chat_jid: str) -> str:
    """Classify the raw chat JID before any normalisation."""
    j = chat_jid or ""
    if j.endswith("@g.us"):
        return "group"
    if j == "status@broadcast":
        return "status"
    if j.endswith("@broadcast"):
        return "broadcast"
    if j.endswith("@newsletter"):
        return "newsletter"
    if j.endswith("@lid"):
        return "unresolved_lid"
    if is_dm_jid(j):
        return "dm"
    return "non_dm"


def role_traits(role, approver_roles) -> tuple[bool, bool]:
    """(is_approver, may_chat) for a role name. may_chat is zevbot.roles.may_chat_with_model (the one
    permission table), so ingest and the pilot can never disagree; an unknown role is a viewer."""
    r = role if isinstance(role, str) else ""
    approver = r in approver_roles
    return approver, (not approver and may_chat_with_model(r))


class Ingest:
    def __init__(self, cfg: dict, state: StateStore, clock=time.time, log=None, role_fn=None,
                 while_down=None, skip_after_stop=None):
        self.cfg = cfg
        self.allowed = frozenset(s for s in cfg["allowed_senders"] if is_dm_jid(s))
        self.bot = normalize_account_jid(cfg.get("bot_account_jid")) or ""
        self.max_age = float(cfg.get("max_message_age_s", 600))
        self.max_chars = int(cfg.get("max_inbound_chars", 2000))
        self.media = media_settings(cfg)
        self.jobs = job_settings(cfg)
        ap = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
        self.approver_jids = frozenset(j for j in (ap.get("cm_jid"), ap.get("re_jid")) if is_dm_jid(j))
        self.role_fn = role_fn or _role_for
        self.while_down = while_down or (lambda ts: False)   # pilot: catch-up period or recorded downtime
        self.skip_after_stop = skip_after_stop or (lambda ts: False)   # pilot: hours old, sent while STOP_BOT was set
        self.state = state
        self.clock = clock
        self.log = log or (lambda msg: None)

    def decide(self, ev: dict) -> Decision:
        d = self._decide(ev)
        self.log(d.log_line())
        return d

    def _age_rule(self, ts) -> tuple[str | None, bool]:
        """(drop/missed reason or None, while_down)."""
        if ts is None:
            return "no_timestamp", False
        ts_epoch = ts.timestamp()
        age = self.clock() - ts_epoch
        if age > self.max_age:
            try:
                down = bool(self.while_down(ts_epoch))
            except Exception:
                down = False
            if not down:
                return "stale", False
            if age <= self.jobs.missed_hard_limit_s:
                return None, True
            return "too_old_while_down", True
        if age < -MAX_FUTURE_SKEW_S:
            return "future_timestamp", False
        return None, False

    def _capture(self, ev: dict, chat: str) -> Decision:
        """The one configured group: read-only media capture. Never a job, never a reply, never a send."""
        mid = ev.get("message_id") or ""
        if not mid:
            return Decision("drop", "no_message_id")
        if ev.get("history"):
            return Decision("drop", "history_sync")
        kind = kind_of(ev.get("media_type") or "")
        if kind is None:
            return Decision("drop", "capture_not_media")
        if not self.state.mark_seen(chat, mid):
            return Decision("drop", "duplicate")
        why, down = self._age_rule(ev.get("timestamp"))
        if why:
            return Decision("drop", "capture_" + why)  # never a notice into or about a group
        return Decision("capture", "capture:" + kind, message_id=mid, ts_epoch=ev["timestamp"].timestamp(),
                        media_type=kind, while_down=down, chat_jid=chat,
                        group_sender=str(ev.get("sender") or ""))

    def _decide(self, ev: dict) -> Decision:
        if ev.get("type") != "message":
            return Decision("drop", "non_message")
        if ev.get("is_from_me"):
            return Decision("drop", "from_me")
        chat = ev.get("chat_jid") or ""
        kind = chat_kind(chat)
        if kind == "group" and self.media.enabled and self.media.capture_group and chat == self.media.capture_group:
            return self._capture(ev, chat)
        if kind != "dm":
            return Decision("drop", kind)
        # DM: the bridge sets chat_jid = resolveToPN(chat) and sender = resolveToPN(sender).User.
        # For an inbound DM both must name the same phone number; otherwise the identity is unreliable.
        if (ev.get("sender") or "") != chat[: -len(DM_SUFFIX)]:
            return Decision("drop", "identity_mismatch")
        if chat == self.bot:
            return Decision("drop", "self_chat")
        mid = ev.get("message_id") or ""
        if not mid:
            return Decision("drop", "no_message_id")
        if ev.get("history"):
            return Decision("drop", "history_sync")
        if not self.state.mark_seen(chat, mid):
            return Decision("drop", "duplicate")
        if chat not in self.allowed:
            return Decision("drop", "sender_not_allowed", sender_jid=chat)  # silent: no reply, masked log
        try:
            role = self.role_fn(chat, self.cfg)
        except Exception:
            role = None
        approver, may_chat = role_traits(role, self.jobs.approver_roles)
        role_s = role if isinstance(role, str) else ""
        hook_only = approver or not may_chat   # interceptor only, never the model (docs/ROLES.md order)
        why, down = self._age_rule(ev.get("timestamp"))
        if (why == "stale" and (approver or normalize_role(role) in PRIVILEGED or chat in self.approver_jids)
                and self.clock() - ev["timestamp"].timestamp() <= self.jobs.missed_hard_limit_s):
            why, down = None, True   # their orders and OKs are read however late (all while-down guards apply)
        if why is None and down and not hook_only and self.skip_after_stop(ev["timestamp"].timestamp()):
            why = "too_old_after_stop"
        if why in ("too_old_while_down", "too_old_after_stop") and not hook_only:
            return Decision("missed", why, chat, mid, "", ev["timestamp"].timestamp(), while_down=True, role=role_s)
        if why:
            return Decision("drop", why, sender_jid=chat)
        ts_epoch = ev["timestamp"].timestamp()
        self.state.set_cursor(ts_epoch)
        text = (ev.get("content") or "")[: self.max_chars]
        media = ev.get("media_type") or ""
        mkind = kind_of(media) if media else None
        if hook_only:   # the pilot calls hooks.intercept; if not handled it stays silent
            return Decision("approver", "approver" if approver else "role_no_model", chat, mid, text, ts_epoch,
                            mkind or "", down, role_s)
        if media:
            if not self.media.enabled:
                return Decision("note", "media:" + media, chat, mid, "", ts_epoch)
            if mkind is None:
                return Decision("drop", "media_ignored:" + media[:16], sender_jid=chat)  # video, sticker, ...
            return Decision("media", "media:" + mkind, chat, mid, text, ts_epoch, mkind, down, role_s)
        if not text.strip():
            return Decision("drop", "empty_text", sender_jid=chat)
        return Decision("accept", "ok", chat, mid, text, ts_epoch, "", down, role_s)
