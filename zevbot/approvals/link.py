"""The pilot's link to the approvals engine: one object, owned by zevbot.pilot.Pilot. Nothing runs on import.

    hook(event, role, cfg)   registered with zevbot.hooks.register_interceptor. Runs the engine on every accepted
                             DM before the model; its actions are queued here (never sent by the hook) and the
                             pilot drains them right after the interceptor call. Returns the zevbot.hooks result
                             {"handled": True, ...} when the engine consumed the message (approval words,
                             YES/NO <n>, anything from a pure approver), else None (the model may answer).
    drain()                  dispatch the queued actions through the outbox.
    tick(now)                the scheduler's call: engine.due_actions(now) (reminder 2 h, owners 6 h, expiry
                             24 h; overdue steps fire once after the PC was off), then dispatch.
    handoff_drafts(...)      THE single hand-off point after gatepass_prepare returned draft_ready: register
                             each new Material Exit draft of this job (AWAIT_PROCEED), send the draft PDF to
                             the requester through the REPLY class (file id from the job's own folder), then
                             the "check it and reply YES <n> / NO <n>" text.

Dispatch rules (every send still passes all outbox gates: dry run, kill switch, allow-list, rate, age...):
  * a PDF must be one of the pass's own files with the SHA the engine recorded; it is copied into the
    recipient's outbox folder <paths.out_dir>/<recipient key>/approvals/ and checked again after the copy;
  * the FINAL signed PDF to the pass's requester -> class reply, origin engine;
  * every other PDF (stamped draft to the CM, CM-signed copy to the RE, final copies to owners) -> class
    approver, origin approvals (recipient must be in files.approver.recipients, PDF only);
  * a text to the requester of that pass or to the sender of the handled message -> class reply;
  * any other text (owner notes, approver requests and reminders) -> class approver.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path

from zevbot.approvals import texts as T
from zevbot.approvals.engine import ApprovalError, Engine, _act
from zevbot.approvals.settings import settings as approval_settings
from zevbot.approvals.store import sha256_file
from zevbot.config import is_dm_jid, mask_id

MATERIAL_EXIT = "material_exit"
NOT_REGISTERED_TEXT = "{n} could not be sent for approval. Nothing was sent to the CM/RE. Please tell the admin."   # zevbot.gatepass.rules.MATERIAL_EXIT; the access pass has no CM/RE block


REDELIVER_AFTER_S = 20      # never races the job that is still sending them
PLATE_NEEDED = {"en": "Plate number needed before sending — reply e.g. 'plate is Dubai C 12345'",
                "ar": "رقم اللوحة مطلوب قبل الإرسال — أرسل مثلاً: 'plate is Dubai C 12345'"}


class LinkEngine(Engine):
    """The engine the pilot runs. One extra rule (smart read: a draft may be built with the plate number still blank, the
    card asks for it): a requester's YES on a pass whose plate has no number is NOT sent to the CM. One line says the plate is
    needed; the pass stays AWAIT_PROCEED (the flow keeps it as DRAFTED_ASKING). A blank driver is still allowed, and an
    admin's sign order (quiet) is never held."""

    def _proceed(self, db, rec, now, quiet=False):
        if not quiet and not re.search(r"\d", str((rec.get("meta") or {}).get("plate") or "")):
            self._log(rec, "system", "held_plate_missing", "", now)
            return [_act(rec["requester"], PLATE_NEEDED.get(rec.get("lang"), PLATE_NEEDED["en"]), rec["id"])]
        return super()._proceed(db, rec, now, quiet)


def enabled(cfg: dict) -> bool:
    return isinstance(cfg, dict) and isinstance(cfg.get("approvals"), dict) and cfg["approvals"].get("enabled") is True


def _lang(cfg: dict, jid: str) -> str:
    p = (cfg.get("people") or {}).get(jid) if isinstance(cfg.get("people"), dict) else None
    lang = str((p or {}).get("language") or "").lower() if isinstance(p, dict) else ""
    return "ar" if lang.startswith("ar") else "en"


class ApprovalsLink:
    def __init__(self, cfg: dict, outbox, clock=time.time, log=None, engine: Engine | None = None):
        self.cfg = cfg
        self.outbox = outbox
        self.clock = clock
        self.log = log or (lambda m: None)
        self.engine = engine or LinkEngine(cfg, clock=clock)
        self.s = approval_settings(cfg)
        self._pending: list[dict] = []
        self._lock = threading.Lock()

    # ---------- interceptor ----------
    def hook(self, event: dict, role, cfg: dict):
        """zevbot.hooks interceptor. Never sends; queues the engine's actions for drain()."""
        if not isinstance(event, dict) or event.get("is_from_me") or event.get("history"):
            return None
        sender = event.get("sender_jid") or event.get("chat_jid") or ""
        if not is_dm_jid(sender):
            return None
        ts = event.get("ts_epoch", event.get("timestamp"))
        ts = float(ts) if isinstance(ts, (int, float)) and ts > 0 else None
        consumed, acts = self.engine.handle(sender, event.get("text", event.get("content", "")) or "",
                                            event.get("message_id"), ts, now=self.clock(), role=role,
                                            quoted=event.get("quoted"), claimed=bool(event.get("claimed")),
                                            source=event.get("source") or ("caption" if event.get("media_type") else "typed"))
        with self._lock:
            self._pending.extend(acts)
        if role == "approver":
            consumed = True               # a pure approver never reaches the model
        return {"handled": True, "status": "approvals", "replies": []} if consumed else None

    def drain(self) -> list[dict]:
        with self._lock:
            acts, self._pending = self._pending, []
        return self.dispatch(acts) if acts else []

    def tick(self, now: float | None = None) -> list[dict]:
        now = self.clock() if now is None else now
        due = self.engine.due_actions(now)                          # first: a pass that ran out is not asked about again
        out = []
        for acts in self.engine.unsent(now, REDELIVER_AFTER_S):     # signed, but sending failed or the process died
            try:
                out += self.dispatch(acts)                         # the outbox keys keep each one to a single send
                self.engine.sent(acts)
            except Exception as e:
                self.log(f"approvals: redelivery error {type(e).__name__}")
        return out + (self.dispatch(due) if due else [])

    # ---------- dispatch ----------
    def _file_kind(self, rec: dict | None, path: str) -> str | None:
        """'draft' | 'stamped' | 'cm' | 're' | 'final' when path is that pass file with its recorded SHA."""
        if not rec:
            return None
        for kind, p in (rec.get("files") or {}).items():
            if p and str(p) == str(path):
                want = (rec.get("sha") or {}).get(kind)
                try:
                    return kind if want and sha256_file(p) == want else None
                except OSError:
                    return None
        return None

    def _place(self, recipient: str, src: Path, name: str | None = None) -> Path | None:
        """Copy a pass PDF into the recipient's own outbox folder (the only place the outbox sends from), under the
        name WhatsApp shows (name; default the working file's own name)."""
        folder = self.outbox.recipient_folder(recipient)
        if folder is None:
            return None
        dest_dir = Path(folder) / "approvals"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / (name or src.name)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.copyfile(src, tmp)
        tmp.replace(dest)
        return dest if sha256_file(dest) == sha256_file(src) else None

    def _shown_name(self, rec: dict, kind: str) -> str:
        """'Gate Pass TEST-4 - SHARJAH-55158 - For CM.pdf' etc. (the working files on disk keep their names)."""
        stage = ("final" if kind.startswith("final") else "for_re" if kind.startswith(("cm", "re"))
                 else "for_cm")
        return T.file_name(self.engine.label(rec["id"]), (rec.get("meta") or {}).get("plate", ""), stage)

    def dispatch(self, acts: list[dict]) -> list[dict]:
        now = self.clock()
        out = []
        for a in acts or []:
            to, text, key = a.get("to"), a.get("text") or "", a.get("key")
            rec = self.engine.store.get(a["pass"]) if a.get("pass") else None
            requester = rec["requester"] if rec else None
            if a.get("file"):
                kind = self._file_kind(rec, a["file"])
                if kind is None:
                    r = {"status": "refused", "reason": "file_not_a_pass_file_or_changed"}
                else:
                    klass, origin = ("reply", "approvals_requester") if (kind == "final" and to == requester) else \
                        ("approver", "approvals")
                    try:
                        dest = self._place(to, Path(a["file"]), self._shown_name(rec, kind))
                    except OSError:
                        dest = None
                    r = (self.outbox.enqueue_file(to, dest, key, now, klass=klass, origin=origin, caption=text)
                         if dest else {"status": "refused", "reason": "copy_failed"})
                    r = dict(r, klass=klass)
            else:
                klass = "reply" if (a.get("klass") == "reply" or (requester and to == requester)) else "approver"
                # a message to the person who REQUESTED this pass, about this pass, has its own origin (reply-mode gate)
                origin = "approvals_requester" if (klass == "reply" and requester and to == requester) else "approvals"
                r = dict(self.outbox.enqueue(to, text, key, now, klass=klass, origin=origin), klass=klass)
            if r.get("status") != "queued":
                self.log(f"approvals: action refused {r.get('reason')} to={mask_id(to)}")
            out.append({"key": key, **{k: v for k, v in r.items() if k in ("status", "reason", "klass")}})
        self.outbox.flush()
        return out

    # ---------- gate pass hand-off ----------
    def draft_snapshot(self, sender_key: str) -> set[str]:
        d = self._drafts_dir(sender_key)
        return {p.name for p in d.glob("*.json")} if d and d.is_dir() else set()

    def _drafts_dir(self, sender_key: str) -> Path | None:
        base = self.s.get("drafts_dir")
        return Path(base) / sender_key if base and sender_key else None

    def handoff_drafts(self, sender: str, sender_key: str, before: set[str], job_files, jid: int,
                       lang: str | None = None, replaces=None, caption: str | None = None) -> list[dict]:
        """New unsigned Material Exit drafts written for this sender during this job -> AWAIT_PROCEED + draft PDF
        and the YES/NO text to the requester. One job at a time per sender, so 'new since the snapshot' is
        exactly this job's drafts. caption: the PDF's caption instead of the engine's own card (the smart read's one draft
        card); the registration is the same."""
        d = self._drafts_dir(sender_key)
        if d is None or not d.is_dir():
            return []
        results = []
        for side in sorted(d.glob("*.json")):
            if side.name in before:
                continue
            try:
                meta = json.loads(side.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or meta.get("signed") is not False or meta.get("pass_type") != MATERIAL_EXIT:
                continue
            pdf = side.with_suffix(".pdf")
            try:
                acts = self.engine.create_pass(meta.get("draft_id"), sender, sender_key, draft_path=pdf,
                                               lang=lang if lang in ("en", "ar") else _lang(self.cfg, sender),
                                               now=self.clock(), replaces=replaces)
            except ApprovalError as e:
                if side.stem.endswith(".rev"):             # a refused revision: no files left, the draft is untouched
                    for p in (pdf, side):
                        try:
                            p.unlink()
                        except OSError:
                            pass
                self.log(f"approvals: draft not registered ({e})")
                if caption and replaces:      # a smart-read correction: the caller says "cannot be edited" once, but only
                    num = re.sub(r"\D", "", side.stem.split(".")[0])    # when the pass really has gone on (not AWAIT_PROCEED)
                    rec = self.engine.store.get(str(int(num))) if num else None
                    if rec is not None and rec.get("state") != "AWAIT_PROCEED":
                        results.append({"draft": side.stem, "status": "not_registered", "notice": None, "gone": True})
                        continue
                # the model's reply said the PDF and the approval route follow: correct it, once
                r = self.outbox.enqueue(sender, NOT_REGISTERED_TEXT.format(n=side.stem), f"apv:nr:{jid}:{side.stem}",
                                        self.clock(), klass="reply", origin="approvals")
                self.outbox.flush()
                results.append({"draft": side.stem, "status": "not_registered", "notice": r.get("status")})
                continue
            if side.stem.endswith(".rev"):                 # the engine swapped the revision in under the draft's name
                pdf = pdf.with_name(side.stem[:-4] + ".pdf")
            cap = caption or "\n".join(a["text"] for a in acts if a.get("to") == sender and a.get("text"))
            others = [a for a in acts if a.get("to") != sender]           # e.g. the owners' one licence ping
            shown = T.file_name(str(meta.get("draft_id") or side.stem), str(meta.get("plate") or ""), "draft")
            sent = self._send_draft(sender, pdf, job_files, jid, cap, shown)
            if others:
                self.dispatch(others)
            if sent.get("status") == "queued":
                self.outbox.flush()
                results.append({"draft": side.stem, "status": "registered", "file": sent})
            else:                                   # no file path: the card still goes, as text
                results.append({"draft": side.stem, "status": "registered", "file": sent, "text": self.dispatch(acts)})
        return results

    def _send_draft(self, sender: str, pdf: Path, job_files, jid: int, caption: str = "", name: str = "") -> dict:
        jd = job_files.job_dir(sender, jid)
        if jd is None:
            return {"status": "refused", "reason": "files_disabled"}
        jd.mkdir(parents=True, exist_ok=True)
        dest = jd / (name or pdf.name)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.copyfile(pdf, tmp)
        tmp.replace(dest)
        return job_files.request_reply_file(self.outbox, sender, jid, job_files.file_id(jid, dest.name),
                                            self.clock(), origin="engine", caption=caption)
