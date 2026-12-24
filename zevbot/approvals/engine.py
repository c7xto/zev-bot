"""Gate pass approval state machine. Deterministic; no model anywhere in the approval path.

    AWAIT_PROCEED --YES n--> AWAIT_CM --CM approves--> AWAIT_RE --RE approves--> DONE
         |  NO n / 24 h          |  reject / 24 h         |  reject / 24 h
         v                       v                        v
    CANCELLED / EXPIRED     REJECTED / EXPIRED       REJECTED / EXPIRED

Company stamp goes on when the pass is sent to the CM; the CM's signature (with date) goes into the
coordinator/contractor box on the CM's approval, the RE's into the consultant box on the RE's approval;
the signed PDF then goes back to the requester (and the owners if configured).

Every call returns actions: {'klass': 'approver'|'reply', 'to', 'text', 'file', 'pass', 'key'}. 'reply' is a
text to the sender of the message being handled; everything else (all PDFs, notes to other people,
timer messages) is class 'approver'. The glue hands them to the outbox; nothing here sends.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path

from zevbot.approvals import adminsign as AS
from zevbot.approvals import stamp as S
from zevbot.approvals import texts as T
from zevbot.approvals import words as W
from zevbot.approvals.settings import settings
from zevbot.approvals.store import Store, seen_key, sha256_file
from zevbot.roles import PRIVILEGED, role_for

LATIN_RX = re.compile(r"[A-Za-z]")
STATUS_RX = re.compile(r"^\s*(?:status|my passes|passes|حالة|الحالة|وضع التصريح|التصاريح)\s*"
                       r"(?:[A-Za-z]{0,6}-?\d{1,9})?\s*[?؟.!]?\s*$", re.I)

AWAIT_PROCEED, AWAIT_CM, AWAIT_RE = "AWAIT_PROCEED", "AWAIT_CM", "AWAIT_RE"
DONE, REJECTED, CANCELLED, EXPIRED = "DONE", "REJECTED", "CANCELLED", "EXPIRED"
OPEN_STATES = (AWAIT_PROCEED, AWAIT_CM, AWAIT_RE)
STATE_OF = {"cm": AWAIT_CM, "re": AWAIT_RE}
# separation of duties: a requester who also holds the CM / RE role approves their own pass at that stage only with
# an approver-only word (approve, approved, موافق) or an OK sent more than this long after the stage was asked;
# a quicker plain YES / ok is a duplicate of their own go-ahead and gets the "already with the CM" note
SELF_APPROVAL_WINDOW_S = 60
# (the CM + RE double tap has its own window: approvals.self_approval_window_s, default 0 = off; Engine.double_tap_s)
# a requester's bare YES / ok this soon after their pass reached the CM / RE is a duplicate of the step just done;
# later it is chat (test_self_approval_guard.PureRequester)
DUP_WINDOW_S = SELF_APPROVAL_WINDOW_S
# after a rejection without a reason, the next message is the reason for this long only
WHY_WINDOW_S = 5 * 60
ROLE_OF = {AWAIT_CM: "cm", AWAIT_RE: "re"}
KEY_RX = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
PASS_RX = re.compile(r"(?:[A-Za-z]{0,6}-?)?(\d{1,9})")          # 1043 or the engine's draft id GP-1043
EXPIRED_RX = re.compile(r"^WARNING: (driving licence|vehicle registration) expired", re.I)
H = 3600
UNSENT_KEEP_S = 24 * H      # a saved admin order's message that still cannot go by then is dropped


class ApprovalError(ValueError):
    """Refusal with a short reason; never carries a path, number or image detail."""


def _act(to, text, n=None, file=None):
    return {"klass": None, "to": to, "text": text, "file": str(file) if file else None,
            "pass": str(n) if n is not None else None, "key": None}


def _waits(act, role):
    """Mark a message that only holds while its pass still waits for `role` ('cm' | 're'): a late resend drops it."""
    act["waits"] = role
    return act


def _finalize(acts, sender, event_id):
    for i, a in enumerate(acts):
        if a["klass"] is None:
            a["klass"] = "reply" if (sender and a["to"] == sender and not a["file"]) else "approver"
        if a["key"] is None:
            a["key"] = f"apv:{event_id}:{i}"
    return acts


def _desc(rec):
    m = rec.get("meta") or {}
    return " · ".join(str(m[k]) for k in ("plate", "driver", "item") if m.get(k)) or f"pass {rec['id']}"


def _one_per_pass(cands) -> list:
    """One candidate per pass. The same pass can come twice ('NO 4' from its requester who also holds the stage it
    waits on): the stage role wins over 'req', so one pass is never listed as 'several passes waiting'."""
    out: dict = {}
    for who, rec in cands:
        if rec["id"] not in out or out[rec["id"]][0] == "req":
            out[rec["id"]] = (who, rec)
    return list(out.values())


def _swap_revision(draft: Path) -> Path:
    """<id>.rev.pdf / .rev.json -> <id>.pdf / .json. A draft that is no revision stays as it is.

    The old PDF is kept as <id>.pdf.bak until both swaps succeeded: any failure puts it back, so the record's sha
    and the file on disk always match (the record is updated only after this returns)."""
    if not draft.stem.endswith(".rev"):
        return draft
    final = draft.with_name(draft.stem[:-4] + ".pdf")
    bak = final.with_name(final.name + ".bak")
    had_old = final.exists()
    try:
        if had_old:
            os.replace(final, bak)                  # a locked PDF (Windows) fails here, before anything changed
        os.replace(draft, final)
    except OSError:
        _restore(bak, final, had_old)
        _drop_revision(draft)
        raise ApprovalError("the draft file is in use, the revision was not saved") from None
    try:
        os.replace(draft.with_suffix(".json"), final.with_suffix(".json"))
    except OSError:
        _restore(bak, final, had_old)               # the old PDF goes back under the old details
        _drop_revision(draft)
        raise ApprovalError("the draft details could not be saved") from None
    if had_old:
        try:
            bak.unlink()
        except OSError:
            pass
    return final


def _restore(bak: Path, final: Path, had_old: bool) -> None:
    """Put the old PDF back after a failed revision swap (no old PDF: take the new one away)."""
    try:
        if had_old and bak.exists():
            os.replace(bak, final)
        elif not had_old and final.exists():
            final.unlink()
    except OSError:
        pass


def _drop_revision(draft: Path) -> None:
    """A refused revision leaves no files behind (the draft it would have replaced is untouched)."""
    if draft.stem.endswith(".rev"):
        for p in (draft, draft.with_suffix(".json")):
            try:
                p.unlink()
            except OSError:
                pass


def _waited(rec, now, lang) -> str:
    """How long the pass has been with whoever it waits on: '25 min', '2 h 5 min' (Arabic: د / س)."""
    since = rec["created"] if rec["state"] == AWAIT_PROCEED else (rec.get("sent") or {}).get(ROLE_OF.get(rec["state"]))
    m = max(1, int((now - (since if isinstance(since, (int, float)) else now)) // 60))
    h, m = divmod(m, 60)
    mw, hw = ("د", "س") if lang == "ar" else ("min", "h")
    return " ".join(x for x in (f"{h} {hw}" if h else "", f"{m} {mw}" if m or not h else "") if x)


ARABIC_RX = re.compile(r"[\u0600-\u06FF]")
# Draft warnings the requester must act on (shown in the 'ready' message); everything else is log-only
# (low-resolution cards, repeated photos, 'expires on' notes...).
ACTION_WARNING_PREFIXES = ("WARNING:", "No truck photo", "This plate is shared",
                           "Plate taken from", "Please check:", "Please send a clearer photo",
                           "This driver has used several plates", "Stored cards need checking")


def action_warnings(warnings) -> list[str]:
    out = [str(w) for w in warnings or [] if str(w).startswith(ACTION_WARNING_PREFIXES)]
    out.sort(key=lambda w: not w.startswith("Please check:"))     # a material list to check is never cut by [:3]
    return out[:3]


def written_lang(text: str) -> str | None:
    """The language a message shows: 'ar' for Arabic letters; 'en' for Latin words that are more than a bare command
    ('ok', 'APPROVE 4', 'no 4' say nothing about the writer's language; 'REJECT 4 wrong truck' or 'hello' do)."""
    t = W.clean(text)
    if ARABIC_RX.search(t):
        return "ar"
    if not LATIN_RX.search(t):
        return None
    if W.override_num(t) or STATUS_RX.match(t):
        return None
    r = W.parse(t)
    if r is not None:
        return "en" if LATIN_RX.search(r.reason or "") else None
    if W.command_like(t):                       # 'APPROVE 4', 'yes 1016': an attempt at the OK, no words of its own
        return None
    return "en"


def _open(db, state, n=None, requester=None):
    out = [r for r in db["passes"].values() if r["state"] == state and (n is None or r["id"] == n)
           and (requester is None or r["requester"] == requester)]
    return sorted(out, key=lambda r: int(r["id"]))


class Engine:
    def __init__(self, cfg: dict, store: Store | None = None, clock=time.time):
        self.cfg = cfg
        self.s = settings(cfg)
        self.double_tap_s = float(self.s.get("self_approval_window_s") or 0)    # 0: the CM + RE double tap guard is off
        self.clock = clock
        # the Store reads the Engine's CURRENT clock (engine.clock can be reassigned; the default is unchanged)
        self.store = store or Store(self.s["store_dir"], clock=lambda: self.clock())

    # ---- people -------------------------------------------------------------------------------------------
    def roles_of(self, jid) -> list[str]:
        return [r for r in ("cm", "re") if jid and jid in self.s["approvers"][r]["jids"]]

    def is_owner(self, jid) -> bool:
        return bool(jid) and jid in self.s["owners"]

    def is_admin(self, jid) -> bool:
        """An owner or admin by trusted config: never denied, so their OK releases an expired-licence hold."""
        return self.is_owner(jid) or role_for(jid, self.cfg) in PRIVILEGED

    def _eng(self, role):
        return T.eng(self.s["approvers"][role]["first_name_ar"])

    def _approver_jid(self, role):
        jids = self.s["approvers"][role]["jids"]
        if not jids:
            raise ApprovalError(f"no {role} configured")
        return jids[0]

    def _owner_acts(self, text, n, skip=()):
        return [_act(o, text, n) for o in self.s["owners"] if o not in skip]

    def _lang_of(self, jid) -> str | None:
        """'ar' / 'en': the message being handled (Arabic letters -> ar, Latin -> en), else the language this person
        last wrote in (remembered by a keyed hash), else config people. Someone who writes English never gets the
        formal Arabic approver text."""
        if jid and jid == getattr(self, "_msg_from", None):
            now_lang = written_lang(getattr(self, "_msg_text", "") or "")
            if now_lang:
                return now_lang
        mem = (getattr(self, "_langs", None) or {}).get(seen_key(jid or "", "lang"))
        if mem in ("ar", "en"):
            return mem
        p = (self.cfg.get("people") or {}).get(jid) if isinstance(self.cfg.get("people"), dict) else None
        lang = str(p.get("language") or "").lower() if isinstance(p, dict) else ""
        return ("ar" if lang.startswith("ar") else "en") if lang else None

    def _arabic(self, to) -> bool:
        lang = self._lang_of(to)
        return lang == "ar" if lang else (self.s["mode"] == "live" and not self.is_owner(to))

    def label(self, n) -> str:
        return f"{self.s['number_prefix']}{n}"

    def _ap(self, to, key, role, **kw) -> str:
        """Text to a person acting as CM / RE: formal Arabic ('مهندس <name>') for a real approver in live mode or
        for anyone who writes / is configured in Arabic; plain English otherwise (e.g. an owner in the test phase)."""
        if "n" in kw:
            kw.setdefault("label", self.label(kw["n"]))
        if self._arabic(to):
            return T.approver(key, eng=self._eng(role), **kw)
        return T.approver_en(key, **kw)

    def _notes(self, rec, lang) -> list[str]:
        """⚠️ lines only for what the requester must act on (licence hold first, then the draft's own)."""
        out = []
        if self._licence_held(rec):
            held = (self.s["expired_licence_policy"] == "block" and not rec.get("override")
                    and not self.is_admin(rec["requester"]))
            out.append((T.LICENCE_NOTE if held else T.LICENCE_WARN_NOTE)[lang].format(n=rec["id"]))
        notes = [w for w in (rec.get("meta") or {}).get("notes") or [] if not w.startswith("WARNING:")]
        notes.sort(key=lambda w: not w.startswith(("Plate taken from", "Please check:")))   # never cut by [:3]
        out += [("🚚 " if w.startswith("Plate taken from") else "⚠️ ") + w for w in notes]
        return out[:3]

    @staticmethod
    def _review(rec) -> list[str]:
        """The document reader's cross-check notes (plate vs mulkiya, ID vs licence name, expired documents): for the
        approvers only, never the requester."""
        return ["🔎 " + str(w).split(":", 1)[1].strip() for w in (rec.get("meta") or {}).get("review") or []
                if str(w).strip()][:3]

    def _card(self, rec, kind, lang, role="", reason="") -> str:
        m = rec.get("meta") or {}
        notes = self._notes(rec, lang) if kind == "created" else self._review(rec) if kind.startswith("ask") else ()
        return T.card(lang, kind, f"{self.s['number_prefix']}{rec['id']}", rec["id"], m.get("plate", ""),
                      m.get("driver", ""), m.get("items") or m.get("item", ""), notes, role=role, reason=reason)

    def _req(self, rec, key, **kw):
        lang = rec.get("lang", "en")
        if rec["requester"] == getattr(self, "_msg_from", None):
            lang = self._lang_of(rec["requester"]) or lang     # the language the requester just wrote in
        kw.setdefault("n", rec["id"])
        kw.setdefault("label", self.label(rec["id"]))
        return _act(rec["requester"], T.requester(lang, key, **kw), rec["id"], kw.pop("file", None))

    def _log(self, rec, actor, event, detail="", now=None):
        self.store.log(rec["id"], actor, event, detail, now)

    # ---- creation ---------------------------------------------------------------------------------------
    def draft_path(self, requester_key: str, pass_no) -> Path:
        base = self.s["drafts_dir"]
        if not base:
            raise ApprovalError("drafts folder not configured")
        return Path(base) / requester_key / f"{self.s['number_prefix']}{int(pass_no)}.pdf"

    def _ledger_ok(self, n: str) -> bool | None:
        """True / False when the gate pass engine's ledger is configured, None when it is not."""
        lp = self.s["ledger_path"]
        if not lp:
            return None
        import json
        try:
            data = json.loads(Path(lp).read_text(encoding="utf-8"))
            issued = {str(int(x.get("number", 0))) for x in data.get("issued", []) if isinstance(x, dict)}
        except (OSError, ValueError, TypeError, AttributeError):
            return False
        return n in issued

    def _sidecar(self, draft: Path, sha: str) -> dict:
        """The engine's <draft>.json: must say signed false and carry this PDF's sha256. Expired-card warnings
        (driving licence / vehicle registration) become meta 'expired' entries."""
        side = draft.with_suffix(".json")
        if not side.is_file():
            if self.s["require_sidecar"]:
                raise ApprovalError("draft metadata file missing")
            return {}
        import json
        try:
            data = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ApprovalError("draft metadata file not readable") from None
        if not isinstance(data, dict) or data.get("signed") is not False or data.get("sha256") != sha:
            raise ApprovalError("draft metadata does not match the draft (signed or changed)")
        expired = []
        for w in data.get("warnings") or []:
            mm = EXPIRED_RX.match(str(w))
            if mm:
                expired.append({"driving licence": "licence", "vehicle registration": "vehicle_registration"}[mm.group(1).lower()])
        from zevbot.gatepass.docread import expired_kinds    # a licence / mulkiya the document reader saw expired counts too
        expired += sorted(expired_kinds(data.get("warnings")) - set(expired))
        items = [str(i) for i in data.get("items") or [] if str(i).strip()]
        item = ", ".join(items[:3]) + (f" +{len(items) - 3}" if len(items) > 3 else "")   # one line (reminders)
        return {"date": data.get("date"), "expired": expired, "plate": data.get("plate"), "driver": data.get("driver"),
                "item": item[:80], "items": items[:30], "notes": action_warnings(data.get("warnings")),
                "review": [str(w) for w in data.get("warnings") or [] if str(w).startswith("Review:")][:3]}

    def create_pass(self, pass_no, requester_jid, requester_key, draft_path=None, meta=None, lang="en",
                    now=None, replaces=None) -> list[dict]:
        """Register a freshly built draft and ask the requester to check it and say YES n / NO n."""
        now = self.clock() if now is None else now
        m = PASS_RX.fullmatch(str(pass_no).strip())
        if not m:
            raise ApprovalError("pass number not valid")
        n = str(int(m.group(1)))
        if not requester_jid or not KEY_RX.match(str(requester_key or "")):
            raise ApprovalError("requester not valid")
        ledger = self._ledger_ok(n)
        if ledger is False:
            raise ApprovalError("pass number is not in the gate pass ledger")
        draft = Path(draft_path) if draft_path else self.draft_path(requester_key, n)
        if not draft.is_file():
            raise ApprovalError("draft file not found")
        sha = sha256_file(draft)
        side = self._sidecar(draft, sha)
        meta = dict(meta or {})
        expired = set(meta.get("expired") or []) | set(side.get("expired", []))
        if expired:
            meta["expired"] = sorted(expired)
        for k in ("plate", "driver", "item", "items", "notes", "review"):
            if side.get(k) and not meta.get(k):
                meta[k] = side[k]
        with self.store.tx() as db:
            self._langs = db.setdefault("lang", {})
            if n in db["passes"]:
                old = db["passes"][n]
                same = replaces is not None and re.sub(r"\D", "", str(replaces)).lstrip("0") == n
                if not (same and old["state"] == AWAIT_PROCEED and old["requester_key"] == requester_key):
                    _drop_revision(draft)
                    raise ApprovalError("pass number already registered")
                # an EDIT revised THIS draft (same number): the record takes the new PDF and details, nothing is burned.
                # The revision was written beside the draft (<id>.rev.pdf/.json) and replaces it only now.
                draft = _swap_revision(draft)
                was = re.sub(r"\W", "", str((old.get("meta") or {}).get("plate") or "")).upper()
                cleared = bool(old.get("override")) and re.sub(r"\W", "", str(meta.get("plate") or "")).upper() != was
                if cleared:                                     # an OVERRIDE is for the vehicle it was given for
                    old["override"] = None
                    old["timers"].pop("licence_told", None)
                    self._log(old, "system", "licence_override_cleared", "vehicle changed", now)
                old.update({"meta": meta, "printed_date": side.get("date"), "requester": requester_jid,
                            "lang": lang if lang in T.REQUESTER else old.get("lang", "en"), "created": now})
                old["timers"] = {k: v for k, v in (old.get("timers") or {}).items() if k == "licence_told"}   # clock restarts
                old["files"]["draft"], old["sha"]["draft"] = str(draft), sha
                self._log(old, "requester", "revised", "", now)
                acts = [_act(requester_jid, self._card(old, "created", old["lang"]), n)]
                if (cleared and self._licence_held(old) and self.s["expired_licence_policy"] == "block"
                        and not self.is_admin(requester_jid)):
                    old["timers"]["licence_told"] = now
                    acts += self._owner_acts(T.owner("licence", n=n), n, skip=(requester_jid,))
                return _finalize(acts, requester_jid, f"{n}:revised:{sha[:12]}")
            rec = {"id": n, "created": now, "requester": requester_jid, "requester_key": requester_key,
                   "lang": lang if lang in T.REQUESTER else "en", "meta": meta,
                   "printed_date": side.get("date"), "state": AWAIT_PROCEED,
                   "files": {"draft": str(draft), "stamped": None, "cm": None, "re": None, "final": None},
                   "sha": {"draft": sha}, "sent": {}, "approved": {}, "timers": {}, "override": None,
                   "awaiting_reason": None, "reject_reason": None, "finished": None}
            db["passes"][n] = rec
            self._log(rec, "system", "created", f"ledger={'ok' if ledger else 'not_configured'}", now)
            acts = [_act(requester_jid, self._card(rec, "created", rec["lang"]), n)]
            if (self._licence_held(rec) and self.s["expired_licence_policy"] == "block"
                    and not self.is_admin(requester_jid)):
                # the caption already carries the licence line (the one chat warning to the requester); the owners are
                # pinged ONCE per request, now instead of at YES. An EDIT rebuild of a pass that already pinged them
                # (replaces) inherits the mark and pings nobody again.
                old = db["passes"].get(str(replaces)) if replaces else None
                told = (old or {}).get("timers", {}).get("licence_told")
                rec["timers"]["licence_told"] = told or now
                if not told:
                    acts += self._owner_acts(T.owner("licence", n=n), n, skip=(requester_jid,))
        return _finalize(acts, requester_jid, f"{n}:created")

    # ---- incoming messages ------------------------------------------------------------------------------
    def handle(self, sender, text, msg_id, msg_ts, now=None, role=None, quoted=None, source="typed", claimed=False):
        """-> (consumed, actions). consumed False = not an approval message, normal chat handles it.
        role: the caller's role for this sender ('approver' means it never reaches the model).
        quoted: the text of our own message this one swipe-replies to ('' = it quotes something else, None = no quote).
        source: only 'typed' approves or rejects; 'caption' (on a document / photo), 'forwarded' and 'unknown' never.
        claimed: another desk (a draft correction, a DC correction, an open request) takes this text."""
        now = self.clock() if now is None else now
        # A reply WhatsApp delivers late (PC was off) is judged at its own timestamp: an expiry that was due
        # by the time it was written applies first (a reply written after the 24 h expiry does not count;
        # one written before it does), then the reply, then whatever else is due now.
        written = min(now, msg_ts) if isinstance(msg_ts, (int, float)) else now
        acts = self.due_actions(written, expire_only=written != now)
        text = W.clean(text)
        if not sender or not msg_id:
            return False, acts + (self.due_actions(now) if written != now else [])
        k = seen_key(sender, msg_id)
        with self.store.tx() as db:
            self._langs = db.setdefault("lang", {})
            now_lang = written_lang(text)
            if now_lang:
                self._langs[seen_key(sender, "lang")] = now_lang
            if k in db["seen"]:
                consumed, out = bool(db["seen"][k].get("consumed")), []
            else:
                self._msg_from, self._msg_text = sender, text    # replies to the writer follow their language
                try:
                    consumed, out = self._handle(db, sender, text, msg_ts, now, role, quoted, source, claimed)
                finally:
                    self._msg_from, self._msg_text = None, ""
                db["seen"][k] = {"at": now, "consumed": bool(consumed)}
        acts += _finalize(out, sender, k)
        if written != now:
            acts += self.due_actions(now)
        return consumed, acts

    def _pure_approver(self, db, sender, role):
        if not self.roles_of(sender) or self.is_owner(sender):
            return False
        if role is not None:
            return role == "approver"
        return not any(r["requester"] == sender for r in db["passes"].values())

    def _old(self, msg_ts, since) -> bool:
        return msg_ts is None or since is None or msg_ts < since

    def _quoted_passes(self, db, quoted) -> list:
        """The pass numbers one of our messages is about (its label, 'pass N', 'رقم N', or the 'N: ...' list lines)."""
        t = W.clean(quoted)
        return [n for n in db["passes"]
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(self.label(n))}(?!\d)|(?:\bpass|رقم)\s*[:*#]*\s*{n}(?!\d)|"
                             rf"(?m:^\s*{n}:)", t, re.I)]

    def _approver_note(self, text, my_roles) -> list:
        snippet = " ".join(text.split())[:80]
        return self._owner_acts(T.owner("approver_chat", role=my_roles[0].upper(), snippet=snippet), None)

    def _how_no(self, who, rec, sender) -> list:
        if who == "req":
            return [self._req(rec, "how_no")]
        return [_act(sender, self._ap(sender, "how_no", who, n=rec["id"]), rec["id"])]

    def _handle(self, db, sender, text, msg_ts, now, role, quoted=None, source="typed", claimed=False):
        my_roles = self.roles_of(sender)
        pure = self._pure_approver(db, sender, role)
        if not text:
            return pure, []
        reply = W.parse(text)

        ov = W.override_num(text)
        if source != "typed":
            # a caption, a forwarded message or one whose origin cannot be told never approves or rejects
            events = self._events(db, sender, my_roles, msg_ts)
            # a pure approver is never met with silence; a caption's file is still handled as usual
            if events and (pure or (reply or ov) and source != "caption"):
                who, rec, _ = events[-1]
                self._log(rec, who, "not_typed", source, now)
                note = self._approver_note(text, my_roles) if pure and not (reply or ov) else []
                if who == "req":
                    return True, [self._req(rec, "not_typed")] + note
                return True, [_act(sender, self._ap(sender, "not_typed", who, n=rec["id"]), rec["id"])] + note
            if source == "caption" or reply or ov:
                return pure, []
        if ov and self.is_owner(sender):
            return True, self._override(db, sender, ov, now)

        # "NO 1168, 1169": one "no" names one pass. More of them reject nothing, and every number is named back
        if reply and reply.kind == "no" and reply.num:
            more, only = W.more_nums(reply.reason)
            if not (only or any(n in db["passes"] for n in more)):
                more = []
            more += W.again_nums(reply.reason, {n for n, r in db["passes"].items()
                                                if r["state"] in OPEN_STATES and n != reply.num})
            events = self._events(db, sender, my_roles, msg_ts)
            if events and more:
                who, rec, _ = events[-1]
                cmds = ", ".join(f"NO {n}" for n in dict.fromkeys([reply.num] + more))
                self._log(rec, who, "no_with_several_numbers", "", now)
                if who == "req":
                    return True, [self._req(rec, "one_at_a_time", cmds=cmds)]
                return True, [_act(sender, self._ap(sender, "one_at_a_time", who, n=reply.num, cmds=cmds), rec["id"])]

        # an approver who said "no" and was asked why: this message is the reason
        lapsed = skipped = None
        for r in my_roles if source == "typed" else ():
            for rec in _open(db, STATE_OF[r]):
                if rec.get("awaiting_reason") != r:
                    continue
                written = min(now, msg_ts) if self._timed(msg_ts) else now
                if written - (rec.get("asked_why_at") or 0) > WHY_WINDOW_S:
                    rec["awaiting_reason"], lapsed = None, (r, rec)
                    continue
                if quoted is not None and self._quoted_passes(db, quoted) != [rec["id"]]:
                    continue                                  # it answers another message
                if reply and reply.num and reply.num != rec["id"]:
                    continue
                if (reply is None or reply.kind == "no") and W.does_not_act(text, reply.reason if reply else None):
                    skipped = (r, rec)
                    continue                                  # a question / command / politeness: not the reason
                if self._old(msg_ts, rec["sent"].get(r)):
                    # written before we asked: not the reason, and never silence (a true duplicate, the same message
                    # id, never gets here: handle() skips seen messages)
                    self._log(rec, r, "ignored_old_message", "reason", now)
                    return True, [_act(sender, self._ap(sender, "reason_old", r, n=rec["id"]), rec["id"])]
                if reply and reply.kind == "yes":
                    rec["awaiting_reason"] = None          # changed their mind: handle normally below
                    self._log(rec, r, "changed_mind", "", now)
                    break
                if reply and reply.kind == "no" and not reply.reason:
                    return True, [_act(sender, self._ap(sender, "why", r, n=rec["id"]), rec["id"])]
                if reply is None and W.not_a_reason(text):
                    # a bare "send" / "sure" after a no: not the reason (it would reject the pass they now want to
                    # approve) -- the 'reply OK' line once, then quiet. Any longer text is the reason.
                    hint = self._hint(db, sender, text, my_roles, msg_ts, now)
                    if hint is not None:
                        return True, hint
                reason = reply.reason if (reply and reply.kind == "no") else text
                return True, self._reject(db, rec, r, sender, reason, now)

        if STATUS_RX.match(text):
            return True, [self._status(db, sender, my_roles, now)]

        # which card does this answer? a rejection needs a pass number or a swipe-reply to that pass's message
        about = self._quoted_passes(db, quoted) if (reply and quoted is not None) else []
        chatty = False
        if reply and len(about) == 1 and reply.num and reply.num != about[0]:
            # the number and the swiped card disagree: ask, never pick
            events = self._events(db, sender, my_roles, msg_ts)
            if events:
                who, rec, _ = events[-1]
                ids = list({e[1]["id"]: e[1] for e in events}.values())
                if who == "req":
                    return True, [self._req_list(rec, "pick" if reply.kind == "yes" else "which",
                                                 [x["id"] for x in ids])]
                return True, [self._ap_list(sender, "pick" if reply.kind == "yes" else "which", who, ids)]
            return pure, []
        if reply and reply.kind == "no":
            skip = W.does_not_act(text, reply.reason)
            if claimed and not reply.num and len(about) == 1 and db["passes"][about[0]]["state"] == AWAIT_PROCEED:
                return False, []                  # 'no, the plate is ...' on the draft card: the correction desk's
            if not skip and (reply.num or len(about) == 1):
                reply = replace(reply, num=reply.num or about[0])
            else:
                # not accepted. One short 'how to reject' card when it may be meant for a pass, else ordinary chat
                bare = not reply.num and not reply.reason
                waiting = _one_per_pass(self._cands(db, sender, reply, my_roles))
                if not waiting and not reply.num:        # 'cancel it' from the CM: a requester's word, still say how
                    waiting = _one_per_pass([e[:2] for e in self._events(db, sender, my_roles, msg_ts)])
                ask = bool(waiting) and bool(
                    pure or reply.num or (about and skip != "chat")
                    or (bare and len(waiting) == 1 and quoted is None)
                    or (not bare and not skip and not claimed))
                if ask:          # written before we asked: the 'sent before' line below answers it
                    who, rec = waiting[0]
                    ask = not self._old(msg_ts, rec["created"] if who == "req" else rec["sent"].get(who))
                if ask:
                    who, rec = waiting[0]
                    self._log(rec, who, "no_without_number", "", now)
                    if len(waiting) > 1 and not reply.num:
                        if who == "req":
                            return True, [self._req_list(rec, "which", [x["id"] for _, x in waiting])]
                        return True, [self._ap_list(sender, "which", who, [c[1] for c in waiting])]
                    return True, self._how_no(who, rec, sender)
                if not (bare and quoted is None):
                    chatty, reply = bool(reply.reason) and skip is not None, None
        elif reply and quoted is not None:
            if len(about) == 1:
                reply = replace(reply, num=about[0])
            elif not about and not reply.num:        # the yes answers something that is no pass
                events = self._events(db, sender, my_roles, msg_ts)
                if events and pure:
                    who, rec, _ = events[-1]
                    ids = list({e[1]["id"]: e[1] for e in events}.values())
                    return True, [self._ap_list(sender, "pick", who, ids)]
                return pure, []

        if not reply:
            # asked why and got something else, or a reason that came too late: say how, never silence
            missed = skipped or (lapsed if not W.does_not_act(text) else None)
            if missed and pure:
                who, rec = missed
                return True, self._how_no(who, rec, sender) + self._approver_note(text, my_roles)
            # a requester's text another desk takes (it names a plate): a request, not an attempt at the OK
            theirs = claimed and all(e[0] == "req" for e in self._events(db, sender, my_roles, msg_ts))
            hint = None if chatty or skipped or theirs else self._hint(db, sender, text, my_roles, msg_ts, now)
            if hint is not None:
                return True, hint
            if pure:
                return True, self._approver_note(text, my_roles)
            return False, []

        yes, num = reply.kind == "yes", reply.num
        cands = self._cands(db, sender, reply, my_roles)

        if yes:
            held = [c for c in cands if c[0] != "req" and c[1]["requester"] == sender
                    and not self._aimed(c[0], c[1], reply, msg_ts, my_roles, now)]
            if held:
                cands = [c for c in cands if c not in held]
                if not cands:
                    rec = held[0][1]
                    cm_at = self._double_tap(held[0][0], rec, reply, my_roles, msg_ts, now)
                    if cm_at is not None:
                        # the same person as CM and RE, APPROVE inside the (configured) window after their own CM
                        # signature: never both stages from one double tap. Every held tap gets the line: never silent
                        self._log(rec, "re", "self_approval_held", "double_tap", now)
                        lang = self._lang_of(rec["requester"]) or rec.get("lang", "en")
                        return True, [self._req(rec, "double_tap", window=T.window(self.double_tap_s, lang))]
                    self._log(rec, held[0][0], "self_approval_held", "", now)
                    return True, [self._already(rec)]
            # one person holds BOTH the CM and RE stages of a pass someone else raised (staff raise, the owner signs):
            # an OK inside double_tap_s of their own CM signature is a double tap, never the RE signature (0: off)
            tapped = [c for c in cands if c[0] == "re" and "cm" in my_roles and c[1]["requester"] != sender
                      and self._cm_recent(c[1], msg_ts, now)]
            if tapped:
                cands = [c for c in cands if c not in tapped]
                if not cands:
                    return True, self._double_tap_reply(tapped[0][1], sender, msg_ts, now)

        pending = {x["id"] for r in my_roles for x in _open(db, STATE_OF[r])} | {
            x["id"] for x in _open(db, AWAIT_PROCEED, None, sender)}
        if not cands and yes and (not num or num in pending):
            # an OK word this sender may not use here (a requester's 'approve' while their draft waits): the
            # 'reply OK' line once, not chat. 'ok 9999' (no such pass pending): the no-pending line below.
            hint = self._hint(db, sender, text, my_roles, msg_ts, now)
            if hint is not None:
                return True, hint
        if not cands:
            return self._no_candidate(db, sender, reply, my_roles, pure, now, msg_ts)

        cands = _one_per_pass(cands)
        waiting_on_me = [x for r in my_roles for x in _open(db, STATE_OF[r])]
        approver_cands = [c for c in cands if c[0] != "req"]
        if len(cands) > 1 or (approver_cands and not num and len(waiting_on_me) != 1):
            # several passes: one bare OK never picks one (owner, 2026-11-13: OK must answer the pass's own message)
            if all(c[0] == "req" for c in cands):
                if yes and not self._once(db, sender, my_roles, msg_ts, now):
                    return True, []
                ids = list(dict.fromkeys(x["id"] for _, x in cands))
                return True, [self._req_list(cands[0][1], "pick" if yes else "which", ids)]
            if yes and not self._once(db, sender, my_roles, msg_ts, now):
                return True, []          # the same set of waiting passes was already listed to this sender
            r0 = approver_cands[0][0] if approver_cands else my_roles[0]
            pool = [c[1] for c in cands] + waiting_on_me
            return True, [self._ap_list(sender, "pick" if yes else "which", r0, pool)]

        who, rec = cands[0]
        if who == "req":
            if self._old(msg_ts, rec["created"]):
                # written before the draft was ready (or undated): never counted, never silent
                self._log(rec, "requester", "ignored_old_message", "", now)
                return True, [self._req(rec, "before_ready" if self._timed(msg_ts) else "resend")]
            if yes:
                return True, self._proceed(db, rec, now)
            rec["state"], rec["finished"] = CANCELLED, now
            self._purge_clean(rec, now)
            self._log(rec, "requester", "cancelled", "", now)
            return True, [self._req(rec, "cancelled")]

        # approver: a message from before we asked never counts (replayed history after a reconnect);
        # a word without a pass number counts only when exactly one pass waits on this approver (checked above)
        if self._old(msg_ts, rec["sent"].get(who)):
            if yes and self._after_own_cm(rec, who, sender, my_roles, msg_ts):
                # one person who is CM and RE, a second tap written after their own CM signature but before the RE
                # stage was asked (rec.sent.re is the time the CM tap was PROCESSED). The guard is off (or the tap
                # is outside its window, checked above): it is the RE signature, never dropped.
                return True, self._approve(db, rec, who, sender, now, signed_at=msg_ts)
            # any other reply written before we asked (replayed history, a late delivery): one short line, never
            # silence. (A true duplicate, the same message id, never gets here: handle() skips seen messages.)
            self._log(rec, who, "ignored_old_message", "", now)
            key = "before_ask" if self._timed(msg_ts) else "resend"
            return True, [_act(sender, self._ap(sender, key, who, n=rec["id"]), rec["id"])]
        if yes:
            return True, self._approve(db, rec, who, sender, now, signed_at=msg_ts)
        if reply.reason:
            return True, self._reject(db, rec, who, sender, reply.reason, now)
        rec["awaiting_reason"], rec["asked_why_at"] = who, now
        self._log(rec, who, "said_no_asked_why", "", now)
        return True, [_act(sender, self._ap(sender, "why", who, n=rec["id"]), rec["id"])]

    def _cands(self, db, sender, reply, my_roles) -> list:
        yes, num, cands = reply.kind == "yes", reply.num, []
        if reply.requester_ok:
            if yes or not num:
                cands += [("req", r) for r in _open(db, AWAIT_PROCEED, num, sender)]
            else:
                cands += [("req", r) for s in OPEN_STATES for r in _open(db, s, num, sender)]
        if reply.approver_ok:
            for r in my_roles:
                cands += [(r, x) for x in _open(db, STATE_OF[r], num)]
        return cands

    def _double_tap(self, role, rec, reply, my_roles, msg_ts, now):
        """The time of this person's own CM signature when the double-tap window is WHY this approver-only APPROVE at
        the RE stage was held (someone who is CM too, a real message time within double_tap_s of that signature);
        None for any other hold (no message time, a plain YES ...), which keeps the 'already' line, and when off."""
        if self.double_tap_s <= 0 or role != "re" or "cm" not in my_roles or reply.word not in W.APP_ONLY_YES:
            return None
        if not isinstance(msg_ts, (int, float)) or isinstance(msg_ts, bool):
            return None
        cm_at = (rec["approved"].get("cm") or {}).get("at")
        ts = msg_ts if now is None else min(now, msg_ts)
        return cm_at if cm_at is not None and ts - cm_at <= self.double_tap_s else None

    @staticmethod
    def _timed(msg_ts) -> bool:
        return isinstance(msg_ts, (int, float)) and not isinstance(msg_ts, bool)

    def _cm_recent(self, rec, msg_ts, now) -> bool:
        """The pass's CM signature is at most double_tap_s old at this message (its own time, never ahead of ours).
        Always False when the guard is off (0). A message with no time is left alone here: it can never sign (_old)."""
        if self.double_tap_s <= 0:
            return False
        cm_at = (rec["approved"].get("cm") or {}).get("at")
        return self._timed(msg_ts) and cm_at is not None and min(now, msg_ts) - cm_at <= self.double_tap_s

    def _after_own_cm(self, rec, who, sender, my_roles, msg_ts) -> bool:
        """The RE stage, the sender holds the CM role and signed THIS pass's CM, and the message was written at or
        after that signature (outside the double-tap window, which _cands already held)."""
        if who != "re" or "cm" not in my_roles or not self._timed(msg_ts):
            return False
        cm = rec["approved"].get("cm") or {}
        if cm.get("at") is None or cm.get("by", sender) != sender:     # (older records carry no 'by')
            return False
        if self.double_tap_s > 0 and msg_ts - cm["at"] <= self.double_tap_s:
            return False
        return msg_ts >= cm["at"]

    def _window(self, to) -> str:
        return T.window(self.double_tap_s, "ar" if self._arabic(to) else "en")

    def _double_tap_reply(self, rec, sender, msg_ts, now) -> list:
        """The approver (CM and RE in one person) after a held double tap on a pass someone else raised: the
        'not counted, send APPROVE again' line on EVERY held tap (a silent drop read as 'the bot is not responding')."""
        self._log(rec, "re", "double_tap_held", "", now)
        return [_act(sender, self._ap(sender, "double_tap", "re", n=rec["id"], window=self._window(sender)), rec["id"])]

    def _aimed(self, role, rec, reply, msg_ts, my_roles=(), now=None) -> bool:
        """Is this YES from the pass's own requester clearly meant as the approval at this stage?"""
        if not isinstance(msg_ts, (int, float)):
            return False
        ts = msg_ts if now is None else min(now, msg_ts)    # a phone clock ahead of ours never skips the window
        recent = lambda t: t is not None and ts - t <= SELF_APPROVAL_WINDOW_S
        if reply.word in W.APP_ONLY_YES:
            # this person signed the CM stage inside the double-tap window (approvals.self_approval_window_s; 0 =
            # off): a double-tapped APPROVE (with or without the number) must not sign the RE stage too
            prev = (rec["approved"].get("cm") or {}).get("at") if role == "re" and "cm" in my_roles else None
            if prev is not None and self.double_tap_s > 0 and ts - prev <= self.double_tap_s:
                return False
            return True        # "APPROVE" / "موافق" can never repeat the requester's own YES
        asked = rec["sent"].get(role)
        return asked is not None and not recent(asked)

    def _hint(self, db, sender, text, my_roles, msg_ts, now):
        """A message that is not the one-word OK but looks like an attempt at one ('ok send it', 'approve 1016',
        a quoted pass number) while something waits on this sender: ONE short 'reply OK' line per event (a pass
        asked of this approver / a draft waiting for this requester's go-ahead), then silence. None: not an attempt,
        or nothing waits (normal chat)."""
        events = self._events(db, sender, my_roles, msg_ts)
        if not events or not W.approval_like(text, [e[1]["id"] for e in events]):
            return None
        fresh = self._mark(events)
        if not fresh:
            self._log(events[-1][1], events[-1][0], "hint_repeat_silent", "", now)
            return []
        who, rec, _ = fresh[-1]
        self._log(rec, who, "hint_reply_ok", "", now)
        ap = [e for e in events if e[0] != "req"]
        req = [e for e in events if e[0] == "req"]
        if ap:
            if len({e[1]["id"] for e in ap}) > 1:
                return [self._ap_list(sender, "pick", ap[0][0], [e[1] for e in ap])]
            return [_act(sender, self._ap(sender, "hint", ap[0][0], n=ap[0][1]["id"]), ap[0][1]["id"])]
        ids = list(dict.fromkeys(e[1]["id"] for e in req))
        if len(ids) > 1:
            return [self._req_list(req[0][1], "pick", ids)]
        return [self._req(req[0][1], "hint")]

    def _ap_list(self, sender, key, role, passes):
        """The 'pick' / 'which' line to an approver, count-aware: one distinct pass gets the singular wording
        ('Gate pass 4 is waiting'), never 'Several passes waiting' over a one-line list."""
        pool = sorted({x["id"]: x for x in passes}.values(), key=lambda x: int(x["id"]))
        lines = "\n".join(f"{x['id']}: {_desc(x)}" for x in pool)
        key = key if len(pool) > 1 else key + "_one"
        return _act(sender, self._ap(sender, key, role, first=pool[0]["id"], lines=lines),
                    pool[0]["id"] if len(pool) == 1 else None)

    def _req_list(self, rec, key, ids):
        """The requester's 'pick' / 'which' line, count-aware like _ap_list."""
        key = key if len(ids) > 1 else key + "_one"
        return self._req(rec, key, ids=", ".join(self.label(i) for i in ids), first=ids[0])

    def _events(self, db, sender, my_roles, msg_ts):
        """What waits on this sender: (role, pass, when it was asked) per approver stage, ('req', draft, created)."""
        events = [(r, x, x["sent"].get(r)) for r in my_roles for x in _open(db, STATE_OF[r])]
        events += [("req", x, x["created"]) for x in _open(db, AWAIT_PROCEED, None, sender)]
        return [e for e in events if not self._old(msg_ts, e[2])]

    @staticmethod
    def _mark(events) -> list:
        """Mark every event as answered with a 'reply OK' / list line; -> the ones that had not been yet."""
        fresh = [e for e in events if (e[1].get("hinted") or {}).get(e[0]) != e[2]]
        for who, rec, at in events:
            rec.setdefault("hinted", {})[who] = at
        return fresh

    def _once(self, db, sender, my_roles, msg_ts, now) -> bool:
        """The several-passes line: once per sender per set of waiting passes (shared with the 'reply OK' hint).
        A new pass joining the set makes it new again. False: already said, stay quiet (ban safety)."""
        events = self._events(db, sender, my_roles, msg_ts)
        if not events:
            return False         # every ask is newer than this message (replayed history): no line at all
        if self._mark(events):
            return True
        self._log(events[-1][1], events[-1][0], "pick_repeat_silent", "", now)
        return False

    def _already(self, rec):
        words = T.STATE_WORDS.get(rec.get("lang", "en"), T.STATE_WORDS["en"])
        return self._req(rec, "already", state=words[rec["state"]])

    def _no_candidate(self, db, sender, reply, my_roles, pure, now, msg_ts=None):
        num = reply.num
        rec = db["passes"].get(num) if num else None
        if rec is not None:
            if reply.requester_ok and rec["requester"] == sender:
                return True, [self._already(rec)]
            if my_roles:
                r = next((x for x in my_roles if rec["approved"].get(x)), my_roles[0])
                key = ("already_signed" if rec["approved"].get(r) else
                       "expired" if rec["state"] == EXPIRED else "not_waiting")
                self._log(rec, r, "late_reply", key, now)
                return True, [_act(sender, self._ap(sender, key, r, n=num), num)]
            return False, []
        if num and my_roles:
            return True, [_act(sender, self._ap(sender, "no_such", my_roles[0], n=num))]
        if num and any(r["requester"] == sender for r in db["passes"].values()) and reply.requester_ok:
            return True, [_act(sender, T.requester(self._lang_of(sender) or "en", "no_such", n=num))]
        # the requester's YES / ok again soon after their pass went to the CM or the RE (a double tap, a slow network,
        # 'ok' after "CM approved"): the "already with the CM / RE" note at once from here, ONCE per stage, then quiet.
        # (It used to fall through to the model, whose slow reply carried the same note ~20 s later.) Only within
        # DUP_WINDOW_S of that step: a yes / ok hours later is chat (or an open request's) and is not consumed.
        if reply.kind == "yes" and not num and reply.word not in W.APP_ONLY_YES and isinstance(msg_ts, (int, float)):
            ts = min(now, msg_ts)
            dup = [x for s in (AWAIT_CM, AWAIT_RE) for x in _open(db, s, None, sender)
                   if x["sent"].get(ROLE_OF[s]) is not None and not self._old(msg_ts, x["created"])
                   and ts - x["sent"][ROLE_OF[s]] <= DUP_WINDOW_S]
            if dup:
                rec = max(dup, key=lambda x: x["sent"][ROLE_OF[x["state"]]])
                mark = f"{rec['state']}:{rec['sent'][ROLE_OF[rec['state']]]}"
                hinted = rec.setdefault("hinted", {})
                prev = hinted.get("dup") if isinstance(hinted.get("dup"), dict) else {}
                if prev.get("mark") == mark:
                    if ts - float(prev.get("at") or 0) <= SELF_APPROVAL_WINDOW_S:   # a burst of taps: quiet
                        self._log(rec, "requester", "duplicate_yes_silent", "", now)
                        return True, []
                else:                            # (a late-delivered ok written before the step also gets it: true)
                    hinted["dup"] = {"mark": mark, "at": ts}
                    self._log(rec, "requester", "duplicate_yes", "", now)
                    return True, [self._already(rec)]
                # the note was given already and this is not a quick repeat: chat (or the open request) handles it
        # a late bare 'ok' from an approver who never chats with the model: 'already signed'. Anyone else with
        # nothing waiting (the owner, a requester who also approves) is just chatting: not consumed.
        # (the OK carries no number, so the latest of: a pass they signed / one that expired waiting on them)
        if pure and my_roles and reply.kind == "yes":
            window = self.s["late_reply_window_h"] * H
            recent = []
            for x in db["passes"].values():
                for r in my_roles:
                    if x["approved"].get(r) and now - x["approved"][r]["at"] <= window:
                        recent.append((x["approved"][r]["at"], int(x["id"]), x, r, "already_signed"))
                    elif (x["state"] == EXPIRED and x["sent"].get(r) is not None and not x["approved"].get(r)
                          and now - (x.get("finished") or 0) <= window):
                        recent.append((x.get("finished") or 0, int(x["id"]), x, r, "expired"))
            if recent:
                _, _, last, r, key = max(recent, key=lambda e: (e[0], e[1]))
                self._log(last, r, "late_reply", key, now)
                return True, [_act(sender, self._ap(sender, key, r, n=last["id"]), last["id"])]
        if pure:
            return True, self._owner_acts(T.owner("approver_chat", role=my_roles[0].upper(), snippet=reply.word), None)
        return False, []

    # ---- STATUS / EDIT support ----------------------------------------------------------------------------
    def _status(self, db, sender, my_roles, now=None):
        """STATUS: the sender's open passes (as requester) and those waiting on them (as CM / RE)."""
        lang = self._lang_of(sender) or "en"
        words = T.STATE_WORDS.get(lang, T.STATE_WORDS["en"])
        mine = [r for r in db["passes"].values() if r["state"] in OPEN_STATES
                and (r["requester"] == sender or ROLE_OF.get(r["state"]) in my_roles)]
        tt = T.STATUS.get(lang, T.STATUS["en"])
        if not mine:
            return _act(sender, tt["none"])
        now = self.clock() if now is None else now
        lines = [tt["line"].format(label=self.label(r["id"]), desc=_desc(r), state=words[r["state"]],
                                   wait=_waited(r, now, lang))
                 for r in sorted(mine, key=lambda r: int(r["id"]))]
        return _act(sender, "\n".join([tt["head"]] + lines))

    def pending_for(self, requester) -> list[str]:
        """Numbers of the requester's passes waiting for their YES (oldest first)."""
        db = self.store.read()
        return [r["id"] for r in _open(db, AWAIT_PROCEED, requester=requester)]

    def requested_recently(self, requester, window_s: float = 24 * 3600, now=None) -> bool:
        """True when this person REQUESTED a pass that is still open (any stage) or finished within `window_s`: the bot's
        status messages about their own pass (approved card + PDF, rejection, expiry) are theirs to receive."""
        now = self.clock() if now is None else now
        for r in self.store.read()["passes"].values():
            if r.get("requester") != requester:
                continue
            if r["state"] in (AWAIT_PROCEED, AWAIT_CM, AWAIT_RE):
                return True
            fin = r.get("finished")
            if isinstance(fin, (int, float)) and now - fin <= window_s:
                return True
        return False

    def waiting_on(self, jid) -> list[str]:
        """Numbers of the passes waiting for THIS person as CM / RE (their approval, not their go-ahead)."""
        db = self.store.read()
        return [r["id"] for role in self.roles_of(jid) for r in _open(db, STATE_OF[role])]

    def withdraw(self, n, requester, now=None, why="edited") -> bool:
        """EDIT rebuilt the pass under a new number: the old draft is cancelled quietly (no message)."""
        now = self.clock() if now is None else now
        with self.store.tx() as db:
            rec = db["passes"].get(str(n))
            if not rec or rec["state"] != AWAIT_PROCEED or rec["requester"] != requester:
                return False
            rec["state"], rec["finished"] = CANCELLED, now
            self._purge_clean(rec, now)
            self._log(rec, "requester", "withdrawn", why, now)
        return True

    # ---- transitions ------------------------------------------------------------------------------------
    def _not_twice(self, sender, acts) -> list:
        """One message per event: an approver who is also an owner hears a failed stamp from the owners' line only."""
        return [] if self.is_owner(sender) else acts

    def _reason(self, why: str, lang: str) -> str:
        """The block reason in the reader's language: the sign card's own wording where there is one."""
        if lang != "ar":
            return why
        key = next((k for mark, k in (("signature boxes", "no_boxes"), ("changed or is missing", "file_changed"),
                                      ("image", "no_image")) if mark in why), None)
        return AS.NEXT["ar"][key] if key else why

    def _blocked_line(self, to, rec, why) -> str:
        if self._lang_of(to) == "ar":
            return f"⛔ تعذر اعتماد أو إرسال التصريح {self.label(rec['id'])}: {self._reason(why, 'ar')}"
        return T.owner("unsafe", n=rec["id"], why=why)

    def _block(self, rec, why, now, requester_key="unsafe"):
        self._log(rec, "system", "blocked", why, now)
        rec["blocked_why"] = why
        me = rec["requester"] if requester_key else None
        acts = []
        if me and self.is_owner(me):        # "the owners are told" would tell this person nothing: give the reason
            acts.append(_act(me, self._blocked_line(me, rec, why), rec["id"]))
        elif me:
            acts.append(self._req(rec, requester_key))
        return acts + [_act(o, self._blocked_line(o, rec, why), rec["id"]) for o in self.s["owners"] if o != me]

    def _licence_held(self, rec) -> bool:
        expired = set((rec.get("meta") or {}).get("expired") or [])
        return bool(expired & set(self.s["blocking_docs"]))

    def _proceed(self, db, rec, now, quiet=False):
        draft = Path(rec["files"]["draft"])
        if not draft.is_file() or sha256_file(draft) != rec["sha"]["draft"]:
            self._log(rec, "system", "blocked_draft_changed", "", now)
            return [self._req(rec, "changed")]
        missing = S.missing_anchors(draft)
        if missing:
            return self._block(rec, "signature boxes not found on the pass", now)
        warn = []
        if self._licence_held(rec):
            block = self.s["expired_licence_policy"] == "block" and not rec.get("override")
            if block and self.is_admin(rec["requester"]):     # the same rule as their sign order
                rec["override"] = {"at": now, "by": "admin_ok"}
                self._log(rec, "admin", "licence_override", "admin's own OK", now)
            elif block:
                self._log(rec, "system", "held_expired_licence", "", now)
                acts = [self._req(rec, "licence")]
                if not rec["timers"].get("licence_told"):
                    rec["timers"]["licence_told"] = now
                    acts += self._owner_acts(T.owner("licence", n=rec["id"]), rec["id"])
                return acts
            warn = [self._req(rec, "licence_warn")]
        send = draft
        if self.s["stamp_image"]:
            try:
                img = S.safe_image(self.s["signatures_dir"], self.s["stamp_image"])
                out = draft.with_name(f"{draft.stem}__stamped.pdf")
                S.stamp_company(draft, out, img, at=now, pass_no=rec["id"])
            except S.StampRefused as e:
                return self._block(rec, f"company stamp: {e}", now)
            rec["files"]["stamped"], rec["sha"]["stamped"] = str(out), sha256_file(out)
            send = out
        else:
            self._log(rec, "system", "no_company_stamp_configured", "", now)
        try:
            cm = self._approver_jid("cm")
        except ApprovalError as e:
            return self._block(rec, str(e), now)
        try:
            send = self._send_copy(rec, "stamped" if rec["files"].get("stamped") else "draft", send, now)
        except S.StampRefused as e:
            return self._block(rec, f"test watermark: {e}", now)
        rec["state"], rec["sent"]["cm"] = AWAIT_CM, now
        self._log(rec, "requester", "proceed", "", now)
        self._log(rec, "system", "sent_to_cm", f"sha={rec['sha'].get('stamped') or rec['sha']['draft']}", now)
        if quiet:                  # an admin's sign order: the CM is not asked, the order itself signs for the CM
            return []
        # the requester's one-line "sent to the CM" goes first: rendering / handing over the PDF takes seconds
        return [self._req(rec, "sent_cm"), self._ask(rec, "cm", send)] + warn

    # ---- test mode: watermarked copies -----------------------------------------------------------------
    @property
    def test_mode(self) -> bool:
        return self.s["mode"] == "test"

    def _send_copy(self, rec, kind, src, now):
        """The file that leaves the engine for this step. Live: the working file itself. Test: a copy with the
        'TEST - NOT VALID' watermark on every page (on top of stamp and signatures); the clean working file
        stays internal (it is the input of the next stamp) and is deleted when the pass ends."""
        if not self.test_mode:
            return src
        src = Path(src)
        out = src.with_name(f"{Path(rec['files']['draft']).stem}__{kind}__TEST.pdf")
        S.watermark(src, out, rec["id"])
        rec["files"][f"{kind}_test"], rec["sha"][f"{kind}_test"] = str(out), sha256_file(out)
        self._log(rec, "system", "test_watermark", kind, now)
        return out

    def _current_send_file(self, rec, role):
        f = rec["files"]
        if role == "re":
            return f.get("cm_test") or f["cm"]
        if rec["approved"].get("re") and f.get("re"):        # the RE signed first (admin order): the CM signs that copy
            return f.get("re_test") or f["re"]
        return f.get("stamped_test") or f.get("draft_test") or f["stamped"] or f["draft"]

    def _purge_clean(self, rec, now):
        """Test mode only: when a pass ends, delete the un-watermarked working files that carry a stamp or a
        signature, so no clean signed copy produced in test mode stays on disk. SHAs stay in the record/log."""
        if not self.test_mode:
            return
        gone = []
        for kind in ("stamped", "cm", "re"):
            p = rec["files"].get(kind)
            if p and Path(p).exists():
                Path(p).unlink()
                gone.append(kind)
            if p:
                rec["files"][kind] = None
        if gone:
            self._log(rec, "system", "test_clean_copies_deleted", ",".join(gone), now)

    def _ask(self, rec, role, file, key="ask"):
        plate = (rec.get("meta") or {}).get("plate")
        desc_ar = f" ({plate})" if plate else ""
        to = self._approver_jid(role)
        if file and not self._arabic(to):          # English approver (e.g. an owner in the test phase): a card
            return _waits(_act(to, self._card(rec, f"ask_{role}" if key == "ask" else key, "en"), rec["id"], file), role)
        text = self._ap(to, key, role, n=rec["id"], desc_ar=desc_ar)
        if key == "ask" and self._review(rec):          # an Arabic approver reads the notes in Arabic
            from zevbot.gatepass.docread import review_ar
            text += "\n" + "\n".join("🔎 " + review_ar(w) for w in (rec.get("meta") or {}).get("review") or [])
        return _waits(_act(to, text, rec["id"], file), role)

    def _src_key(self, rec, role) -> str:
        """The file this stage signs. Normally CM <- stamped / draft and RE <- the CM's copy. An admin may sign the RE
        stage first (the RE's copy then comes from the stamped / draft file, and the CM later signs the RE's copy)."""
        f, done = rec["files"], rec["approved"]
        other = "re" if role == "cm" else "cm"
        if done.get(other) and f.get(other):
            return other
        return "stamped" if f.get("stamped") else "draft"

    def _approve(self, db, rec, role, sender, now, quiet=False, signed_at=None, admin=False):
        when = signed_at if isinstance(signed_at, (int, float)) else now   # date of the reply itself
        src_key = self._src_key(rec, role)
        src = rec["files"].get(src_key)
        if not src or not Path(src).is_file() or sha256_file(src) != rec["sha"].get(src_key):
            acts = self._block(rec, f"file to sign for the {role.upper()} changed or is missing", now, None)
            return self._not_twice(sender, [_act(sender, self._ap(sender, "all_failed", role, n=rec["id"]), rec["id"])]) + acts
        person = self.s["approvers"][role]
        base = Path(rec["files"]["draft"])
        out = base.with_name(f"{base.stem}__{role}.pdf")
        try:
            sig = S.safe_image(self.s["signatures_dir"], person["signature_file"])
            S.stamp_signature(src, out, role, sig, when, rec["id"], person["name"],
                              extra={"input_sha": rec["sha"][src_key][:16]})
        except S.StampRefused as e:
            acts = self._block(rec, f"{role.upper()} stamp: {e}", now, None)
            return self._not_twice(sender, [_act(sender, self._ap(sender, "all_failed", role, n=rec["id"]), rec["id"])]) + acts
        rec["files"][role], rec["sha"][role] = str(out), sha256_file(out)
        rec["approved"][role] = {"at": when, "name": person["name"], "by": sender}
        if admin:
            rec["approved"][role]["admin_override"] = True
        rec["awaiting_reason"] = None
        self._log(rec, role, "approved", f"stamped sha={rec['sha'][role][:16]}", now)
        # the requester acting as CM / RE (test phase) gets the requester line only, not a second 'signed' line
        both = bool(rec["approved"].get("cm") and rec["approved"].get("re"))
        # an owner who signs last gets the owners' 'done' line with the final PDF, not a 'signed' line too
        quiet = quiet or sender == rec["requester"] or (both and self.s["final_to_owners"] and self.is_owner(sender))
        acts = [] if quiet else [_act(sender, self._ap(sender, "thanks", role, n=rec["id"]), rec["id"])]
        try:
            if both:
                final = base.with_name(f"{base.stem}__FINAL.pdf")
                if self.test_mode:
                    S.watermark(out, final, rec["id"])
                else:
                    tmp = final.with_name(final.name + ".tmp")
                    shutil.copyfile(out, tmp)
                    tmp.replace(final)
            elif role == "cm":
                send = self._send_copy(rec, "cm", out, now)
        except S.StampRefused as e:
            return acts + self._block(rec, f"test watermark: {e}", now, None)
        if not both and role == "re":      # an admin's RE signature before the CM's: the CM signs this copy next
            self._log(rec, "system", "re_signed_before_cm", "admin order", now)
            return acts
        if not both:
            rec["state"], rec["sent"]["re"] = AWAIT_RE, now
            self._log(rec, "system", "sent_to_re", "", now)
            return acts + [self._ask(rec, "re", send), _waits(self._req(rec, "cm_ok"), "re")]
        rec["files"]["final"], rec["sha"]["final"] = str(final), sha256_file(final)
        rec["state"], rec["finished"] = DONE, now
        self._log(rec, "system", "done", f"final sha={rec['sha']['final'][:16]}"
                  + (" test watermark" if self.test_mode else ""), now)
        self._purge_clean(rec, now)
        acts.append(_act(rec["requester"], self._card(rec, "done", rec.get("lang", "en")), rec["id"], final))
        if self.s["final_to_owners"]:
            acts += [_act(o, T.owner("done", n=rec["id"], desc=_desc(rec)), rec["id"], final)
                     for o in self.s["owners"] if o != rec["requester"]]
        return acts

    def _reject(self, db, rec, role, sender, reason, now):
        reason = (reason or "").strip()[:300] or "no reason given"
        rec["state"], rec["reject_reason"], rec["awaiting_reason"], rec["finished"] = REJECTED, reason, None, now
        self._purge_clean(rec, now)
        self._log(rec, role, "rejected", reason, now)
        role_word = T.ROLE_WORDS.get(rec.get("lang", "en"), T.ROLE_WORDS["en"])[role]
        acts = [] if sender == rec["requester"] else [_act(sender, self._ap(sender, "noted", role, n=rec["id"]), rec["id"])]
        lang = rec.get("lang", "en")
        if rec["requester"] == getattr(self, "_msg_from", None):
            lang = self._lang_of(rec["requester"]) or lang
        lang = lang if lang in T.CARD_STATUS else "en"
        acts.append(_act(rec["requester"], self._card(rec, "rejected", lang, role=T.ROLE_WORDS[lang][role],
                                                      reason=reason), rec["id"]))
        if self.s["rejections_to_owners"]:
            acts += self._owner_acts(T.owner("rejected", n=rec["id"], desc=_desc(rec), role=role.upper(),
                                             reason=reason), rec["id"], skip=(rec["requester"], sender))
        return acts

    def _override(self, db, sender, n, now):
        rec = db["passes"].get(n)
        if not rec or rec["state"] != AWAIT_PROCEED or not self._licence_held(rec):
            return [_act(sender, T.owner("override_bad", n=n), n)]
        rec["override"] = {"at": now}
        self._log(rec, "owner", "licence_override", "", now)
        if rec["requester"] == sender:              # an owner overriding their own pass: one line, what to do next
            return [self._req(rec, "cleared")]
        return [_act(sender, T.owner("override_ok", n=n), n), self._req(rec, "cleared")]

    # ---- admin sign orders (owner, 23 Nov: "it must do when said to, no more denying") -----------------
    def admin_sign(self, sender, stages, n, msg_id, now=None, text="", grouped=False) -> tuple[str, list]:
        """An owner / admin ordered the `stages` ('cm' | 're' or a tuple of them, CM first) signature on pass `n`. The
        caller has checked from trusted config that `sender` is an owner / admin; nothing here refuses on policy grounds.
        Runs the normal stamping and sending path exactly as if the CM / RE had approved (company stamp first when the
        requester has not said YES yet; an expired-licence hold is released by the order; RE before CM is allowed) and
        records the order in the audit. ONE card to the admin for the whole order.
        -> ('done', actions) | ('failed', actions) a stage could not be signed (the card names what is missing) |
           The actions are also kept in the store until sent(actions) says they went (redeliver after an error or a crash);
           grouped: the caller reports in its own card, so the per-pass admin card (without a file) is not kept.
           ('none', []) the pass is not on record | ('dead', actions) it ended (rejected, cancelled, expired): nothing
           is signed, not even a PDF of it. A replayed message signs once."""
        now = self.clock() if now is None else now
        stages = (stages,) if isinstance(stages, str) else tuple(stages)
        n = str(int(n))
        k = seen_key(sender, f"adminsign:{msg_id}:{'+'.join(stages)}")
        with self.store.tx() as db:
            rec = db["passes"].get(n)
            if rec is None:
                return "none", []
            self._langs = db.setdefault("lang", {})
            if k in db["seen"]:
                return "done", []
            self._msg_from, self._msg_text = sender, text
            overridden = bool(rec.get("override"))
            try:
                acts, status, held = [], "done", []
                if len(stages) > 1 and rec["state"] in OPEN_STATES:
                    bad = self._admin_ready_all(rec, stages)       # every stage BEFORE any is signed
                    if bad:
                        stage, why = bad
                        lang = self._lang_of(sender) or "en"
                        N = AS.NEXT["ar" if lang == "ar" else "en"]
                        card = _act(sender, AS.card(lang, "cannot", stage, rec["id"], now,
                                                    [("missing", N[why]), ("status", N["nothing"])], "f_fix"), rec["id"])
                        card["admin_card"] = True
                        db["seen"][k] = {"at": now, "consumed": True}
                        return "failed", _finalize([card], sender, k)
                for i, stage in enumerate(stages):
                    status, out = self._admin_sign(db, rec, stage, sender, now, tuple(stages[:i]))
                    if status == "done" and i < len(stages) - 1:
                        # one card for the whole order: the next stage signs on the spot, so no ask, no 'CM approved' line
                        # (kept in `held` in case the next stage still fails: then they go out after all)
                        held, out = [a for a in out if not a.get("admin_card")], []
                    acts = out if status in ("dead", "failed") and i == 0 else acts + out
                    if status == "failed" and i > 0:
                        acts = held + acts
                    if status in ("dead", "failed"):
                        break
                if not overridden and (rec.get("override") or {}).get("by") == "admin_order":
                    # the order released a licence hold: the same line the admin's own OK gets, once per order
                    line = T.requester(self._lang_of(sender) or "en", "licence_warn", label=self.label(n))
                    acts = acts + [_act(sender, line, n)]
            finally:
                self._msg_from, self._msg_text = None, ""
            db["seen"][k] = {"at": now, "consumed": True}
            acts = _finalize(acts, sender, k)
            keep = [a for a in acts if not (grouped and a.get("admin_card") and not a.get("file"))]
            if keep:                        # saved with the signature, in one write
                db.setdefault("unsent", {})[k] = {"at": now, "acts": keep}
        return status, acts

    def unsent(self, now, older_than: float) -> list:
        """The actions of each admin order signed at least `older_than` seconds ago that were never marked sent, as the
        passes stand now: a message about a stage no longer waited for is left out. Given up after UNSENT_KEEP_S."""
        db = self.store.read()
        out, gone = [], []
        for k, e in (db.get("unsent") or {}).items():
            if now - e["at"] < older_than:
                continue
            acts = [a for a in e["acts"] if not a.get("waits")
                    or (db["passes"].get(a["pass"]) or {}).get("state") == STATE_OF[a["waits"]]]
            if acts and now - e["at"] < UNSENT_KEEP_S:
                out.append(acts)
            else:
                gone.append(k)
        if gone:
            with self.store.tx() as tx:
                for k in gone:
                    (tx.get("unsent") or {}).pop(k, None)
        return out

    def sent(self, acts) -> None:
        keys = {a["key"] for a in acts}
        if not keys:
            return
        with self.store.tx() as db:
            for k, e in list((db.get("unsent") or {}).items()):
                if any(a["key"] in keys for a in e["acts"]):
                    del db["unsent"][k]

    def _admin_ready(self, rec, stage, src_key) -> str | None:
        """What stops the `stage` stamp (a key of AS.NEXT), or None when nothing does. Checked BEFORE anything changes."""
        src = rec["files"].get(src_key)
        if not src or not Path(src).is_file() or sha256_file(src) != rec["sha"].get(src_key):
            return "file_changed"
        try:
            S.safe_image(self.s["signatures_dir"], self.s["approvers"][stage]["signature_file"])
        except S.StampRefused:
            return "no_image"
        if S.missing_anchors(src):
            return "no_boxes"
        if stage == "cm" and not rec["approved"].get("re") and not self.s["approvers"]["re"]["jids"]:
            return "no_re"                                  # the RE is asked next: who is the RE?
        if stage == "re" and rec["state"] == AWAIT_PROCEED and not self.s["approvers"]["cm"]["jids"]:
            return "no_cm"                                  # the CM is asked next
        if rec["state"] == AWAIT_PROCEED and self.s["stamp_image"]:
            try:
                S.safe_image(self.s["signatures_dir"], self.s["stamp_image"])    # the company stamp goes on first
            except S.StampRefused:
                return "no_stamp"
        return None

    def _admin_ready_all(self, rec, stages):
        """(stage, key of AS.NEXT) for the first thing that would stop an order for several stages, or None. Every stage is
        checked against what it will sign: the first stage's source file (the later stamps land on its copy, same boxes),
        each stage's image, and who is asked next."""
        src_key = "draft" if rec["state"] == AWAIT_PROCEED else self._src_key(rec, stages[0])
        for stage in stages:
            if rec["approved"].get(stage):
                continue
            why = self._admin_ready(rec, stage, src_key)
            if why:
                return stage, why
        return None

    def _admin_sign(self, db, rec, stage, sender, now, before=()) -> tuple[str, list]:
        lang = self._lang_of(sender) or "en"
        n = rec["id"]
        N = AS.NEXT["ar" if lang == "ar" else "en"]
        W = AS.WORD["ar" if lang == "ar" else "en"]

        def say(kind, rows=(), footer="", file=None):
            if before and kind == "cannot":
                rows = [("status", N["partial"].format(done=" + ".join(W[b] for b in before), stage=W[stage]))] + list(rows)
            a = _act(sender, AS.card(lang, kind, stage, n, now, rows, footer), n, file)
            a["admin_card"] = True
            return a
        st = rec["state"]
        if st in (REJECTED, CANCELLED, EXPIRED):
            return "dead", [say("cannot", [("status", N[st]), ("note", N["nothing"])])]
        if st == DONE or rec["approved"].get(stage):
            self._log(rec, "admin", "admin_order_already_signed", stage, now)
            final = rec["files"].get("final") if st == DONE else None
            final = final if final and Path(final).is_file() else None
            wait = N["complete"] if st == DONE else N["waiting_" + ("re" if stage == "cm" else "cm")]
            return "done", [say("done", [("status", wait)], "", final)]
        def failed(held):
            """The stage was blocked. An owner who gave the order gets the reason in this one card."""
            row = (self._reason(rec.get("blocked_why") or "", "ar" if lang == "ar" else "en")
                   if self.is_owner(sender) and rec.get("blocked_why") else N["not_ready"])
            rec.pop("blocked_why", None)
            return "failed", [say("cannot", [("missing", row)], "f_fix")] + [a for a in held if a["to"] != sender]
        was = st
        rec.pop("blocked_why", None)
        why = self._admin_ready(rec, stage, "draft" if st == AWAIT_PROCEED else self._src_key(rec, stage))
        if why:
            return "failed", [say("cannot", [("missing", N[why])], "f_fix")]
        if st == AWAIT_PROCEED:                    # the requester has not said YES: the order is the go-ahead
            released = self._licence_held(rec) and not rec.get("override")
            if released:
                rec["override"] = {"at": now, "by": "admin_order"}
            held = self._proceed(db, rec, now, quiet=True)      # company stamp; the CM is asked below, with the right copy
            if rec["state"] != AWAIT_CM:
                if released:
                    rec.pop("override", None)               # nothing was signed: the hold stays
                return failed(held)
            if released:
                self._log(rec, "admin", "licence_override", "admin sign order", now)
            why = self._admin_ready(rec, stage, self._src_key(rec, stage))
            if why:
                return "failed", [say("cannot", [("missing", N[why])], "f_fix")]
        early = stage == "re" and not rec["approved"].get("cm")
        self._log(rec, "admin", "admin_override",
                  f"{stage} signed on an admin order; state was {was}" + ("; RE before CM" if early else ""), now)
        acts = self._approve(db, rec, stage, sender, now, quiet=True, admin=True)
        if rec["approved"].get(stage) is None:           # the stamp was refused: _approve already blocked and told the owners
            return failed(acts)
        if early and was == AWAIT_PROCEED:               # nobody asked the CM yet: ask now, with the RE-signed copy
            acts.append(self._ask(rec, "cm", self._send_copy(rec, "re", Path(rec["files"]["re"]), now)))
            if rec["requester"] != sender:
                acts.append(_waits(self._req(rec, "sent_cm"), "cm"))
        rows = [("next", N["final"] if rec["state"] == DONE else N["to_re"] if stage == "cm" else N["to_cm"])]
        if early:
            rows.insert(0, ("note", N["re_first"]))
        mine = rec["requester"] == sender
        fin = rec["files"].get("final") if rec["state"] == DONE else None
        to_me = [a for a in acts if a["to"] == sender and a["file"] and fin and a["file"] == fin]
        final = to_me[0]["file"] if to_me else None
        # the admin hears it once, in the card (with the final PDF when it is done): not also the requester's 'approved'
        # card (the admin raised the pass) or the owners' 'done' message (the admin is an owner)
        acts = [a for a in acts if a not in to_me and not (mine and a["to"] == sender and not a["file"])]
        return "done", [say("signed", rows, "f_pdf" if final else "", final)] + acts

    # ---- timers -----------------------------------------------------------------------------------------
    def due_actions(self, now=None, expire_only=False) -> list[dict]:
        """Reminder after remind_after_h, owners after owners_after_h, expiry at exactly expire_after_h, for the
        requester's go-ahead and for each approver wait. Computed from stored timestamps, so a PC that was off
        fires each overdue step exactly once on start-up (marks are stored), and expiry wins over the others."""
        now = self.clock() if now is None else now
        t = self.s["timers"]
        ra, oa, xa = t["remind_after_h"] * H, t["owners_after_h"] * H, t["expire_after_h"] * H
        out = []
        with self.store.tx() as db:
            self._langs = db.setdefault("lang", {})
            for rec in sorted(db["passes"].values(), key=lambda r: int(r["id"])):
                state = rec["state"]
                if state not in OPEN_STATES:
                    continue
                role = ROLE_OF.get(state)
                start = rec["created"] if state == AWAIT_PROCEED else rec["sent"].get(role)
                if start is None:
                    continue
                waited = now - start
                fired = rec["timers"]
                acts = []
                if waited >= xa:
                    rec["state"], rec["finished"], rec["awaiting_reason"] = EXPIRED, now, None
                    self._purge_clean(rec, now)
                    self._log(rec, "system", "expired", f"{state} after {int(waited // H)} h", now)
                    h = int(t["expire_after_h"])
                    if role:
                        rw = T.ROLE_WORDS.get(rec.get("lang", "en"), T.ROLE_WORDS["en"])[role]
                        acts.append(self._req(rec, "expired_wait", role=rw, h=h))
                        acts += self._owner_acts(T.owner("expired", n=rec["id"], role=role.upper(), h=h), rec["id"],
                                                 skip=(rec["requester"],))
                    else:
                        acts.append(self._req(rec, "expired_proceed", h=h))
                    out += _finalize(acts, None, f"t:{rec['id']}:{state}:expired")
                    continue
                if expire_only:
                    continue
                # one message per person per pass per tick: after the PC was off, the reminder and the owners'
                # note can fall due together; whoever gets the reminder (an owner who is also the requester or the
                # approver) does not get the owners' line on top
                told: set = set()
                if waited >= ra and not fired.get(f"{state}:remind"):
                    fired[f"{state}:remind"] = now
                    self._log(rec, "system", "reminded", state, now)
                    if role:
                        f = self._current_send_file(rec, role)
                        acts = [self._ask(rec, role, f, key="remind")]
                    else:
                        acts = [self._req(rec, "remind")]
                    told |= {a["to"] for a in acts}
                    out += _finalize(acts, None, f"t:{rec['id']}:{state}:remind")
                if waited >= oa and not fired.get(f"{state}:owners"):
                    fired[f"{state}:owners"] = now
                    if state == AWAIT_PROCEED and self._held_told(rec):
                        # a licence-held draft: the owners were told at draft time ("held, OVERRIDE n"); a second
                        # owner line about the same draft is a duplicate
                        self._log(rec, "system", "owners_already_told_held", state, now)
                        continue
                    self._log(rec, "system", "owners_told", state, now)
                    hrs = int(waited // H)
                    text = (T.owner("waited", n=rec["id"], h=hrs, role=role.upper()) if role else
                            T.owner("waited_proceed", n=rec["id"], h=hrs))
                    skip = tuple(told) + ((rec["requester"],) if state == AWAIT_PROCEED else ())
                    out += _finalize(self._owner_acts(text, rec["id"], skip=skip), None,
                                     f"t:{rec['id']}:{state}:owners")
        return out

    def _held_told(self, rec) -> bool:
        """The draft is held for an expired licence (no override) and the owners were already told about it."""
        return (self._licence_held(rec) and self.s["expired_licence_policy"] == "block" and not rec.get("override")
                and bool(rec["timers"].get("licence_told")))
