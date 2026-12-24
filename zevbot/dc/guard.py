"""Answer self-check: before a DC answer leaves, its claims are checked against the one resolver (timeline.py).

Rules (a violation names the rule, the key and what was claimed):
  not_returned_after_return  "not returned yet" for a revision the resolver has returned or withdrawn
  rev_not_in_source          a revision no source has (MASTER LOGS, or a mail after the rev-label rule)
  missing_but_logged         "MASTER LOGS missing / not updated" when the resolver's record of that revision has it
  code_mismatch              a status other than the resolved record's for that revision
  not_latest                 a list line showing another revision than the resolved latest (a one-item answer shows
                             the resolved latest too unless the question or a follow-up named a revision; list and
                             single answers read the same resolver, so they agree)
  from_email_unbacked        a "(from email)" / "(from email, 4 Jul, 3:07 PM)" date note the resolver does not back: the
                             field named must really differ from MASTER LOGS after the owner's cutoff rule (or have no
                             logged date), and a raw time in the note must be the resolver's own email time

DCService runs check() on every found / multiple answer. A failing answer is rebuilt from the resolver; if it still
fails, the safe minimum (the latest MASTER LOGS row as it is) is sent and the case is logged. A contradiction is never
sent. Pure apart from the inputs; never raises (a guard error passes the answer through and is logged by the caller).
"""
from __future__ import annotations

import re

from zevbot.dc import display as D
from zevbot.dc.timeline import Resolved

NOT_RETURNED = re.compile(r"not returned yet|\*Returned:\* Not yet", re.I)
MISSING = re.compile(r"MASTER LOGS:\*? missing|does not have this revision")
FROM_EMAIL = "(from email)"
_NOTE = re.compile(r"\(from email(?:, ([^)]*))?\)")
_LABEL_FIELD = {"submitted": "sent", "received by consultant": "", "returned": "returned", "withdrawn": "withdrawn"}
_VERB_FIELD = (("resubmitted", "sent"), ("submitted", "sent"), ("returned", "returned"), ("responded", "returned"),
               ("withdrawn", "withdrawn"))


def _note_fields(line: str):
    """[(field or None, raw time text or None)] for every '(from email...)' note on a line. The field is the card row's
    label ('*Returned:*') or, on a list line, the verb just before the note ('returned 12 Nov (from email)')."""
    out = []
    lab = re.search(r"\*([A-Za-z ]+):\*", line)
    label_field = _LABEL_FIELD.get(lab.group(1).strip().lower()) if lab else None
    for m in _NOTE.finditer(line):
        field = label_field
        if field is None:
            before = line[:m.start()].lower()
            pos = {w: before.rfind(w) for w, _ in _VERB_FIELD}
            best = max(_VERB_FIELD, key=lambda wf: pos[wf[0]])
            field = best[1] if pos[best[0]] >= 0 else None
        out.append((field, m.group(1)))
    return out


def _note_backed(rec: dict, field, raw) -> bool:
    fields = (field,) if field else ("sent", "returned", "withdrawn")
    for f in fields:
        if f and D.from_email(rec, f):
            ev = rec.get(f + "_email")
            if raw is None or (ev is not None and raw == D.fmt_time(ev)):
                return True
    return False


def _rec_for(res: Resolved, rev: str):
    rev = str(rev if rev is not None else "").strip()
    for r in res.revs:
        if (r.get("rev") or "") == rev or str(r["rev_num"]) == rev or (rev.isdigit() and int(rev) == r["rev_num"]):
            return r
    return None


def _item_block(text: str, key: str) -> list[str]:
    """The lines of one list item: its '• *KEY:* title' bullet and the rows up to the next blank line."""
    lines = (text or "").splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith(f"• *{key}:*"):
            j = i + 1
            while j < len(lines) and lines[j].strip():
                j += 1
            return lines[i:j]
    return []


def _line_for(text: str, key: str) -> list[str]:
    return [ln for ln in (text or "").splitlines() if key in ln]


def check(res: dict, resolved: dict[str, Resolved], ref_keys: dict[str, str], want_rev: int | None = None) -> list[dict]:
    """res: the service result (English display); resolved: key -> Resolved; ref_keys: shown ref -> key.
    Every rule reads the resolver's own record of the revision shown: the guard has no rule of its own about what
    MASTER LOGS covers or which return answers what."""
    out: list[dict] = []
    matches = res.get("matches") or []
    text = res.get("display") or ""
    single = res.get("status") == "found" and len(matches) == 1
    for m in matches:
        key = ref_keys.get(m.get("ref")) or ref_keys.get(str(m.get("ref") or "").upper())
        r = resolved.get(key) if key else None
        if r is None or not r.revs:
            continue
        rec = _rec_for(r, m.get("rev"))
        if rec is None:
            out.append({"rule": "rev_not_in_source", "key": key, "claim": m.get("rev")})
            continue
        latest = r.revs[-1]
        # a one-item answer may show the revision the question (or a pronoun follow-up) named; a list shows latest
        if rec["rev_num"] != latest["rev_num"] and not single:
            out.append({"rule": "not_latest", "key": key, "claim": m.get("rev"), "latest": latest["rev_num"]})
        if m.get("status") and m["status"] != D.status_words(rec):
            out.append({"rule": "code_mismatch", "key": key, "claim": m["status"], "resolved": D.status_words(rec)})
        lines = text.splitlines() if single else _line_for(text, key)
        about_item = [ln for ln in lines if not ln.startswith("• *MASTER LOGS:*") and "MASTER LOGS has" not in ln]
        if any(NOT_RETURNED.search(ln) for ln in about_item) and (rec.get("returned") or rec.get("withdrawn")):
            out.append({"rule": "not_returned_after_return", "key": key, "rev": rec["rev_num"]})
        rs, rr = str(rec.get("sent") or ""), str(rec.get("returned") or "")
        if rs and rr and rr < rs and not any(c["kind"] == "return_before_submission" and c.get("rev") == rec["rev_num"]
                                             for c in r.conflicts):
            out.append({"rule": "returned_before_submitted", "key": key, "rev": rec["rev_num"]})   # unless the log's own typo
        if single and any(MISSING.search(ln) for ln in lines) and rec["has_log"]:
            out.append({"rule": "missing_but_logged", "key": key, "rev": rec["rev_num"]})
        # "(from email)" on an item says the mail, not MASTER LOGS, gave a date (its effective date, the cutoff rule
        # applied, still differs from the log): the resolver must agree, field by field, and the raw time it quotes
        shown = text.splitlines() if single else _item_block(text, key)
        for ln in shown:
            if "(from email" in ln and not ln.startswith(("• *" + key, "📝")):
                if any(not _note_backed(rec, f, raw) for f, raw in _note_fields(ln)):
                    out.append({"rule": "from_email_unbacked", "key": key, "rev": rec["rev_num"]})
                    break
    return out


def safe_minimum(key: str, rows: list[dict], label: str, today, consultant: str) -> str:
    """The latest MASTER LOGS row as it is, no email: the answer of last resort."""
    from zevbot.dc.timeline import resolve
    r = resolve(key, rows, [])
    if not r.revs:
        return D.not_found(label, [], {"available": False, "fresh": False, "reason": "guard"})
    rec = r.latest
    earlier = [x for x in r.revs if x["rev_num"] < rec["rev_num"]]
    return D.single(rec, label, earlier, today, {"available": False, "fresh": False, "reason": "guard"})
