"""Real-data bench for Phase 2 submittal tracking (zevbot/dc/submittals.py).

    python -m bench.submittals [--config config.local.json] [--no-report]

Cases (bench/cases/submittals/synthetic.jsonl) hold rules, never references. The truth is read here, independently
of the tracker: the parsed MASTER LOGS rows and the raw `gmail` table through its own SQL (no GmailIndex, no
DCService merge). Every item the tracker lists and every note it gives must be backed by that truth, or it
counts as a hallucination. Recall: pending items the truth expects must be listed (or set aside as "mail ahead").
The report (bench/reports/submittals-<date>.json) holds counts and case ids only.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

from zevbot import names
from zevbot.config import load_config
from zevbot.dc.codes import is_decided, status_code
from zevbot.dc.cutoff import candidates, effective_log_date
from zevbot.dc.refs import family
from zevbot.dc.service import ADMIN, DCService, _prefer_row
from zevbot.dc.submittals import HIGH, SubmittalTracker
from zevbot.dc import digest as DG
from zevbot.dc import submittal_ask as SA
from zevbot.dc.topic import TopicMemory

CASES = Path(__file__).resolve().parent / "cases" / "submittals" / "synthetic.jsonl"
REPORTS = names.private_path("bench", "reports")


def _d(v):
    try:
        return _dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _rn(v) -> int:
    s = str(v if v is not None else "").strip()
    digits = ""
    for ch in s:
        if not ch.isdigit():
            break
        digits += ch
    return int(digits) if digits else -1


class RawTruth:
    def __init__(self, rows: list[dict], gmail_path, types, today: _dt.date):
        self.today, self.types = today, set(types)
        self.by: dict[str, list[dict]] = {}
        for r in rows:
            if r.get("ref_type") in self.types:
                self.by.setdefault(r["ref_key"], []).append(r)
        logged = {r["ref_key"] for r in rows}
        fam: dict = {}
        for k in logged:
            f = family(k)
            if f:
                fam.setdefault(f, set()).add(k)
        self.fam, self.logged = fam, logged
        self.mails: dict[str, dict] = {}
        con = sqlite3.connect(f"file:{Path(gmail_path).as_posix()}?mode=ro", uri=True)
        try:
            for mid, date, refs, rev, st, direction in con.execute(
                    "select message_id, date, refs, rev, status, direction from gmail "
                    "where direction in ('submission', 'return', 'withdrawal')"):
                try:
                    keys = [str(x).upper() for x in json.loads(refs or "[]")]
                except ValueError:
                    continue
                try:
                    per = json.loads(st) if st and str(st).lstrip().startswith("{") else {}
                except ValueError:
                    per = {}
                self.mails[mid] = {"date": date, "keys": keys, "rev": rev, "per": per or {}, "direction": direction}
        finally:
            con.close()

    def owns(self, mail_key: str, key: str) -> bool:
        """The family rule, restated: exact key, or the mail's family holds exactly this one logged key."""
        if mail_key == key:
            return True
        f = family(mail_key)
        return bool(f) and f == family(key) and self.fam.get(f) == {key}

    def mail_rev(self, m: dict, key: str) -> tuple[int, str | None]:
        """(revision, source) of a mail for one reference: per reference, or the mail's own when it names one."""
        for k in m["keys"]:
            if self.owns(k, key) and isinstance(m["per"].get(k), dict) and _rn(m["per"][k].get("rev")) >= 0:
                return _rn(m["per"][k].get("rev")), "ref"
        if len(set(m["keys"])) == 1 and _rn(m["rev"]) >= 0:
            return _rn(m["rev"]), "mail"
        return -1, None

    def mail_code(self, m: dict, key: str) -> str | None:
        for k in m["keys"]:
            v = m["per"].get(k)
            if self.owns(k, key):
                return v.get("status") if isinstance(v, dict) else v if isinstance(v, str) else None
        return None

    def standing(self, key: str) -> dict:
        """The row that stands for the latest revision, by the owner's rule (service._prefer_row: between a withdrawn
        row and a reissue the row logged later wins, else a returned row beats an unreturned duplicate). The same rule
        as the tracker, so a disagreement is a real bug, not a rule difference."""
        cur = None
        for r in self.latest_rows(key)[1]:
            if _prefer_row(r, cur):
                cur = r
        return cur

    def reissued_after(self, key: str, n: int, withdrawn: _dt.date) -> bool:
        """Owner rule "if it is withdrawn, replace that with the latest", read from the raw rows and raw mails: any
        log row of revision >= n dated after the withdrawal (a newer revision: on or after it), or a submission
        mail with a revision for this reference doing the same."""
        for r in self.by.get(key, []):
            m, sent = max(r["rev_num"], 0), _d(r.get("sent"))
            if sent is not None and m >= n and (sent > withdrawn or (m > n and sent == withdrawn)):
                return True
        for mail in self.mails.values():
            if mail["direction"] != "submission" or not any(self.owns(k, key) for k in mail["keys"]):
                continue
            rev, _src = self.mail_rev(mail, key)
            if rev >= n:
                eff = effective_log_date(mail["date"], mail["direction"])
                if eff > withdrawn or (rev > n and eff == withdrawn):
                    return True
        return False

    def expected_returns(self, start: _dt.date, end: _dt.date) -> dict:
        """{(key, rev): code} of the consultant returns dated start..end, restated from the raw rows and raw mails
        (code '' = a return with no decision). A withdrawal is not a return; a mail return counts only when the log
        holds no return for that revision, its revision is known for the reference (a revision that is not logged: only
        from the consultant's table) and it is not dated before the submission."""
        by_rev: dict = {}
        for key, rs in self.by.items():
            for r in rs:
                by_rev.setdefault((key, max(r["rev_num"], 0)), []).append(r)
        stand = {}
        for k, g in by_rev.items():
            cur = None
            for r in g:
                if _prefer_row(r, cur):
                    cur = r
            stand[k] = cur
        out = {}
        for (key, n), row in stand.items():
            raw = str(row.get("status_raw") or "").strip()
            code = status_code(raw, row["ref_type"])
            rd = _d(row.get("returned"))
            if code != "W" and rd is not None and start <= rd <= end:
                out[(key, n)] = code if is_decided(raw, row["ref_type"]) else ""
        for m in sorted(self.mails.values(), key=lambda x: x["date"]):
            if m["direction"] != "return":
                continue
            eff = effective_log_date(m["date"], m["direction"])
            if not start <= eff <= end or eff > self.today:
                continue
            for mk in sorted(set(m["keys"])):
                key = mk if mk in self.by else None
                if key is None:
                    f = family(mk)
                    one = self.fam.get(f) if f else None
                    key = next(iter(one)) if one and len(one) == 1 and next(iter(one)) in self.by else None
                if key is None:
                    continue
                rev, src = self.mail_rev(m, key)
                if rev < 0 or (key, rev) in out:
                    continue
                row = stand.get((key, rev))
                if row is not None:
                    raw = str(row.get("status_raw") or "").strip()
                    sent = _d(row.get("sent"))
                    if (status_code(raw, row["ref_type"]) == "W" or _d(row.get("returned")) is not None
                            or str(row.get("returned_raw") or "").strip() or is_decided(raw, row["ref_type"])
                            or (sent is not None and eff < sent)):
                        continue
                elif src != "ref":
                    continue
                t = key.split("-")[0]
                out[(key, rev)] = status_code(self.mail_code(m, key), t) if self.mail_code(m, key) else ""
        return out

    def latest_rows(self, key: str) -> tuple[int, list[dict]]:
        rs = self.by.get(key, [])
        top = max(max(r["rev_num"], 0) for r in rs)
        return top, [r for r in rs if max(r["rev_num"], 0) == top]

    def expected_pending(self, min_days: int) -> set[str]:
        """Keys whose latest revision is open in the log (sent, not returned, status UR or empty) for over N days,
        judged on the standing row of that revision (owner's rule, see standing())."""
        out = set()
        for key in self.by:
            r = self.standing(key)
            raw = str(r.get("status_raw") or "").strip()
            sent = _d(r.get("sent"))
            if r.get("returned") or str(r.get("returned_raw") or "").strip() or sent is None:
                continue
            if raw and status_code(raw, r["ref_type"]) != "UR":
                continue
            age = (self.today - sent).days
            if age >= 0 and (min_days == 0 or age > min_days):
                out.add(key)
        return out


def check_ahead(mail: dict, key: str, top: int, row: dict, truth: RawTruth) -> str | None:
    """None when the mail that took a pending item off the list really shows what the tracker says: the right
    direction, a revision given for this reference (a newer revision only from the consultant's per-reference
    table), the same effective date, on or after the logged submission. Else the reason."""
    m = truth.mails.get(mail.get("message_id"))
    if not m or not any(truth.owns(k, key) for k in m["keys"]):
        return "ahead_without_mail"
    rev, src = truth.mail_rev(m, key)
    if rev < 0 or rev != mail.get("rev_num"):
        return "ahead_rev_not_from_mail"
    eff = effective_log_date(m["date"], m["direction"])
    if eff.isoformat() != mail.get("date") or (row.get("sent") and eff < _d(row["sent"])):
        return "ahead_date_wrong"
    kind, d = mail.get("kind"), m["direction"]
    if kind == "returned":
        return None if d == "return" and rev == top else "ahead_wrong_direction_or_rev"
    if kind == "withdrawn":
        if d != "withdrawal" or rev != top:
            return "ahead_wrong_direction_or_rev"
        return "ahead_reissued_after_withdrawal" if truth.reissued_after(key, rev, eff) else None
    if kind == "newer_rev":
        if d not in ("submission", "return") or rev <= top:
            return "ahead_wrong_direction_or_rev"
        return None if src == "ref" else "ahead_subject_rev"
    return "ahead_unknown_kind"


def check_pending(res: dict, truth: RawTruth, min_days: int) -> dict:
    halluc, reasons = 0, []
    for it in res["items"] + [{**m, "_ahead": True} for m in res.get("mail_ahead", [])]:
        key = it.get("key") or next((k for k in truth.by if any(r["ref"] == it["ref"] for r in truth.by[k])), None)
        if key not in truth.by:
            halluc += 1
            reasons.append("unknown_key")
            continue
        top, _rs = truth.latest_rows(key)
        r = truth.standing(key)
        if it.get("_ahead"):
            why = check_ahead(it["mail"], key, top, r, truth)
            if why:
                halluc += 1
                reasons.append(why)
            continue
        ok = it["rev_num"] == top and r.get("sent") == it["sent"] and not r.get("returned")             and (truth.today - _d(r["sent"])).days == it["days"]             and (not str(r.get("status_raw") or "").strip() or status_code(r["status_raw"], r["ref_type"]) == "UR")
        if not ok or (min_days and it["days"] <= min_days):
            halluc += 1
            reasons.append("item_not_open_in_log")
    listed = {i["key"] for i in res["items"]} | {k for m in res.get("mail_ahead", [])
                                                  for k in truth.by if any(r["ref"] == m["ref"] for r in truth.by[k])}
    exp = truth.expected_pending(min_days)
    missed = exp - listed
    return {"items": len(res["items"]), "ahead": len(res.get("mail_ahead", [])), "expected": len(exp),
            "missed": len(missed), "hallucinated": halluc, "reasons": sorted(set(reasons)),
            "pass": halluc == 0 and not missed}


def check_note(n: dict, truth: RawTruth) -> str | None:
    """None when the note is backed by the raw mail + log row; else the reason."""
    key, rn, kind = n["key"], n["rev_num"], n["kind"]
    if key not in truth.by:
        return "unknown_key"
    m = truth.mails.get(n.get("message_id"))
    if not m or not any(truth.owns(k, key) for k in m["keys"]):
        return "mail_not_for_key"
    mrev, src = truth.mail_rev(m, key)
    if mrev != rn:
        return "rev_not_from_mail"
    eff = effective_log_date(m["date"], m["direction"])
    rows = [r for r in truth.by[key] if max(r["rev_num"], 0) == rn]
    # unruled time: the moved day counts only when a row for this revision holds it; otherwise the rule's day
    logged = {r.get(f) for r in rows for f in ("returned", "sent")}
    cands = {eff.isoformat()} | {c.isoformat() for c in candidates(m["date"], m["direction"])
                                 if c.isoformat() in logged}
    if n["mail_date"] not in cands:
        return "mail_date_wrong"
    top =max(max(r["rev_num"], 0) for r in truth.by[key])
    d = m["direction"]
    if kind in ("rev_not_logged", "rev_named_in_mail"):
        if rows or rn <= top or d not in ("submission", "return"):
            return "rev_is_logged"
        if kind == "rev_not_logged" and not (d == "return" and src == "ref"):
            return "subject_rev_as_claim"
        return None
    if not rows:
        return "no_log_row"
    if kind == "return_not_logged":
        return None if d == "return" and any(not r.get("returned") for r in rows) else "log_has_return"
    if kind == "withdrawal_not_logged":
        if d != "withdrawal" or not any(status_code(r.get("status_raw"), r["ref_type"]) != "W" for r in rows):
            return "log_has_withdrawal"
        return "reissued_after_withdrawal" if truth.reissued_after(key, rn, eff) else None
    if kind == "status_mismatch":
        code = status_code(truth.mail_code(m, key), rows[0]["ref_type"])
        return None if code and any(status_code(r.get("status_raw"), r["ref_type"]) != code for r in rows) \
            else "codes_agree"
    if kind == "return_date_differs":
        return None if any(r.get("returned") and r["returned"] not in cands for r in rows) else "dates_agree"
    if kind == "sent_date_differs":
        return None if any(r.get("sent") and r["sent"] not in cands and r.get("sent_source") == "submitted"
                           for r in rows) else "dates_agree"
    return "unknown_kind"


def check_notes(res: dict, truth: RawTruth, severity: str) -> dict:
    reasons = [r for r in (check_note(n, truth) for n in res["notes"]) if r]
    wrong_sev = sum(1 for n in res["notes"] if severity == "high" and n["kind"] not in HIGH)
    return {"notes": len(res["notes"]), "hallucinated": len(reasons) + wrong_sev, "reasons": sorted(set(reasons)),
            "pass": not reasons and not wrong_sev and res["status"] in ("found", "none")}


_REF = re.compile(r"[A-Z]{2,4}-[A-Z]{2,4}-\d{1,5}")


def _refs_in(text: str) -> set:
    return set(_REF.findall(text or ""))


def check_returns(res: dict, truth: RawTruth, ask: SA.Ask) -> dict:
    """Items of SubmittalTracker.returns() against the independent truth: same (key, rev) set, same code, and the
    kind filter (rejected = D, approved = A or B) applied to the truth's own codes."""
    start, end = _dt.date.fromisoformat(ask.start), _dt.date.fromisoformat(ask.end)
    exp = truth.expected_returns(start, end)
    if ask.kind == "rejected":
        exp = {k: c for k, c in exp.items() if c == "D"}
    elif ask.kind == "approved":
        exp = {k: c for k, c in exp.items() if c in ("A", "B")}
    got = {(i["key"], i["rev_num"]): i["code"] for i in res["items"]}
    halluc = [k for k in got if k not in exp]
    wrong = [k for k in got if k in exp and exp[k] != got[k]]
    missed = [k for k in exp if k not in got]
    return {"items": len(got), "expected": len(exp), "hallucinated": len(halluc) + len(wrong), "missed": len(missed),
            "pass": not halluc and not wrong and not missed}


def check_text(text: str, truth: RawTruth, lang: str, limit: int = 900) -> list[str]:
    """What any WhatsApp reply must satisfy: it fits, every reference in it is a logged one, no long digit runs (a
    phone number would look like one), Arabic replies carry Arabic and English replies none."""
    why = []
    if len(text) > limit:
        why.append("too_long")
    if any(k not in truth.logged for k in _refs_in(text)):
        why.append("unlogged_ref")
    if re.search(r"\d{8,}", text):
        why.append("long_digits")
    if (lang == "ar") != bool(re.search("[؀-ۿ]", text)):
        why.append("language")
    return why


def check_ask(tr: SubmittalTracker, truth: RawTruth, text: str, lang_expected: str, today: _dt.date,
              kind_expected: str) -> dict:
    """Parse -> answer -> verify one question through the same code path the pilot uses."""
    ask = SA.parse(text, today)
    if ask is None or ask.kind != kind_expected or ask.lang != lang_expected:
        return {"pass": False, "reasons": ["not_parsed"], "hallucinated": 0}
    ans = SA.answer(tr, ask)
    if ans is None:
        return {"pass": False, "reasons": ["no_answer"], "hallucinated": 0}
    reasons = check_text(ans["text"], truth, ask.lang)
    if ask.kind == "pending":
        r = check_pending(tr.pending(ADMIN, ask.min_days, limit=None), truth, ask.min_days)
        first = (re.findall(r"\d+", ans["text"].splitlines()[0]) or ["0"])[0]
        shown = int(first) if ans["status"] == "found" else 0
        if shown != r["items"]:
            reasons.append("count_in_text")
    else:
        r = check_returns(tr.returns(ADMIN, _dt.date.fromisoformat(ask.start), _dt.date.fromisoformat(ask.end),
                                     ask.kind), truth, ask)
        first = (re.findall(r"\d+", ans["text"].splitlines()[0]) or ["0"])[0]
        if ans["status"] == "found" and int(first) != r["items"]:
            reasons.append("count_in_text")
        if ask.kind == "rejected" and ans["status"] == "none" and "No rejected" not in ans["text"] \
                and "لا يوجد مرفوض" not in ans["text"]:
            reasons.append("rejected_verdict")
    full = SA.answer(tr, ask, full=True, limit=980)
    if full is None or check_text(full["text"], truth, ask.lang, 980):
        reasons.append("full_list")
    return {"items": r.get("items"), "hallucinated": r.get("hallucinated", 0) + len(reasons), "reasons": sorted(set(
        reasons + r.get("reasons", []))), "missed": r.get("missed", 0), "pass": r["pass"] and not reasons}


class _BenchOutbox:
    """Counts what the digest would send; nothing leaves this process."""

    def __init__(self, clock):
        self.clock, self.sent = clock, []
        self.daily_cap, self.max_chars, self.rows = 100, 1000, {}
        self.state = self

    def kill(self): return False
    def item_state(self, key): return self.rows.get(key), False
    def outbox_get(self, key): return self.rows.get(key)
    def attempts_since(self, since): return len(self.sent)
    def hid(self, v): return "h"

    def enqueue(self, recipient, text, key, origin_ts, klass=None, origin=None):
        if key in self.rows:
            return {"status": "refused", "reason": "duplicate_key", "key": key}
        self.rows[key] = {"status": "dry_run", "attempted_at": self.clock(), "reason": ""}
        self.sent.append((key, text))
        return {"status": "queued", "reason": "", "key": key}

    def flush(self): return []


def check_digest(cfg: dict, tmp: str, truth: RawTruth, today: _dt.date) -> dict:
    """The digest on the real data: the first one is the standing line (numbers from the independent truth), a
    second tick the same day sends nothing, the text only names logged references, and snapshot == truth."""
    clock_t = [_dt.datetime.combine(today, _dt.time(9, 0), DG.DUBAI).timestamp()]
    svc = DCService({**cfg, "digest": {"enabled": True}, "owner_jid": "000000000001@s.whatsapp.net"},
                    clock=lambda: clock_t[0], memory=TopicMemory(), tmp_dir=tmp, state_dir=Path(tmp) / "dstate")
    tr = SubmittalTracker(svc)
    ob = _BenchOutbox(lambda: clock_t[0])
    job = DG.DigestJob({"owner_jid": "000000000001@s.whatsapp.net", "digest": {"enabled": True, "time": "07:30"}},
                       ob, tr, Path(tmp) / "dstate", lambda: clock_t[0])
    reasons = []
    job.tick()
    if len(ob.sent) != 1:
        return {"pass": False, "hallucinated": 0, "reasons": [f"first_digest_sent_{len(ob.sent)}"]}
    text = ob.sent[0][1]
    reasons += check_text(text, truth, "en")
    snap = tr.snapshot(ADMIN, 14)
    pending = {k for k, v in snap["items"].items() if v["st"] == "pending"}
    exp = truth.expected_pending(0)
    if pending != exp:
        reasons.append("pending_set")
    m = re.search(r"Still with \S+: (\d+)", text)
    if not m or int(m.group(1)) != len(exp):
        reasons.append("standing_count")
    for q in snap["quirks"]:                    # a quirk is a fact about raw rows, never a guess
        kind, key, revs = (q.split("|") + ["", ""])[:3]
        rs = truth.by.get(key, [])
        if kind == "two_items" and len({(r.get("title") or "").strip().lower() for r in rs} - {""}) < 2:
            reasons.append("quirk_two_items")
        elif kind == "duplicate_rev" and not any(
                sum(1 for r in rs if r.get("sheet") == sh and max(r["rev_num"], 0) == n) > 1
                for sh, n in {(r.get("sheet"), max(r["rev_num"], 0)) for r in rs}):
            reasons.append("quirk_duplicate_rev")
        elif kind not in ("two_items", "duplicate_rev"):
            reasons.append("quirk_kind")
    job.tick()
    clock_t[0] += 3600
    job.tick()
    if len(ob.sent) != 1:
        reasons.append("second_send_same_day")
    again = DG.DigestJob({"owner_jid": "000000000001@s.whatsapp.net", "digest": {"enabled": True}}, ob, tr,
                         Path(tmp) / "dstate", lambda: clock_t[0])      # a restart
    again.tick()
    if len(ob.sent) != 1:
        reasons.append("send_after_restart")
    if DG.changed_at_all(DG.diff(snap, snap)):
        reasons.append("diff_not_empty")
    return {"sent": len(ob.sent), "chars": len(text), "hallucinated": len(reasons), "reasons": sorted(set(reasons)),
            "pass": not reasons}


def check_mailcodes(gmail_path, truth: RawTruth) -> dict:
    """zevbot.dc.mailcode on every real return mail: a code is only ever taken from an explicit label, and where
    MASTER LOGS already holds that revision's decision the two must agree (a disagreement = a guess = hallucinated)."""
    from zevbot.dc.mailcode import extract
    con = sqlite3.connect(f"file:{Path(gmail_path).as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute("select subject, snippet, refs, rev from gmail where direction='return'").fetchall()
    finally:
        con.close()
    n = agree = disagree = 0
    for subj, snip, refs, rev in rows:
        try:
            keys = [str(k).upper() for k in json.loads(refs or "[]")]
        except ValueError:
            continue
        got = extract(subj or "", snip or "", keys)
        if not got:
            continue
        n += 1
        key, v = next(iter(got.items()))
        rn = _rn(rev)
        codes = {status_code(r.get("status_raw"), r["ref_type"]) for r in truth.by.get(key, [])
                 if rn >= 0 and max(r["rev_num"], 0) == rn and is_decided(r.get("status_raw"), r["ref_type"])}
        if codes:
            agree += v["status"] in codes
            disagree += v["status"] not in codes
    return {"return_mails": len(rows), "extracted": n, "agree_with_log": agree, "hallucinated": disagree,
            "pass": disagree == 0}


def run(cfg: dict, write_report: bool = True) -> dict:
    tmp = tempfile.mkdtemp(prefix="bench_sub_")
    paths = dict(cfg.get("paths") or {})
    svc = DCService({**cfg, "paths": paths}, memory=TopicMemory(), tmp_dir=tmp, state_dir=Path(tmp) / "state")
    tr = SubmittalTracker(svc)
    rows = svc.master.rows()
    _q, ctx = svc._start("", ADMIN, "bench")
    truth = RawTruth(rows, paths["gmail_index"], tr.types, ctx["today"])
    cases = [json.loads(x) for x in CASES.read_text(encoding="utf-8").splitlines() if x.strip()]
    out, cache = [], {}
    for c in cases:
        if c["check"] == "pending":
            r = check_pending(tr.pending(ADMIN, c["min_days"], limit=None), truth, c["min_days"])
        elif c["check"] == "discrepancies":
            res = cache.setdefault(c["severity"], tr.discrepancies(ADMIN, c["severity"], limit=None))
            r = check_notes(res, truth, c["severity"])
        elif c["check"] == "no_subject_rev_claims":
            res = cache.setdefault("all", tr.discrepancies(ADMIN, "all", limit=None))
            empty = {"keys": [], "per": {}, "rev": None}
            bad = [n for n in res["notes"] if n["kind"] == "rev_not_logged"
                   and truth.mail_rev(truth.mails.get(n["message_id"], empty), n["key"])[1] != "ref"]
            r = {"notes": len(res["notes"]), "hallucinated": len(bad), "pass": not bad}
        elif c["check"] == "ask":
            r = check_ask(tr, truth, c["text"], c["lang"], ctx["today"], c["kind"])
        elif c["check"] == "mailcodes":
            r = check_mailcodes(paths["gmail_index"], truth)
        elif c["check"] == "digest":
            r = check_digest(cfg, tempfile.mkdtemp(prefix="bench_dg_"), truth, ctx["today"])
        else:
            r = {"pass": False, "reasons": ["unknown_check"]}
        out.append({"id": c["id"], **r})
    summary = {"date": ctx["today"].isoformat(), "email_fresh": bool(ctx["gmail"].get("fresh")),
               "cases": len(out), "passed": sum(1 for r in out if r["pass"]),
               "hallucinated": sum(r.get("hallucinated", 0) for r in out),
               "missed": sum(r.get("missed", 0) for r in out), "results": out}
    if write_report:
        REPORTS.mkdir(parents=True, exist_ok=True)
        (REPORTS / f"submittals-{summary['date']}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=None)
    ap.add_argument("--no-report", action="store_true")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    m = (cfg.get("paths") or {}).get("master_logs")
    if not m or not Path(m).exists() or not Path((cfg.get("paths") or {}).get("gmail_index") or "").exists():
        print("real data not on this machine: skipped")
        return 0
    s = run(cfg, not a.no_report)
    for r in s["results"]:
        print(r["id"], "PASS" if r["pass"] else "FAIL", {k: v for k, v in r.items() if k not in ("id", "pass")})
    print(f"{s['passed']}/{s['cases']} passed; hallucinated {s['hallucinated']}; missed {s['missed']}; "
          f"email {'fresh' if s['email_fresh'] else 'STALE'}")
    return 0 if s["passed"] == s["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
