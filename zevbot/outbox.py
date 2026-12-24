"""The single send path. Every reply, note and test message goes through Outbox.

Live sending happens only if ALL of these hold, checked in this order just before each send:
  send_enabled      SEND_ENABLED is exactly True (snapshot taken at construction)
  dry_run_off       DRY_RUN is exactly False (snapshot taken at construction)
  kill_switch       no STOP_BOT file in the repo root and ZEVBOT_KILL != "1" (also checked at enqueue)
  recipient_allowed exact JID in allowed_recipients, a plain DM JID, not the bot itself
  not_expired       origin message younger than max_message_age_s
  (pacing)          live only: a random 1-3 s gap (send_pacing_s) since the last send to the same chat; a send
                    inside the gap is held and goes out by pump() (human-like pacing, never dropped)
  rate_limit        < rate_limit.max attempts in the last rate_limit.window_s (persisted, all recipients)
  recipient_rate    < rate_limit.per_recipient_max attempts to this recipient in the last
                    rate_limit.per_recipient_window_s (persisted; default = the global limit)
  daily_cap         < daily_cap attempts in the last 24 h (persisted)
  bridge_connected  GET /api/health reports connected and logged_in
  linked_account    bridge's linked account (whatsapp.db, read-only) == bot_account_jid, re-read every
                    linked_recheck_s; fails closed when it cannot be determined
Otherwise the item goes to DryRunTransport (out/dry_run.jsonl, masked recipient, no network) or is
blocked. A send whose outcome is uncertain (timeout, 5xx, crash mid-send) is marked 'unknown' and is
never retried automatically.

RATE LIMITS DEFER, THEY DO NOT DROP: an item stopped only by rate_limit / recipient_rate is held ('deferred',
at most rate_limit.max_deferred items) and pump() hands it to the transport once the window allows, in order per
recipient (a new item never overtakes a held one for the same recipient).

FAIR DRAIN (rate_limit.fair, default on): held items are drained ROUND-ROBIN across recipients, not oldest-first
overall, so two people using the bot at once interleave instead of one waiting for the other's whole gate pass.
Each free slot goes to the recipient served LEAST RECENTLY, in recency buckets of one rate window (never served =
first); inside a bucket an approval-flow head (origin 'approvals' or class 'approver': CM / RE asks, the pass) goes
ahead of a chat reply, then the least recent, then whoever waited longest. Only the
ORDER changes: every item still passes every gate (global rate limit, recipient_rate, daily cap with its
cap_notice slot, pacing, the compare-and-set commit point), so the volume per minute and per day is exactly what
it was. Measured (tests/zevbot/test_fair_outbound.py): no flow finishes later, several finish sooner; one message
of the busiest person can wait longer (worst seen 101 s vs 59.5 s). fair=false restores the old drain.
Every other gate is checked again at that moment: the daily cap, kill switch and the bridge gates
still block. A held item expires held_max_age_s (default 1800 s, never less than max_message_age_s) after its
origin time; it then ends 'failed' (expired_while_held) and its sender gets the failure note below.

HELD ITEMS SURVIVE A RESTART: the text of a queued or held reply is saved in the state db (pending table, .sessions/,
gitignored; recipient as a keyed hash only). After a restart restore_pending() puts it back in the held queue (the
recipient mapped back through the allow-list) or, past held_max_age_s, settles it 'failed' so the sender gets the
note. NEVER TWICE: the saved text is deleted in the same transaction that marks the row 'sending', before the
network call (StateStore.mark_sending), and that mark is a compare-and-set (only a queued / deferred row can be
claimed): when two processes hold the same item (the pilot and the watchdog share the db) exactly one sends, the
other settles it 'taken' in memory and never touches the row. Only rows still 'deferred' are restored, never the
watchdog's own alerts (its Outbox runs with persist_held=False; the pilot's startup recovery skips its rows). Held
FILE sends are not saved (they become 'failed' at the next start: the owner gets the line). A saved text of the same
step that says something was sent is then not resent either (its recipient gets the failure note instead).

BRIDGE DOWN: a reply blocked only because the bridge was down or disconnected (bridge_connected:* or
no_bridge_client) gets the same failure note as a failed send once the bridge is healthy again.

DAILY CAP NOTICE: when the owner is configured, one slot of daily_cap is kept for the owner notice: normal sends
stop at daily_cap - 1. The first send blocked by the cap queues ONE line to the owner (cap_notice), which may use
that last slot, so the total never exceeds daily_cap. At most one notice per 24 h (state db flag cap_notice_at,
set before it is queued, so a restart never repeats it). The cap itself is never raised.

FAILURE NOTES: notify_failures() tells the recipient of a reply whose delivery ended 'unknown' or 'failed'
ONE line ("My last reply may not have arrived. Please ask again.", in their language) once the bridge is
healthy again: one line per recipient per batch of failures (and at most one per failure_note.min_interval_s),
only for replies younger than failure_note.max_age_s. Approver / scheduled sends never notify their
recipient: the owner gets one line instead. The note itself is a normal text through every gate and never
triggers another note.

FILE SENDS (POST /api/send with media_path) pass every gate above plus a recipient CLASS and file rules:
  reply      the verified sender of the job; origin 'model' (only through zevbot.jobs.JobFiles, which takes
             a file id, never a path) or 'engine'
  approver   PDF only; origin 'approvals' only (the approvals engine); recipient also in
             files.approver.recipients. Never reachable from model output.
  scheduled  origin 'scheduler' only; recipient also in files.scheduled.recipients
  request    the verified sender of the job; origin 'files' (zevbot.filereq: an owner / admin file request,
             a copy of a file from files.request_roots); default cap 64 MiB
  The file must be a regular file under paths.out_dir/<recipient key>/ (keyed hash), reached without any
  symlink/junction or '..', resolving (realpath) inside that folder; extension on the class allow-list;
  size within the class cap (and the bridge's 64 MiB); a sanitised file name (the recipient sees it).
  The checks run at enqueue AND again right before the send. DryRun records the exact payload with the
  recipient masked and the file NAME only.
"""
from __future__ import annotations

import json
import os
import random
import re
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from zevbot import profile as P
from zevbot.bridge import (BRIDGE_MEDIA_CAP, DRY_RUN, MAX_DELIVERY_TIMEOUT_S, SENT, BridgeClient, BridgeError,
                          SendResult, bind_exposure, read_linked_account, send_media_payload, send_payload)
from zevbot.media import inside_repo
from zevbot.config import OUT, REPO, is_dm_jid, mask_id, normalize_account_jid, resolve_repo_path
from zevbot.filereq import accounts_path
from zevbot.state import StateStore

STOP_FILE = REPO / "STOP_BOT"
DAY_S = 24 * 3600

FILE_CLASSES = ("reply", "approver", "scheduled", "request")
CLASS_ORIGINS = {"reply": frozenset({"model", "engine", "approvals_requester"}), "approver": frozenset({"approvals"}),
                 "scheduled": frozenset({"scheduler"}), "request": frozenset({"files", "watch"})}
SENDER_CLASSES = frozenset({"reply", "request"})      # sent to the verified sender of the job (no recipient list)
# Text messages may name a class too (approvals engine): reply = the sender of the message being handled or
# the requester of that pass; approver / scheduled = only recipients listed in files.<class>.recipients.
TEXT_CLASS_ORIGINS = {"reply": frozenset({"model", "engine", "approvals", "approvals_requester", "watch"}), "approver": frozenset({"approvals"}),
                      "scheduled": frozenset({"scheduler"})}
CLASS_HARD_EXT = {"approver": frozenset({"pdf"})}       # config can never widen these
DEFAULT_FILE_RULES = {
    "reply": {"extensions": ["pdf", "docx", "xlsx", "jpg", "png"], "max_bytes": 16 << 20},
    "approver": {"extensions": ["pdf"], "max_bytes": 16 << 20, "recipients": []},
    "scheduled": {"extensions": ["docx", "pdf"], "max_bytes": 16 << 20, "recipients": []},
    # file requests (zevbot.filereq): an owner / admin asked for a file from files.request_roots; a COPY is sent
    "request": {"extensions": ["pdf", "xlsx", "xlsm", "xls", "docx", "doc", "dwg", "jpg", "jpeg", "png", "zip"],
                "max_bytes": 64 << 20, "recipients": []},
}
# One line after a reply may have been lost (sender's language); the owner's line for approver / scheduled sends.
FAILURE_TEXT = {"en": "⚠️ My last reply may not have arrived. Please ask again.",
                "ar": "⚠️ ربما لم يصل ردي الأخير. "
                      "يرجى السؤال مرة أخرى."}
CAP_NOTICE_TEXT = ("⚠️ {bot} reached its daily send cap ({cap} messages in 24 h). Replies are blocked until "
                   "older sends age out. This is the only notice about it for 24 h.")
CAP_NOTICE_KLASS = "cap_notice"


def cap_notice_text(cap) -> str:
    """The daily-cap notice to the owner, with the bot's name from the profile."""
    return CAP_NOTICE_TEXT.format(bot=P.notice_name(), cap=cap)


# a text of this kind is never resent when the file of the same step was lost in a restart
CLAIMS_SENT = re.compile(r"\b(?:sent|attached)\b|📤|with the RE|تم إرسال|عند المهندس المقيم", re.I)
PRIO_KLASS = "approval_flow"      # a saved held text that drains first (fair drain)
OWNER_FAILURE_TEXT = {"en": "⚠️ An approval file may not have reached the approver. Please check.",
                      "ar": "⚠️ ربما لم يصل ملف الموافقة إلى المعتمد. يرجى التحقق."}
SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,98}\.[a-z0-9]{1,5}$")


def sanitize_file_name(name: str, ext: str) -> str:
    """Helper for engines writing drafts: a name the outbox accepts (letters, digits, space, _ . -)."""
    stem = re.sub(r"[^A-Za-z0-9 _.-]", "_", str(name or "")).strip(" ._") or "file"
    stem = re.sub(r"\.{2,}", ".", stem)[:80]
    return f"{stem}.{str(ext).lower().lstrip('.')}"


def file_settings(cfg: dict) -> dict:
    """{'out_dir': Path|None, 'reason', 'delivery_timeout_s', 'classes': {cls: {extensions, max_bytes,
    recipients}}}. Files are OFF unless paths.out_dir is set and lies outside the Git repo."""
    f = cfg.get("files") if isinstance(cfg.get("files"), dict) else {}
    classes = {}
    for cls, d in DEFAULT_FILE_RULES.items():
        c = f.get(cls) if isinstance(f.get(cls), dict) else {}
        exts = c.get("extensions", d["extensions"])
        exts = frozenset(str(e).lower().lstrip(".") for e in exts) if isinstance(exts, list) else frozenset()
        if cls in CLASS_HARD_EXT:
            exts &= CLASS_HARD_EXT[cls]
        try:
            cap = int(c.get("max_bytes", d["max_bytes"]))
        except (TypeError, ValueError):
            cap = d["max_bytes"]
        rec = c.get("recipients", [])
        rec = frozenset(r for r in rec if isinstance(r, str) and is_dm_jid(r)) if isinstance(rec, list) else frozenset()
        classes[cls] = {"extensions": exts, "max_bytes": max(0, min(cap, BRIDGE_MEDIA_CAP)), "recipients": rec}
    try:
        dt = max(1, min(int(f.get("delivery_timeout_s", 60)), MAX_DELIVERY_TIMEOUT_S))
    except (TypeError, ValueError):
        dt = 60
    od = (cfg.get("paths") or {}).get("out_dir")
    out_dir, reason = None, "out_dir_missing"
    if isinstance(od, str) and od.strip():
        cand = resolve_repo_path(od)
        out_dir, reason = (None, "out_dir_inside_repo") if inside_repo(cand) else (cand, "ok")
    return {"out_dir": out_dir, "reason": reason, "delivery_timeout_s": dt, "classes": classes}


def kill_switch_active(stop_file: Path | str | None = None) -> bool:
    if any(os.environ.get(n, "").strip() == "1" for n in ("ZEVBOT_KILL",)):
        return True
    return Path(stop_file or STOP_FILE).exists()


def live_flags(cfg: dict) -> bool:
    return cfg.get("SEND_ENABLED") is True and cfg.get("DRY_RUN") is False


def mask_secret(text: str) -> str:
    """The would-be text of a secret card for the dry-run journal: no code on disk (the 🔑 row and any long digit run)."""
    out = re.sub(r"(?m)^🔑.*$", "🔑 ••••", str(text))
    return re.sub(r"\d{4,}", "••••", out)


class DryRunTransport:
    """Writes the exact would-be POST /api/send body (recipient masked) to a JSONL file. No network."""
    real = False

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else OUT / "dry_run.jsonl"
        self.records: list[dict] = []

    def send_text(self, recipient: str, text: str, key: str, verdict: str) -> SendResult:
        payload = send_payload(recipient, text)
        payload["recipient"] = mask_id(payload["recipient"])
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "endpoint": "POST /api/send",
               "payload": payload, "idempotency_key": key, "verdict": verdict}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.records.append(rec)
        return SendResult(DRY_RUN, None, "dry_run")

    def send_file(self, recipient: str, path: Path, caption: str, key: str, verdict: str, klass: str) -> SendResult:
        payload = send_media_payload(mask_id(recipient), Path(path).name, caption)  # file NAME only
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "endpoint": "POST /api/send",
               "payload": payload, "idempotency_key": key, "verdict": verdict, "class": klass}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.records.append(rec)
        return SendResult(DRY_RUN, None, "dry_run")


class BridgeTransport:
    real = True

    def __init__(self, client: BridgeClient, delivery_timeout_s: int = 60):
        self.client = client
        self.delivery_timeout_s = delivery_timeout_s

    def send_text(self, recipient: str, text: str, key: str, verdict: str) -> SendResult:
        return self.client.send_text(recipient, text)

    def send_file(self, recipient: str, path: Path, caption: str, key: str, verdict: str, klass: str) -> SendResult:
        return self.client.send_media(recipient, str(path), caption, self.delivery_timeout_s)


NETWORK_GATES = ("bridge_connected", "linked_account")   # gates that call the bridge

class Outbox:
    def __init__(self, cfg: dict, state: StateStore, bridge: BridgeClient | None = None, linked_reader=None,
                 clock=time.time, stop_file: Path | str | None = None, dry_run_path: Path | str | None = None,
                 log=None, exposure_check=None, persist_held: bool = True):
        """persist_held=False: held texts stay in memory only (the watchdog's short-lived Outbox: its alerts must
        never be resumed by a pilot that starts while it drains)."""
        self.persist_held = persist_held
        self.gate = None          # pilot: (recipient, klass, origin) -> reason | None; a per-contact reply mode holds it
        # Snapshots: nothing later (config edits, message text, Claude output) can flip these.
        self._send_enabled = cfg.get("SEND_ENABLED")
        self._dry_run = cfg.get("DRY_RUN")
        self.live = self._send_enabled is True and self._dry_run is False
        self.bot = normalize_account_jid(cfg.get("bot_account_jid"))
        # The bot is compared in normalised form on both sides (a ':device' suffix must not slip through).
        self.allowed = frozenset(r for r in cfg.get("allowed_recipients", [])
                                 if is_dm_jid(r) and self.bot is not None and normalize_account_jid(r) != self.bot)
        port = int((cfg.get("bridge") or {}).get("port", 8080))
        self.exposure_check = exposure_check or (lambda: bind_exposure(port))
        self._exposure: tuple[bool, str] = (False, "exposure_not_checked")
        self._exposure_at: float | None = None
        self.max_age = float(cfg.get("max_message_age_s", 600))
        try:
            self.held_max_age = max(self.max_age, float(cfg.get("held_max_age_s", 1800)))
        except (TypeError, ValueError):
            self.held_max_age = max(self.max_age, 1800.0)
        self.max_chars = int(cfg.get("max_reply_chars", 1000))
        rl = cfg.get("rate_limit") or {}
        self.rate_max, self.rate_window = int(rl.get("max", 5)), float(rl.get("window_s", 60))
        prm = rl.get("per_recipient_max")
        self.rcpt_max = int(prm) if prm is not None else self.rate_max
        self.rcpt_window = float(rl.get("per_recipient_window_s", self.rate_window))
        self.max_deferred = int(rl.get("max_deferred", 500))
        self.fair = rl.get("fair", True) is not False
        pc = cfg.get("send_pacing_s", [1.0, 3.0])
        try:
            lo, hi = (float(pc[0]), float(pc[1])) if isinstance(pc, (list, tuple)) and len(pc) == 2 else (1.0, 3.0)
        except (TypeError, ValueError):
            lo, hi = 1.0, 3.0
        self.pacing = (max(0.0, min(lo, hi)), max(0.0, lo, hi))
        self._rng = random.Random()
        fn_ = cfg.get("failure_note") if isinstance(cfg.get("failure_note"), dict) else {}
        self.failure_note_max_per_hour = int(fn_.get("max_per_hour", 10))
        self._notes_sent: list[float] = []
        self.owner = cfg.get("owner_jid") if is_dm_jid(cfg.get("owner_jid")) else None
        fn = cfg.get("failure_note") if isinstance(cfg.get("failure_note"), dict) else {}
        self.failure_note_on = fn.get("enabled", True) is not False
        self.notice_interval_s = float(fn.get("min_interval_s", 600))
        self.failure_note_max_age_s = float(fn.get("max_age_s", 3600))
        self._noticed: dict[str, float] = {}
        self.lang_fn = None          # jid -> 'en' | 'ar' (set by the pilot); None = English
        self.daily_cap = int(cfg.get("daily_cap", 100))
        cn = cfg.get("cap_notice") if isinstance(cfg.get("cap_notice"), dict) else {}
        self.cap_notice_on = self.owner is not None and cn.get("enabled", True) is not False and self.daily_cap >= 2
        self.recheck_s = float(cfg.get("linked_recheck_s", 300))
        data_dir = resolve_repo_path(cfg.get("bridge_data_dir", "bridge_data"))
        self.linked_reader = linked_reader or (lambda: read_linked_account(data_dir))
        self._linked: tuple[bool, str] = (False, "linked_not_checked")
        self._linked_at: float | None = None
        self.state = state
        self.bridge = bridge
        self.clock = clock
        self.stop_file = stop_file
        self.log = log or (lambda msg: None)
        self.files = file_settings(cfg)
        self.dry = DryRunTransport(dry_run_path)
        self.transport = (BridgeTransport(bridge, self.files["delivery_timeout_s"])
                          if (self.live and bridge is not None) else None)
        self.queue: list[dict] = []
        self.deferred: list[dict] = []   # held by the rate limit, oldest first
        self._lock = threading.RLock()   # job workers share one outbox

    # ---------- gates ----------
    def kill(self) -> bool:
        return kill_switch_active(self.stop_file)

    def recipient_ok(self, recipient) -> bool:
        return isinstance(recipient, str) and is_dm_jid(recipient) and recipient in self.allowed

    def linked_account(self) -> tuple[bool, str]:
        now = self.clock()
        if self._linked_at is None or now - self._linked_at >= self.recheck_s or now < self._linked_at:
            try:
                jid, why = self.linked_reader()
            except Exception as e:
                jid, why = None, f"linked_read_error:{type(e).__name__}"
            if jid is None or self.bot is None:
                self._linked = (False, why if jid is None else "bot_account_jid_invalid")
            else:
                ok = normalize_account_jid(jid) == self.bot
                self._linked = (ok, "ok" if ok else "linked_account_mismatch")
            self._linked_at = now
        return self._linked

    def bridge_connected(self) -> tuple[bool, str]:
        if self.bridge is None:
            return False, "no_bridge_client"
        try:
            h = self.bridge.health()
        except BridgeError as e:
            return False, str(e)
        if not h["connected"]:
            return False, "bridge_not_connected"
        if not h["logged_in"]:
            return False, "bridge_not_logged_in"
        return self.bind_loopback_only()

    def bind_loopback_only(self) -> tuple[bool, str]:
        """Bridge port must NOT accept connections on this machine's LAN addresses (cached, fail closed)."""
        now = self.clock()
        if self._exposure_at is None or now - self._exposure_at >= self.recheck_s or now < self._exposure_at:
            try:
                self._exposure = self.exposure_check()
            except Exception as e:
                self._exposure = (False, f"exposure_check_error:{type(e).__name__}")
            self._exposure_at = now
        return self._exposure

    def gate_report(self, recipient, origin_ts: float | None, full: bool = False) -> list[tuple[str, bool, str]]:
        """Ordered gate verdicts. Stops at the first failure unless full=True (diagnostics only:
        with full=True the bridge is contacted even when an earlier gate failed)."""
        out = []
        for name, fn in self._gate_checks(recipient, origin_ts, self.clock()):
            ok, why = fn()
            out.append((name, ok, why))
            if not ok and not full:
                break
        return out

    def user_cap(self) -> int:
        """The daily cap for normal sends: one slot is kept for the owner's cap notice when that is on."""
        return self.daily_cap - 1 if self.cap_notice_on else self.daily_cap

    def _cap_for(self, it: dict) -> int:
        return self.daily_cap if it.get("cap_notice") else self.user_cap()

    def _gate_checks(self, recipient, origin_ts: float | None, now: float, cap: int | None = None,
                     max_age: float | None = None) -> list:
        """(name, check) in order: local gates first, the bridge (NETWORK_GATES) last. cap / max_age: the item's
        own limits (the cap notice may use the kept slot; a held item may wait up to held_max_age_s)."""
        cap = self.user_cap() if cap is None else cap
        age = self.max_age if max_age is None else max_age
        return [
            ("send_enabled", lambda: (self._send_enabled is True, "ok" if self._send_enabled is True else "send_disabled")),
            ("dry_run_off", lambda: (self._dry_run is False, "ok" if self._dry_run is False else "dry_run_on")),
            ("kill_switch", lambda: (not self.kill(), "ok" if not self.kill() else "kill_switch")),
            ("recipient_allowed", lambda: (self.recipient_ok(recipient),
                                           "ok" if self.recipient_ok(recipient) else "recipient_not_allowed")),
            ("not_expired", lambda: (origin_ts is not None and now - origin_ts <= age,
                                     "ok" if origin_ts is not None and now - origin_ts <= age else "expired")),
            ("rate_limit", lambda: (self.state.attempts_since(now - self.rate_window) < self.rate_max,
                                    "ok" if self.state.attempts_since(now - self.rate_window) < self.rate_max
                                    else "rate_limited")),
            ("recipient_rate", lambda: self._recipient_rate_ok(recipient, now)),
            ("daily_cap", lambda: (self.state.attempts_since(now - DAY_S) < cap,
                                   "ok" if self.state.attempts_since(now - DAY_S) < cap else "daily_cap")),
            ("bridge_connected", self.bridge_connected),
            ("linked_account", self.linked_account),
        ]

    def _paced_ok(self, it: dict, now: float) -> bool:
        """Live only: at least a random send_pacing_s gap (default 1-3 s, drawn once per item) since the last
        attempt to this recipient, so consecutive messages to one chat never go out machine-gun fast."""
        lo, hi = self.pacing
        if hi <= 0:
            return True
        gap = it.setdefault("_gap", self._rng.uniform(lo, hi))
        last = self.state.recipient_last_attempt(self.state.hid(it["recipient"]))
        return last is None or not 0 <= now - last < gap

    def _recipient_rate_ok(self, recipient, now: float) -> tuple[bool, str]:
        if not isinstance(recipient, str):
            return False, "recipient_not_allowed"
        n = self.state.recipient_attempts_since(self.state.hid(recipient), now - self.rcpt_window)
        return (True, "ok") if n < self.rcpt_max else (False, "recipient_rate_limited")

    def _gated(self, recipient, klass, origin) -> bool:
        """True when the recipient's reply mode (set in the panel) holds this message. Fails open: a broken gate never
        stops the bot's other sends."""
        g = self.gate
        if g is None:
            return False
        try:
            return bool(g(recipient, klass, origin))
        except Exception:
            return False

    # ---------- queue ----------
    def enqueue(self, recipient, text, key: str, origin_ts: float | None, klass: str | None = None,
                origin: str | None = None) -> dict:
        """Queue a text (saved until its send begins, so a crash before that does not lose it).
        klass/origin are optional (plain replies omit them); when given they must match TEXT_CLASS_ORIGINS
        and a non-reply class also needs the recipient in files.<class>.recipients."""
        with self._lock:
            return self._enqueue(recipient, text, key, origin_ts, klass, origin)

    def _enqueue(self, recipient, text, key: str, origin_ts: float | None, klass=None, origin=None,
                 secret: bool = False) -> dict:
        item = {"key": key, "recipient": recipient, "text": text, "origin_ts": origin_ts,
                "status": "queued", "reason": ""}
        item["_gate"] = (klass, origin)      # what the reply-mode gate saw at enqueue; re-checked at delivery
        if klass == "approver" or origin in ("approvals", "approvals_requester"):
            item["_prio"] = True
        now = self.clock()
        if self.kill():
            reason = "kill_switch"
        elif self._gated(recipient, klass, origin):
            reason = "reply_mode_held"
        elif klass is not None and klass not in TEXT_CLASS_ORIGINS:
            reason = "class_unknown"
        elif klass is not None and origin not in TEXT_CLASS_ORIGINS[klass]:
            reason = f"class_origin_refused:{klass}"
        elif klass not in (None, "reply") and recipient not in self.files["classes"][klass]["recipients"]:
            reason = f"recipient_not_in_class:{klass}"
        elif not self.recipient_ok(recipient):
            reason = "recipient_not_allowed"
        elif not isinstance(text, str) or not text.strip():
            reason = "empty"
        elif len(text) > self.max_chars:
            reason = "too_long"
        elif not key:
            reason = "no_idempotency_key"
        elif origin_ts is None or now - origin_ts > self.max_age:
            reason = "expired"
        elif not self.state.outbox_insert(key, mask_id(recipient), "queued", f"text:{klass}" if klass else "",
                                          self.state.hid(recipient), f"text:{klass or ''}"):
            reason = "duplicate_key"
        else:
            reason = ""
        if reason:
            item.update(status="refused", reason=reason)
        else:
            self.queue.append(item)
            if self.persist_held and not secret:
                self._save_text(item)
        self.log(f"outbox enqueue {item['status']}:{reason or 'ok'} to={mask_id(recipient)}")
        return {k: v for k, v in item.items() if k != "text"}

    def send_secret(self, recipient, text, key: str, origin_ts: float | None) -> dict:
        """Deliver a one-time secret (a login-code card) NOW, inside the outbox lock, or not at all. It never goes through
        _hold / pending_put (so it is never queued, persisted or replayed) and no pump can take it between enqueue and
        send. A rate limit / pacing 'deferred' is DROPPED (status 'dropped'). -> the public item (status 'sent' /
        'dry_run' = delivered; anything else = not delivered)."""
        with self._lock:
            item = self._enqueue(recipient, text, key, origin_ts, secret=True)
            if item.get("status") != "queued":
                return item
            it = next(x for x in self.queue if x["key"] == key)
            self.queue.remove(it)
            it["text"] = text
            it["secret"] = True
            status, reason, attempted = self._deliver(it)
            if status == "deferred":
                status, reason = "dropped", f"secret_not_held:{reason}"
            self._settle(it, status, reason, attempted)
            return self._public(it)

    # ---------- files ----------
    def recipient_key(self, recipient: str) -> str:
        return self.state.hid(recipient)

    def recipient_folder(self, recipient: str) -> Path | None:
        od = self.files["out_dir"]
        return Path(od) / self.recipient_key(recipient) if od else None

    def check_file(self, recipient, path, klass: str) -> tuple[bool, str, Path | None, int]:
        """(ok, reason, real path, size). Never follows a symlink, never accepts '..'."""
        rules = self.files["classes"].get(klass)
        if rules is None:
            return False, "class_unknown", None, 0
        if self.files["out_dir"] is None:
            return False, "files_disabled:" + self.files["reason"], None, 0
        if not isinstance(path, (str, Path)) or not str(path) or "\x00" in str(path):
            return False, "bad_path", None, 0
        p = Path(path)
        if not p.is_absolute():
            return False, "path_not_absolute", None, 0
        if ".." in p.parts:
            return False, "dotdot_in_path", None, 0
        if accounts_path(p):
            return False, "accounts_folder", None, 0
        base = Path(os.path.normpath(os.path.abspath(self.recipient_folder(recipient))))
        lex = Path(os.path.normpath(os.path.abspath(p)))
        try:
            rel = Path(os.path.relpath(lex, base))
        except ValueError:            # different drive on Windows
            return False, "outside_recipient_folder", None, 0
        if rel.parts[:1] == ("..",) or rel.is_absolute() or str(rel) == ".":
            return False, "outside_recipient_folder", None, 0
        node = base
        for part in (None, *rel.parts):   # the recipient folder itself, then every component below it
            if part is not None:
                node = node / part
            if os.path.islink(node) or (hasattr(os.path, "isjunction") and os.path.isjunction(node)):
                return False, "symlink_in_path", None, 0
        try:
            real, base_real = lex.resolve(strict=True), base.resolve(strict=True)
        except (OSError, RuntimeError):
            return False, "file_missing", None, 0
        if base_real not in real.parents:
            return False, "outside_recipient_folder", None, 0
        try:
            st = os.lstat(real)
        except OSError:
            return False, "file_missing", None, 0
        if not stat.S_ISREG(st.st_mode):
            return False, "not_regular_file", None, 0
        if not SAFE_FILE_NAME.match(real.name) or ".." in real.name:
            return False, "unsafe_file_name", None, 0
        if real.suffix.lower().lstrip(".") not in rules["extensions"]:
            return False, "extension_not_allowed", None, 0
        if st.st_size <= 0:
            return False, "file_empty", None, 0
        if st.st_size > rules["max_bytes"]:
            return False, "file_too_large", None, 0
        return True, "ok", real, st.st_size

    def enqueue_file(self, recipient, path, key: str, origin_ts: float | None, klass: str, origin: str,
                     caption: str = "") -> dict:
        with self._lock:
            return self._enqueue_file(recipient, path, key, origin_ts, klass, origin, caption)

    def _enqueue_file(self, recipient, path, key, origin_ts, klass, origin, caption) -> dict:
        item = {"key": key, "recipient": recipient, "kind": "file", "klass": klass, "origin": origin,
                "caption": caption if isinstance(caption, str) else "", "origin_ts": origin_ts,
                "status": "queued", "reason": "", "path": None}
        now = self.clock()
        reason = ""
        if self.kill():
            reason = "kill_switch"
        elif self._gated(recipient, klass, origin):
            reason = "reply_mode_held"
        elif klass not in FILE_CLASSES:
            reason = "class_unknown"
        elif origin not in CLASS_ORIGINS[klass]:
            reason = f"class_origin_refused:{klass}"
        elif not self.recipient_ok(recipient):
            reason = "recipient_not_allowed"
        elif klass not in SENDER_CLASSES and recipient not in self.files["classes"][klass]["recipients"]:
            reason = f"recipient_not_in_class:{klass}"
        elif not isinstance(caption, str) or len(caption) > self.max_chars:
            reason = "caption_invalid"
        elif not key:
            reason = "no_idempotency_key"
        elif origin_ts is None or now - origin_ts > self.max_age:
            reason = "expired"
        if not reason:
            ok, why, real, _size = self.check_file(recipient, path, klass)
            if not ok:
                reason = why
            else:
                item["path"] = real
        if not reason and not self.state.outbox_insert(key, mask_id(recipient), "queued", f"file:{klass}",
                                                       self.state.hid(recipient), f"file:{klass}"):
            reason = "duplicate_key"
        if reason:
            item.update(status="refused", reason=reason)
        else:
            self.queue.append(item)
        self.log(f"outbox enqueue_file {item['status']}:{reason or 'ok'} class={klass} to={mask_id(recipient)}")
        return {k: v for k, v in item.items() if k not in ("caption", "path")}

    def flush(self) -> list[dict]:
        with self._lock:
            return self._flush()

    def _flush(self) -> list[dict]:
        """Hand each queued item to exactly one transport call at most. Nothing that reached the transport is
        retried; an item stopped only by a rate limit is held (deferred) and goes out later through pump().
        Returns this call's items first, then any held items that went out meanwhile."""
        pumped = self._pump()                 # older held items first (in order per recipient, FIFO overall)
        done = []
        items, self.queue = self.queue, []
        for it in items:
            if any(d["recipient"] == it["recipient"] for d in self.deferred):
                self._hold(it, "behind_deferred")          # never overtake a held item for the same recipient
            else:
                self._settle(it, *self._deliver(it))
            done.append(self._public(it))
        return done + pumped

    @staticmethod
    def _public(it: dict) -> dict:
        return {k: v for k, v in it.items() if k not in ("text", "caption", "path")}

    def _save_text(self, it: dict) -> None:
        self.state.pending_put(it["key"], self.state.hid(it["recipient"]), it["text"], it["origin_ts"] or 0.0,
                               CAP_NOTICE_KLASS if it.get("cap_notice") else PRIO_KLASS if it.get("_prio") else "")

    def _hold(self, it: dict, reason: str) -> None:
        if len(self.deferred) >= self.max_deferred:
            self._settle(it, "blocked", "deferred_queue_full", False)
            return
        it.update(status="deferred", reason=reason, _held=True)
        self.deferred.append(it)
        self.state.outbox_update(it["key"], "deferred", reason)
        if it.get("kind") != "file" and self.persist_held:   # saved for a restart (deleted again at 'sending')
            self._save_text(it)
        self.log(f"outbox deferred:{reason} to={mask_id(it['recipient'])} held={len(self.deferred)}")

    def _settle(self, it: dict, status: str, reason: str, attempted: bool) -> None:
        if status == "taken":            # another process claimed (sent / settled) this row: never touch it
            it.update(status=status, reason=reason)
            self.log(f"outbox taken:{reason} to={mask_id(it['recipient'])} (not sent here)")
            return
        if status == "deferred":
            self._hold(it, reason)
            return
        it.update(status=status, reason=reason)
        self.state.outbox_update(it["key"], status, reason, attempted=attempted)
        if self.persist_held:
            self.state.pending_drop(it["key"])
        self.log(f"outbox {status}:{reason} to={mask_id(it['recipient'])}")
        if status == "unknown":
            self.log("outbox: delivery UNKNOWN - manual review required (python -m zevbot.pilot --review)")
        if (status == "blocked" and reason.split(":")[-1] == "daily_cap" and not it.get("cap_notice")
                and not str(it["key"]).startswith("notice:")):
            self._cap_notice()

    # ---------- daily cap notice ----------
    def _cap_notice(self) -> None:
        """ONE line to the owner per 24 h when the daily cap blocks a send. It is held (sent by the next pump) and
        may use the slot user_cap() keeps free, so it never takes the total over daily_cap."""
        if not self.cap_notice_on:
            return
        now = self.clock()
        try:
            last = float(self.state.get_flag("cap_notice_at") or "nan")
        except ValueError:
            last = float("nan")
        if last == last and 0 <= now - last < DAY_S:
            return
        self.state.set_flag("cap_notice_at", repr(now))          # first: never twice in one window, even on restart
        key = "notice:cap:" + self.state.hid(f"cap|{now!r}")
        res = self._enqueue(self.owner, cap_notice_text(self.daily_cap), key, now)
        if res["status"] != "queued":
            self.log(f"outbox cap notice {res['status']}:{res['reason']}")
            return
        it = self.queue.pop()
        it["cap_notice"] = True
        self.log(f"outbox daily cap reached ({self.daily_cap}/24 h): one notice to the owner {mask_id(self.owner)}")
        self._hold(it, CAP_NOTICE_KLASS)

    # ---------- restart ----------
    def restore_pending(self) -> dict:
        """After a restart (pilot only, never the watchdog): held replies saved in the state db go back into the
        held queue, oldest first; one older than held_max_age_s, or whose recipient left the allow-list, is settled
        'failed' (the sender gets the 'may not have arrived' note). Returns counts."""
        with self._lock:
            now = self.clock()
            by_hid = {self.state.hid(j): j for j in self.allowed}
            have = {d["key"] for d in self.deferred}
            out = {"resumed": 0, "expired": 0, "dropped": 0}
            lost = self.state.lost_file_steps()
            for r in self.state.pending_held():
                if r["key"] in have or str(r["key"]).startswith("notice:watchdog:"):
                    continue                  # the watchdog's alerts are its own (never saved; defence in depth)
                to = by_hid.get(r["recipient_key"])
                why = ("resume_recipient_unknown" if to is None
                       else "expired_while_held" if now - r["origin_ts"] > self.held_max_age
                       else "file_lost_on_restart" if str(r["key"]).rsplit(":", 1)[0] in lost
                       and CLAIMS_SENT.search(r["text"]) else "")
                if why:
                    self.state.outbox_update(r["key"], "failed", why)
                    self.state.pending_drop(r["key"])
                    out["expired" if to is not None else "dropped"] += 1
                    continue
                self.deferred.append({"key": r["key"], "recipient": to, "text": r["text"], "origin_ts": r["origin_ts"],
                                      "status": "deferred", "reason": "resumed", "_held": True,
                                      "cap_notice": r["klass"] == CAP_NOTICE_KLASS, "_prio": r["klass"] == PRIO_KLASS})
                out["resumed"] += 1
            if any(out.values()):
                self.log(f"outbox restart: {out['resumed']} held repl(ies) resumed, {out['expired']} too old "
                         f"(failure note), {out['dropped']} recipient no longer allowed")
            return out

    def pump(self) -> list[dict]:
        """Send held items the rate limits now allow (cheap when nothing is held). Call it often."""
        if not self.deferred:
            return []
        with self._lock:
            return self._pump()

    @staticmethod
    def _priority(it: dict) -> bool:
        """Approval-flow messages (CM / RE asks, the pass): they win a tie in the fair drain, same budget."""
        return bool(it.get("_prio") or it.get("cap_notice") or it.get("klass") == "approver"
                    or it.get("origin") in ("approvals", "approvals_requester"))

    def _pump(self) -> list[dict]:
        if not self.fair:
            return self._pump_fifo()
        out, stuck = [], set()
        held, self.deferred = self.deferred, []
        queues: dict[str, list[int]] = {}            # recipient -> indexes into held, in order (never reordered)
        for i, it in enumerate(held):
            queues.setdefault(it["recipient"], []).append(i)
        first = {r: q[0] for r, q in queues.items()}  # who has waited longest (ties)
        # last attempt per recipient: read once per pump (one query each), updated here after every attempt
        last = {r: self.state.recipient_last_attempt(self.state.hid(r)) for r in queues}
        done: set[int] = set()
        while True:
            cands = [r for r, q in queues.items() if q and r not in stuck]
            if not cands:
                break
            r = min(cands, key=lambda r: self._fair_key(last[r], held[queues[r][0]], first[r]))
            i = queues[r][0]
            it = held[i]
            status, reason, attempted = self._deliver(it)
            if status == "deferred":
                if reason in ("recipient_rate_limited", "paced"):
                    stuck.add(r)                      # this person waits; the others still get the free slots
                    continue
                break                                 # the global window is full: stop for now
            queues[r].pop(0)
            done.add(i)
            if attempted:
                last[r] = self.clock()
            self._settle(it, status, reason, attempted)
            out.append(self._public(it))
        self.deferred = [it for i, it in enumerate(held) if i not in done] + self.deferred
        return out

    def _fair_key(self, last: float | None, head: dict, first: int):
        """Round-robin in recency BUCKETS of one rate window: recipients last served in an older window (never served
        = oldest of all) go first; inside the same bucket an approval-flow head (CM / RE ask, the pass) goes ahead of a
        chat reply, then the one served least recently, then whoever waited longest. Strict priority across buckets
        was measured and rejected: it starved chat replies (a third person's first reply waited 115 s instead of 53 s
        in the 5 / 60 s simulation, tests/zevbot/test_fair_outbound.py)."""
        if last is None:
            return (float("-inf"), not self._priority(head), float("-inf"), first)
        return (last // self.rate_window, not self._priority(head), last, first)

    def _pump_fifo(self) -> list[dict]:
        """The drain before fair mode (rate_limit.fair=false): oldest first overall."""
        out, keep, stuck = [], [], set()
        held, self.deferred = self.deferred, []
        for i, it in enumerate(held):
            if it["recipient"] in stuck:
                keep.append(it)
                continue
            status, reason, attempted = self._deliver(it)
            if status == "deferred":
                keep.append(it)
                if reason not in ("recipient_rate_limited", "paced"):   # the global window is full: stop for now
                    keep += held[i + 1:]
                    break
                stuck.add(it["recipient"])
                continue
            self._settle(it, status, reason, attempted)
            out.append(self._public(it))
        self.deferred = keep + self.deferred
        return out

    # ---------- failure notes ----------
    def notify_failures(self) -> list[dict]:
        """One 'may not have arrived' line per recipient of a failed / uncertain reply, once the bridge is healthy
        again (live only). Approver / scheduled failures notify the owner instead. Returns the notes' results."""
        if not self.live or not self.failure_note_on:
            return []
        with self._lock:
            rows = self.state.unnotified_failures()
            if not rows:
                return []
            ok, _why = self.bridge_connected()
            if not ok:
                return []                     # wait until the bridge is back
            now = self.clock()
            by_hid = {self.state.hid(j): j for j in self.allowed}
            groups: dict[tuple[str, str], list[dict]] = {}
            for r in rows:
                cls = (r["klass"] or "").split(":", 1)[-1] or "reply"
                if r["key"].startswith("notice:") or now - r["created_at"] > self.failure_note_max_age_s:
                    groups.setdefault(("", ""), []).append(r)        # never noted
                elif cls in SENDER_CLASSES:
                    groups.setdefault(("reply", r["recipient_key"]), []).append(r)
                else:
                    groups.setdefault(("owner", self.state.hid(self.owner) if self.owner else ""), []).append(r)
            done = []
            for (what, hkey), grp in groups.items():
                self.state.mark_notified([r["key"] for r in grp])   # first: a note is never sent twice
                to = by_hid.get(hkey) if what else None
                if to is None:
                    continue
                last = self._noticed.get(f"{what}:{hkey}")
                if last is not None and 0 <= now - last < self.notice_interval_s:
                    continue
                self._notes_sent = [x for x in self._notes_sent if 0 <= now - x < 3600]
                if len(self._notes_sent) >= self.failure_note_max_per_hour:   # never the same line to many chats
                    self.log(f"outbox failure note skipped (hourly cap) to={mask_id(to)}")
                    continue
                self._notes_sent.append(now)
                self._noticed[f"{what}:{hkey}"] = now
                lang = self._lang(to)
                text = FAILURE_TEXT[lang] if what == "reply" else OWNER_FAILURE_TEXT[lang]
                key = "notice:fail:" + self.state.hid(f"{what}|{hkey}|{grp[-1]['key']}")
                item = self._enqueue(to, text, key, now)
                self.log(f"outbox failure note {item['status']}:{item['reason'] or 'ok'} kind={what} "
                         f"to={mask_id(to)} failures={len(grp)}")
            if self.queue:
                done = self._flush()
            return done

    def _lang(self, jid: str) -> str:
        try:
            lang = self.lang_fn(jid) if self.lang_fn else "en"
        except Exception:
            lang = "en"
        return lang if lang in FAILURE_TEXT else "en"

    def _deliver(self, it: dict) -> tuple[str, str, bool]:
        now = self.clock()
        if self.kill():
            return "blocked", "kill_switch", False
        gk, go = it["_gate"] if isinstance(it.get("_gate"), tuple) else (it.get("klass"), it.get("origin"))
        if self._gated(it["recipient"], gk, go):                              # deferred / restored items too
            return "blocked", "reply_mode_held", False
        if it["origin_ts"] is None:
            return "expired", "expired", False
        if it.get("_held"):
            if now - it["origin_ts"] > self.held_max_age:     # the sender gets the 'may not have arrived' note
                return "failed", "expired_while_held", False
        elif now - it["origin_ts"] > self.max_age:
            return "expired", "expired", False
        if not self.live:
            if self.state.attempts_since(now - self.rate_window) >= self.rate_max:
                return "deferred", "rate_limited", False
            ok, why = self._recipient_rate_ok(it["recipient"], now)
            if not ok:
                return "deferred", why, False
            if self.state.attempts_since(now - DAY_S) >= self._cap_for(it):
                return "blocked", "daily_cap", False
            verdict = "would_be_blocked:" + ("send_disabled" if self._send_enabled is not True else "dry_run_on")
            if it.get("kind") == "file":
                ok, why, real, _ = self.check_file(it["recipient"], it["path"], it["klass"])
                if not ok:
                    return "blocked", f"file_check:{why}", False
                self.dry.send_file(it["recipient"], real, it["caption"], it["key"], verdict, it["klass"])
            else:
                self.dry.send_text(it["recipient"], mask_secret(it["text"]) if it.get("secret") else it["text"],
                                   it["key"], verdict)
            return DRY_RUN, verdict, True
        if self.transport is None:
            return "blocked", "no_bridge_client", False
        for name, fn in self._gate_checks(it["recipient"], it["origin_ts"], now, self._cap_for(it),
                                          self.held_max_age if it.get("_held") else self.max_age):
            if name in NETWORK_GATES and not self._paced_ok(it, now):
                # human-like gap between two sends to the same chat, checked before the bridge is asked so a
                # held item costs no health call per pump and a transient bridge error cannot settle it early
                return "deferred", "paced", False
            ok, why = fn()
            if not ok:
                if name in ("rate_limit", "recipient_rate"):
                    return "deferred", why, False
                return "blocked", f"{name}:{why}", False
        real = None
        if it.get("kind") == "file":  # re-check right before the send (file could have changed)
            ok, why, real, _ = self.check_file(it["recipient"], it["path"], it["klass"])
            if not ok:
                return "blocked", f"file_check:{why}", False
        if self.kill():  # last look, right before the network call
            return "blocked", "kill_switch", False
        if not self.state.mark_sending(it["key"]):   # commit point (compare-and-set): from here never resent
            return "taken", "claimed_elsewhere", False
        if real is not None:
            res = self.transport.send_file(it["recipient"], real, it["caption"], it["key"], "live", it["klass"])
        else:
            res = self.transport.send_text(it["recipient"], it["text"], it["key"], "live")
        return res.status, res.detail, True

    def item_state(self, key: str) -> tuple[dict | None, bool]:
        """(the outbox row, whether the item is still queued or held in THIS process), read together under the outbox
        lock: a flush or pump in progress (an item taken off `deferred` but not settled yet) is waited for, never seen
        half-way. A row saying queued / deferred with held False means the item was lost in a restart."""
        with self._lock:
            held = any(it.get("key") == key for it in self.queue + self.deferred)
            return self.state.outbox_get(key), held

    def is_sent(self, key: str) -> bool:
        row = self.state.outbox_get(key)
        return bool(row and row["status"] == SENT)
