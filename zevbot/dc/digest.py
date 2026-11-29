"""The morning submittal digest (Phase 2): one WhatsApp message to the owner, at a configured time, saying what changed
since the previous digest. Design: docs/PHASE2_SUBMITTALS.md.

- Today's state comes from SubmittalTracker.snapshot() (read-only against MASTER LOGS and the Gmail index) and is
  compared with the snapshot stored after the last digest: new submittals / revisions, returns and other status
  changes, reissued items, items newly over the overdue threshold, new mail-vs-log notes, new log quirks.
- Nothing changed -> no message at all (the snapshot still advances, the day is closed).
- One message per day. It goes through the normal Outbox (every gate, pacing, rate limit, the daily cap) with the
  idempotency key `notice:digest:<date>`; a "notice:" key never triggers a failure note. Before queueing it checks that
  the daily cap keeps `min_cap_headroom` sends free for replies.
- PC off at the digest time: the first tick after the PC is back (the pilot's start and every scheduler tick) sends it
  late, once. The state file records the day as done; the outbox row (persisted) refuses a second send of the same
  key; a send that never reached the transport (blocked while the bridge reconnects, daily cap) is retried under a new
  key, a send that reached it is never repeated. After `max_late_hours` the day is closed without a message and the
  snapshot is NOT advanced, so tomorrow's digest covers both days.
- The state file (snapshot, claim) holds company references: it lives under gitignored state, never in the repo.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from zevbot.config import SESSIONS, is_dm_jid, mask_id, resolve_repo_path
from zevbot.dc import display as D
from zevbot.dc import submittal_ask as SA
from zevbot.dc.cutoff import DUBAI

DEFAULTS = {"enabled": False, "time": "07:30", "overdue_days": 14, "max_late_hours": 12, "language": "en",
            "min_cap_headroom": 5, "retry_s": 600, "max_tries": 4}
MAX_REFS = 3
STATE_VERSION = 1
FINAL = ("sent", "dry_run", "unknown", "sending")       # reached (or may have reached) the transport: never repeat
# A definite failure after the transport was tried (connection refused, HTTP error): the owner did not get it. Never
# resent the same day (it may be a bad recipient), and the snapshot is NOT advanced, so tomorrow's digest still
# carries today's changes.
WAITING = ("queued", "deferred")


def settings(cfg: dict) -> dict:
    raw = cfg.get("digest") if isinstance(cfg.get("digest"), dict) else {}
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    try:
        hh, mm = str(s["time"]).split(":")
        s["_at"] = _dt.time(int(hh), int(mm))
    except (ValueError, TypeError):
        s["_at"] = _dt.time(7, 30)
    s["enabled"] = s["enabled"] is True
    s["overdue_days"] = max(1, int(s["overdue_days"]))
    s["max_late_hours"] = max(1.0, float(s["max_late_hours"]))
    s["min_cap_headroom"] = max(0, int(s["min_cap_headroom"]))
    s["language"] = "ar" if s["language"] == "ar" else "en"
    return s


# ---------------------------------------------------------------- comparing two snapshots
def diff(prev: dict | None, cur: dict) -> dict:
    """What changed from `prev` to `cur` (snapshots of SubmittalTracker.snapshot()). prev None = the first digest."""
    d = {"first": prev is None, "new": [], "returned": [], "changed": [], "reissued": [], "overdue": [],
         "notes": [], "quirks": []}
    if prev is None:
        return d
    pi = prev.get("items") or {}
    for key, c in (cur.get("items") or {}).items():
        p = pi.get(key)
        if p is None:
            d["new"].append(_ref(key, c, "new_key"))
        elif c["rev"] > p["rev"] and p["st"] == "withdrawn":
            d["reissued"].append(_ref(key, c, "reissued"))        # owner rule: the latest replaces the withdrawn
        elif c["rev"] > p["rev"]:
            d["new"].append(_ref(key, c, "new_rev"))
        elif c["rev"] == p["rev"]:
            if p["st"] == "withdrawn" and c["st"] in ("pending", "returned"):
                d["reissued"].append(_ref(key, c, "reissued"))
            elif p["st"] == "pending" and c["st"] == "returned":
                d["returned"].append(_ref(key, c, "returned", p))
            elif p["st"] != c["st"] or (c["st"] == "returned" and p["code"] != c["code"]):
                d["changed"].append(_ref(key, c, "changed", p))
    pold = set(prev.get("overdue") or [])
    for key in cur.get("overdue") or []:
        if key not in pold:
            d["overdue"].append(_ref(key, cur["items"][key], "overdue"))
    d["notes"] = [n for n in cur.get("notes") or [] if n not in set(prev.get("notes") or [])]
    d["quirks"] = [q for q in cur.get("quirks") or [] if q not in set(prev.get("quirks") or [])]
    for k in ("new", "returned", "changed", "reissued", "overdue"):
        d[k].sort(key=lambda r: r["key"])
    return d


def _ref(key: str, c: dict, why: str, p: dict | None = None) -> dict:
    return {"key": key, "rev": c["rev"], "title": c.get("title") or "", "st": c["st"], "code": c.get("code") or "",
            "days": c.get("days"), "was": (p or {}).get("st") or "", "was_code": (p or {}).get("code") or "",
            "ret": c.get("ret") or "", "why": why}


def changed_at_all(d: dict) -> bool:
    return any(d[k] for k in ("new", "returned", "changed", "reissued", "overdue", "notes", "quirks"))


# ---------------------------------------------------------------- the message
EN = {
    "title": "📋 *Submittals · {date}*",
    "returned": "*Back from {who} ({n}):* {items}",
    "new": "*New ({n}):* {items}",
    "reissued": "*Reissued after withdrawal ({n}):* {items}",
    "changed": "*Status changed ({n}):* {items}",
    "overdue": "*Newly over {d} days ({n}):* {items}",
    "notes": "*Email ahead of MASTER LOGS ({n}):* {items}",
    "quirks": "*Log quirks ({n}), not guessed:* {items}",
    "more": "+{n} more",
    "standing": "Still with {who}: {p}{over}",
    "over": " ({o} over {d} days)",
    "first": "First digest: from tomorrow it lists only what changed.",
    "list": "Send LIST for the full detail.",
    "q_two_items": "{key} holds two different items",
    "q_duplicate_rev": "{key} has Rev {revs} logged twice",
    "n_return_not_logged": "{key} Rev {rev}: returned, not logged",
    "n_status_mismatch": "{key} Rev {rev}: email and log disagree on the status",
    "n_withdrawal_not_logged": "{key} Rev {rev}: withdrawn by email, not logged",
    "n_rev_not_logged": "{key} Rev {rev}: not in the log",
    "new_key": "{key}", "new_rev": "{key} Rev {rev}",
    "unclear": "unclear status",
    "was_pending": "under review", "arrow": "{a} → {b}", "day": "{d} d",
    "mail": "Mail checked up to {t}",
}
AR = {
    "title": "📋 *المستندات · {date}*",
    "returned": "*رجعت من {who} ({n}):* {items}",
    "new": "*جديد ({n}):* {items}",
    "reissued": "*أُعيد تقديمها بعد السحب ({n}):* {items}",
    "changed": "*تغيّرت الحالة ({n}):* {items}",
    "overdue": "*تجاوزت {d} يوم ({n}):* {items}",
    "notes": "*البريد أسبق من MASTER LOGS ({n}):* {items}",
    "quirks": "*ملاحظات على السجل ({n})، بدون تخمين:* {items}",
    "more": "+{n} أخرى",
    "standing": "ما زال عند {who}: {p}{over}",
    "over": " ({o} أكثر من {d} يوم)",
    "first": "أول ملخص: من الغد سيعرض فقط ما تغيّر.",
    "list": "اكتب LIST للتفاصيل الكاملة.",
    "q_two_items": "{key} يحمل بندين مختلفين",
    "q_duplicate_rev": "{key} المراجعة {revs} مسجلة مرتين",
    "n_return_not_logged": "{key} Rev {rev}: رجعت ولم تُسجَّل",
    "n_status_mismatch": "{key} Rev {rev}: البريد والسجل مختلفان في الحالة",
    "n_withdrawal_not_logged": "{key} Rev {rev}: سُحبت بالبريد ولم تُسجَّل",
    "n_rev_not_logged": "{key} Rev {rev}: غير موجودة في السجل",
    "new_key": "{key}", "new_rev": "{key} Rev {rev}",
    "unclear": "حالة غير واضحة",
    "was_pending": "قيد المراجعة", "arrow": "{a} ← {b}", "day": "{d} يوم",
    "mail": "تم فحص البريد حتى {t}",
}


def _word(st: str, code: str, lang: str, ref_type: str = "") -> str:
    from zevbot.dc.codes import plain_status
    if st == "pending":
        return (AR if lang == "ar" else EN)["was_pending"]
    if st == "withdrawn":
        w = plain_status("W", ref_type)
    elif st == "returned":
        w = plain_status(code, ref_type) if code else "Returned, decision not recorded yet"
    elif st == "hold":
        w = plain_status("HOLD", ref_type)
    else:
        return (AR if lang == "ar" else EN)["unclear"]
    return SA.STATUS_AR.get(w, w) if lang == "ar" else w.lower()


def _rev(n) -> str:
    return f"Rev {int(n):02d}"


def _item(r: dict, lang: str) -> str:
    t = AR if lang == "ar" else EN
    ref_type = r["key"].split("-")[0]
    if r["why"] == "returned":
        return f"{r['key']} {_rev(r['rev'])} {_word('returned', r['code'], lang, ref_type)}"
    if r["why"] == "changed":
        return f"{r['key']} {_rev(r['rev'])} " + t["arrow"].format(a=_word(r["was"], r["was_code"], lang, ref_type),
                                                                    b=_word(r["st"], r["code"], lang, ref_type))
    if r["why"] == "overdue":
        return f"{r['key']} {_rev(r['rev'])} {t['day'].format(d=r['days'])}"
    if r["why"] == "reissued":
        return f"{r['key']} {_rev(r['rev'])}"
    return t["new_rev" if r["why"] == "new_rev" else "new_key"].format(key=r["key"], rev=f"{int(r['rev']):02d}")


def _note(n: str, lang: str) -> str:
    kind, key, rev, _mid = (n.split("|") + ["", "", "", ""])[:4]
    t = AR if lang == "ar" else EN
    return t.get("n_" + kind, "{key} Rev {rev}").format(key=key, rev=f"{int(rev):02d}" if rev.isdigit() else rev)


def _quirk(q: str, lang: str) -> str:
    kind, key, revs = (q.split("|") + ["", "", ""])[:3]
    t = AR if lang == "ar" else EN
    return t.get("q_" + kind, "{key}").format(key=key, revs=revs.replace(",", ", "))


def _line(tpl: str, n: int, items: list[str], per: int, lang: str, **kw) -> str:
    t = AR if lang == "ar" else EN
    shown = items[:per]
    rest = n - len(shown)
    text = "; ".join(shown) + (" " + t["more"].format(n=rest) if rest > 0 else "")
    return t[tpl].format(n=n, items=text, **kw)


def compose(d: dict, cur: dict, lang: str = "en", overdue_days: int = 14, who: str = D.DEFAULT_CONSULTANT,
            limit: int = D.MAX_CHARS, full: bool = False) -> str:
    """The digest text. A section only when it has something; at most MAX_REFS refs per section (fewer when the text
    would pass `limit`); `full` lists every ref (the answer to LIST) as far as `limit` allows."""
    t = AR if lang == "ar" else EN
    today = _dt.date.fromisoformat(cur["date"])
    pending = sum(1 for v in cur["items"].values() if v["st"] == "pending")
    over = t["over"].format(o=len(cur.get("overdue") or []), d=overdue_days) if cur.get("overdue") else ""
    standing = t["standing"].format(who=who, p=pending, over=over)
    tail = [standing]
    if d["first"]:
        tail.append(t["first"])
    elif not full:
        tail.append(t["list"])
    if cur.get("mail_fresh") and cur.get("mail_at"):
        tail.append(t["mail"].format(t=cur["mail_at"]))
    rows = [("returned", d["returned"], {"who": who}), ("new", d["new"], {}), ("reissued", d["reissued"], {}),
            ("changed", d["changed"], {}), ("overdue", d["overdue"], {"d": overdue_days}),
            ("notes", d["notes"], {}), ("quirks", d["quirks"], {})]
    for per in ([10 ** 6] if full else [MAX_REFS, 2, 1]):
        lines = [t["title"].format(date=f"{today.day} {today:%b}")]
        if not d["first"]:
            for name, items, kw in rows:
                if not items:
                    continue
                if name == "notes":
                    texts = [_note(x, lang) for x in items]
                elif name == "quirks":
                    texts = [_quirk(x, lang) for x in items]
                else:
                    texts = [_item(x, lang) for x in items]
                lines.append(_line(name, len(items), texts, per, lang, **kw))
        text = "\n".join(lines + tail)
        if len(text) <= limit:
            return text
    return D.cap(text, limit)


# ---------------------------------------------------------------- state file
class DigestStore:
    """The digest's state: the snapshot of the last digest, the day already handled, an unfinished send (the claim).
    One JSON file, written atomically; unreadable = empty (the next digest is then a first one)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> dict:
        with self._lock:
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                return d if isinstance(d, dict) and d.get("v") == STATE_VERSION else {"v": STATE_VERSION}
            except (OSError, ValueError):
                return {"v": STATE_VERSION}

    def save(self, d: dict) -> None:
        with self._lock:
            tmp = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".digest_", suffix=".tmp", dir=self.path.parent)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({**d, "v": STATE_VERSION}, f, ensure_ascii=False)
                os.replace(tmp, self.path)
                tmp = None
            finally:
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass


def state_path(cfg: dict, default_dir: Path | None = None) -> Path:
    p = (cfg.get("paths") or {}).get("dc_digest")
    return resolve_repo_path(str(p)) if p else (Path(default_dir) if default_dir else SESSIONS) / "dc_digest.json"


# ---------------------------------------------------------------- the job
class DigestJob:
    """tick(now) from the pilot's scheduler: sends the day's digest when it is due and nothing was sent for today."""

    def __init__(self, cfg: dict, outbox, tracker, state_dir: Path | None = None, clock=time.time, log=None,
                 memory: "SA.AskMemory | None" = None):
        self.cfg = cfg
        self.s = settings(cfg)
        self.outbox = outbox
        self.tracker = tracker
        self.clock = clock
        self.log = log or (lambda m: None)
        self.store = DigestStore(state_path(cfg, state_dir))
        self.memory = memory
        # the owner and nobody else (hard rule): there is no recipient setting
        rec = cfg.get("owner_jid")
        self.recipient = rec if is_dm_jid(rec) else None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.s["enabled"] and self.recipient is not None

    def tick(self, now: float | None = None) -> list[dict]:
        if not self.enabled:
            return []
        with self._lock:
            return self._tick(self.clock() if now is None else now)

    # ---- one scheduler step
    def _tick(self, now: float) -> list[dict]:
        local = _dt.datetime.fromtimestamp(now, DUBAI)
        today = local.date().isoformat()
        st = self.store.load()
        if st.get("done") == today:
            return []
        due_at = _dt.datetime.combine(local.date(), self.s["_at"], DUBAI)
        if local < due_at:
            return []
        if local - due_at > _dt.timedelta(hours=self.s["max_late_hours"]):
            self.store.save({**st, "done": today, "outcome": "missed", "claim": None})
            self.log(f"digest: {today} missed (PC was off); the next digest covers both days")
            return []
        claim = st.get("claim")
        if claim and claim.get("date") == today:
            return self._finish(st, claim, now, local)
        if self.outbox.kill():
            return []
        if now < float(st.get("next_try") or 0):
            return []
        from zevbot.dc.service import ADMIN
        cur = self.tracker.snapshot(ADMIN, self.s["overdue_days"])
        if not isinstance(cur, dict) or "items" not in cur:
            self.store.save({**st, "next_try": now + self.s["retry_s"]})
            self.log("digest: MASTER LOGS not readable, trying again later")
            return []
        cur["mail_at"] = _mail_at(self.tracker)
        prev = st.get("snapshot")
        if prev and not cur.get("mail_fresh"):
            cur["notes"] = list(prev.get("notes") or [])  # stale mail says nothing about notes: keep the known ones
        d = diff(prev, cur)
        if not d["first"] and not changed_at_all(d):
            self.store.save({**st, "snapshot": cur, "done": today, "outcome": "no_change", "claim": None})
            self.log(f"digest: {today} nothing changed, no message")
            return []
        lang, who = self.s["language"], self.tracker.svc.consultant
        text = compose(d, cur, lang, self.s["overdue_days"], who)
        full = compose(d, cur, lang, self.s["overdue_days"], who, limit=max(200, self.outbox.max_chars - 20), full=True)
        claim = {"date": today, "tries": 0, "snapshot": cur, "text": text, "full": full}
        self.store.save({**st, "claim": claim})
        return self._finish({**st, "claim": claim}, claim, now, local)

    def _finish(self, st: dict, claim: dict, now: float, local) -> list[dict]:
        """Queue (or re-check) the claimed digest. The outbox row is the truth about whether it went out."""
        key = self._key(claim)
        row, held = self.outbox.item_state(key)       # row + "still in this process", read under the outbox lock
        if row is None:
            headroom = self.s["min_cap_headroom"]
            if self.outbox.daily_cap - self.outbox.state.attempts_since(now - 24 * 3600) <= headroom:
                self.log("digest: waiting, the daily send cap has no room left for it")
                return []
            item = self.outbox.enqueue(self.recipient, claim["text"], key, now)
            if item["status"] != "queued":
                return self._enqueue_refused(st, claim, item, now)
            done = self.outbox.flush()
            row, held = self.outbox.item_state(key)
            out = [r for r in done if r.get("key") == key]
            if row is None:
                return out
        status, attempted = row["status"], row.get("attempted_at") is not None
        if status in FINAL:
            return self._commit(st, claim, status)
        if status == "failed" and attempted:
            self.store.save({**st, "done": claim["date"], "outcome": f"failed:{row.get('reason')}", "claim": None})
            self.log(f"digest: {claim['date']} failed after the send was tried ({row.get('reason')}); "
                     "the changes stay for the next digest")
            return []
        if status in WAITING and held:
            return []                                     # queued / held by the rate limit in this process: wait
        # WAITING with no item left in memory (the process restarted after queueing it): it never reached the
        # transport, so it is retried like a blocked send
        # blocked / expired / failed before it reached the transport: a new key, a few tries
        if claim["tries"] + 1 >= self.s["max_tries"]:
            self.store.save({**st, "done": claim["date"], "outcome": f"gave_up:{row.get('reason')}", "claim": None})
            self.log(f"digest: gave up after {claim['tries'] + 1} tries ({row.get('reason')})")
            return []
        claim = {**claim, "tries": claim["tries"] + 1}
        self.store.save({**st, "claim": claim, "next_try": now + self.s["retry_s"]})
        self.log(f"digest: not sent ({row.get('reason')}), will try again")
        return []

    def _enqueue_refused(self, st: dict, claim: dict, item: dict, now: float) -> list[dict]:
        reason = item.get("reason") or ""
        if reason == "duplicate_key":
            row = self.outbox.item_state(self._key(claim))[0] or {}
            return self._commit(st, claim, row.get("status") or "unknown")
        if reason in ("kill_switch", "expired"):
            return []                                     # try again at the next tick
        self.store.save({**st, "done": claim["date"], "outcome": f"refused:{reason}", "claim": None})
        self.log(f"digest: refused by the outbox ({reason}); check owner_jid is in allowed_recipients")
        return []

    def _commit(self, st: dict, claim: dict, status: str) -> list[dict]:
        """The digest reached the transport (or may have): advance the snapshot and close the day. Never resent."""
        self.store.save({**st, "snapshot": claim["snapshot"], "done": claim["date"], "outcome": status, "claim": None,
                         "last_full": claim.get("full", "")})
        if self.memory is not None and self.recipient:
            self.memory.put(_hid(self.outbox, self.recipient), {"kind": "digest", "ttl": 24 * 3600,
                                                               "text": claim.get("full", "")})
        self.log(f"digest: {claim['date']} sent to {mask_id(self.recipient)} ({status})")
        return [{"key": self._key(claim), "status": status}]

    @staticmethod
    def _key(claim: dict) -> str:
        return f"notice:digest:{claim['date']}" + (f":{claim['tries']}" if claim.get("tries") else "")


def _hid(outbox, jid: str) -> str:
    return outbox.state.hid(jid)


def _mail_at(tracker) -> str:
    """'13 Nov 06:00': when the mail index was last synced (Dubai), '' when unknown."""
    try:
        last = tracker.svc.gmail.info().get("last_sync")
    except Exception:
        return ""
    if last is None:
        return ""
    d = last.astimezone(DUBAI)
    return f"{d.day} {d:%b} {d:%H:%M}"
