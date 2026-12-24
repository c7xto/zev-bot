"""One resolver per reference: MASTER LOGS rows + email events -> per-revision records, a dated event list, the
conflicts between the sources, and the latest revision. Every DC answer path (single item, list, update, timeline,
Arabic, the submittal tracker / digest) reads its revisions through resolve(); no path picks "latest" on its own.

Rules (docs/DC.md):
  * MASTER LOGS is the primary record. Source priority when the sources disagree on the same fact:
    MASTER LOGS > the consultant's return mail > our own submission mail. A return mail's code fills a revision
    MASTER LOGS has not decided; when both carry a decided code and they differ, MASTER LOGS stands and the mail's
    code becomes a conflict (one note line in the answer, a silent discrepancy row).
  * Dates decide the order, rev labels are evidence: a submission mailed under a rev MASTER LOGS does not have
    (above its latest), with no return of its own, that a return dated AFTER it answers, belongs to the revision
    of that return (a numbering slip in the subject: the owner-reported rev-slip case).
  * The same event in both sources (same kind, effective dates within 7 days, or the log field empty) is one event;
    the email gives its time (the cutoff rule turns a mail time into the date the log should show). A bigger gap is
    another event and is never merged. Repeats of one mail (resends, the same message indexed twice) keep the
    earliest; a later submission after a withdrawal of the same revision is the reissue that stands.
  * MASTER LOGS quirks are conflicts, never crashes: a return date before the submission (a typo), a status with no
    return date, a return date with no status, a withdrawn row kept beside the real one, a skipped revision,
    revision cells written 'R1' / 'Rev.01' / 'A'.
Pure: no I/O. Discrepancies go to the optional `disc` callback.
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

from zevbot.dc.codes import is_decided, status_code
from zevbot.dc.cutoff import candidates, effective_log_date, to_dubai

SAME_EVENT_DAYS = 7
KIND_ORDER = ("submitted", "resubmitted", "received_by_consultant", "returned", "withdrawn")
DISC_FIELD = {"submitted": "sent_date", "resubmitted": "sent_date", "returned": "return_date",
              "withdrawn": "withdrawn_date"}
# the order in which disagreements earn the answer's single note line
NOTE_ORDER = ("rev_label_slip", "code_disagree", "rev_jump", "return_before_submission", "withdrawn_then_reissued",
              "log_duplicate_row")        # only when the rows' statuses differ (note())


# ---------------- small helpers (shared by service.py and submittals.py) ----------------
def _date(v):
    try:
        return _dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _email_date(e: dict, log=None):
    """(email datetime in Dubai or None, the effective date: the date the log should show by the owner's cutoff rule,
    which depends on the mail's direction on a Sunday) or None. `log` is MASTER LOGS' own date for the same event: at
    a time the owner has not ruled on (exact 16:00 / 10:00, Sunday outgoing or withdrawal) the raw day and the moved
    day are both acceptable, and a log date equal to either one stands as the effective date (no difference)."""
    try:
        if "T" in str(e["date"]) or " " in str(e["date"]).strip():
            email_dt = to_dubai(str(e["date"]).strip().replace(" ", "T", 1))
            if log is not None and log in candidates(email_dt, e.get("direction")):
                return email_dt, log
            return email_dt, effective_log_date(email_dt, e.get("direction"))
        return None, _dt.date.fromisoformat(str(e["date"])[:10])
    except (TypeError, ValueError, KeyError):
        return None


def _prefer_row(row: dict, current: dict | None) -> bool:
    """Which MASTER LOGS row stands for a revision logged twice. A later reissue replaces a withdrawn row
    (owner rule: 'if it is withdrawn, replace that with the latest') and a later withdrawal replaces the
    earlier issue: between a W row and another, the row logged later wins. Otherwise a returned row beats an
    unreturned duplicate."""
    if current is None:
        return True
    row_w = status_code(row.get("status_raw"), row.get("ref_type")) == "W"
    cur_w = status_code(current.get("status_raw"), current.get("ref_type")) == "W"
    if row_w != cur_w:
        return _is_later(row, current)  # a reissue after a withdrawal, or a withdrawal after the issue
    return bool(row.get("returned")) and not current.get("returned")


def _is_later(row: dict, current: dict) -> bool:
    """Was `row` logged after `current`? Same sheet: the row number. Otherwise the latest date on each row
    (withdrawn / returned / sent); with no dates to compare, the later row read wins."""
    if row.get("sheet") and row.get("sheet") == current.get("sheet") and row.get("row") and current.get("row"):
        return row["row"] > current["row"]

    def last(r):
        return max((r.get(f) or "" for f in ("withdrawn", "returned", "sent")), default="")
    a, b = last(row), last(current)
    return a > b if a and b and a != b else True


def _text_code_ok(mail_event: dict, log_return, log_status, ref_type: str) -> bool:
    """(claude/dc-autosync) A code read from a return mail's own subject (zevbot.dc.mailcode: event `text_status`, off by
    default: gmail.text_codes) is used only when MASTER LOGS already holds that revision's return (log_return: its date,
    already matched to this mail within the same-event window) and has no decision for it. Otherwise it is ignored:
    the mail's subject revision is not evidence (a "_03" subject about Rev 02), and the log always wins."""
    return bool((mail_event or {}).get("text_status")) and log_return is not None and not is_decided(log_status,
                                                                                                      ref_type)


def rev_of(row: dict) -> int:
    """A row's revision number; a blank or unreadable cell is the first issue (0)."""
    try:
        return max(int(row.get("rev_num") if row.get("rev_num") is not None else 0), 0)
    except (TypeError, ValueError):
        return 0


# ---------------- the rev-label rule ----------------
def relabel_map(rows: list[dict], events: list[dict]) -> tuple[dict[int, int], dict[int, dict]]:
    """Kept for callers that want the rev-level view: {email rev: logged rev} for revs whose EVERY submission mail
    folds into one revision, and the note per target revision. The per-mail rule is relabel_events()."""
    out, notes = _fold(rows, events)
    moved: dict[int, int] = {}
    by_rev: dict[int, set] = {}
    for e, tgt in out:
        if e["direction"] == "submission" and e["rev_num"] > _top(rows):
            by_rev.setdefault(e["rev_num"], set()).add(tgt)
    for n, tg in by_rev.items():
        if len(tg) == 1 and next(iter(tg)) != n:
            moved[n] = next(iter(tg))
    return moved, notes


def _top(rows: list[dict]) -> int:
    return max((rev_of(r) for r in rows), default=-1)


def _when(e: dict):
    """(effective date, Dubai datetime or None) of a mail."""
    p = _email_date(e)
    return (p[1], p[0]) if p else None


def _after(ret, sub) -> bool:
    """Is a return (date, datetime or None) after a submission (date, datetime or None)? Times decide when both
    mails carry one; otherwise the dates (a same-day log return is not "after")."""
    if ret[1] is not None and sub[1] is not None:
        return ret[1] > sub[1]
    return ret[0] > sub[0]


def _fold(rows: list[dict], events: list[dict]) -> tuple[list[tuple[dict, int]], dict[int, dict]]:
    """Per mail, by date (rev labels are evidence): a submission mailed under a rev above MASTER LOGS' latest, whose
    rev has no return or withdrawal of its own, belongs to
      1. the revision of the first return dated AFTER it, when that revision was the one open at its date (no newer
         revision submitted before it) - the return answered it (a numbering slip);
      2. else MASTER LOGS' latest revision when that revision was still open at its date (not returned or withdrawn
         on or before it): no new revision can start while one is under review;
      3. else its own rev: a real new submission after the last answer, open.
    Returns count from MASTER LOGS (not withdrawals) and from return mails whose revision is known for this
    reference (any rev below the mail's). -> ([(event, rev it belongs to)], {target rev: note})."""
    top = _top(rows)
    notes: dict[int, dict] = {}
    if top < 0:
        return [(e, e["rev_num"]) for e in events], notes
    known = [e for e in events if e.get("rev_known", True) and not e.get("rev_placed")]
    own_answer = {e["rev_num"] for e in known if e["direction"] != "submission"}
    returns = []                                      # (date, datetime or None, rev)
    closed = []                                       # (date, datetime or None, rev): returned or withdrawn
    for r in rows:
        d = _date(r.get("returned") or "")
        if d is None:
            continue
        closed.append((d, None, rev_of(r)))
        if status_code(r.get("status_raw", r.get("status")), r.get("ref_type")) != "W":
            returns.append((d, None, rev_of(r)))
    for e in known:
        w = _when(e)
        if w and e["direction"] in ("return", "withdrawal"):
            closed.append((w[0], w[1], e["rev_num"]))
            if e["direction"] == "return":
                returns.append((w[0], w[1], e["rev_num"]))
    subs = []                                         # (date, datetime or None, rev) of every known submission
    for r in rows:
        for f in ("sent", "consultant_received"):
            d = _date(r.get(f) or "")
            if d:
                subs.append((d, None, rev_of(r)))
    # a submission sets the "open revision" only when its rev is real: logged, or answered / withdrawn on its own
    # (another unanswered label above MASTER LOGS may itself be a slip)
    subs += [(w[0], w[1], e["rev_num"]) for e in known if e["direction"] == "submission" and (w := _when(e))
             and (e["rev_num"] <= top or e["rev_num"] in own_answer)]
    out = []
    for e in events:
        n = e["rev_num"]
        w = _when(e)
        if e["direction"] != "submission" or n <= top or n in own_answer or w is None or not e.get("rev_known", True):
            out.append((e, n))
            continue
        floor = max((rv for d, dt, rv in subs if rv < n and (d, dt) != w and not _after((d, dt), w)), default=-1)
        ans = sorted(((d, dt.timestamp() if dt is not None else float("inf"), rv)
                      for d, dt, rv in returns if rv < n and rv >= floor and _after((d, dt), w)))
        tgt, how = None, None
        if ans:
            tgt, how = ans[0][2], "returned"
        elif not any(rv == top and not _after((d, dt), w) for d, dt, rv in closed) and floor <= top:
            tgt, how = top, "logged"
        if tgt is None:
            out.append((e, n))
            continue
        out.append((e, tgt))
        notes.setdefault(tgt, {"date": w[0].isoformat(), "label": n, "rev": tgt, "how": how,
                               "day": (w[1].date() if w[1] is not None else w[0]).isoformat()})
    return out, notes


def _mail_day(p) -> str:
    """The day a mail was sent (Dubai), for a note line; the cutoff-moved log date only when there is no time."""
    return (p[0].date() if p[0] is not None else p[1]).isoformat()


def _standing(rows: list[dict], n: int) -> dict | None:
    cur = None
    for r in rows:
        if rev_of(r) == n and _prefer_row(r, cur):
            cur = r
    return cur


def place_unknown(rows: list[dict], events: list[dict]) -> list[dict]:
    """A mail whose revision is not known for this reference (no rev in the subject, or a mail-level rev on a
    several-reference mail) is placed by date, never by a default: one revision only -> that one; a return or
    withdrawal -> the revision returned within a week of it, else the one open at its date (submitted before it,
    not returned before it); a submission -> the revision submitted within a week of it. Anything else stays out
    of the records (it is still counted by the audit)."""
    revs = {rev_of(r) for r in rows} | {e["rev_num"] for e in events if e.get("rev_known", True)}
    out = []
    for e in events:
        if e.get("rev_known", True):
            out.append(e)
            continue
        p = _email_date(e)
        if p is None:
            continue
        if (e.get("n_refs") or 1) > 1 and e["direction"] in ("return", "withdrawal"):
            continue                                  # a several-reference mail that does not name this ref's rev
        if len(revs) <= 1:
            out.append({**e, "rev_num": next(iter(revs)) if revs else 0, "rev_placed": True})
            continue
        n = _place(rows, [x for x in events if x.get("rev_known", True)], e["direction"], p[1])
        if n is not None:
            out.append({**e, "rev_num": n, "rev_placed": True})
    return out


def _place(rows, known, direction, d):
    subs: dict[int, list] = {}
    rets: dict[int, list] = {}
    for r in rows:
        n = rev_of(r)
        for f in ("sent", "consultant_received"):
            if _date(r.get(f)):
                subs.setdefault(n, []).append(_date(r.get(f)))
        if _date(r.get("returned")):
            rets.setdefault(n, []).append(_date(r.get("returned")))
    for e in known:
        p = _email_date(e)
        if p:
            (subs if e["direction"] == "submission" else rets).setdefault(e["rev_num"], []).append(p[1])
    near = lambda table: sorted({n for n, ds in table.items() if any(abs((x - d).days) <= SAME_EVENT_DAYS  # noqa: E731
                                                                  for x in ds)})
    if direction == "submission":
        hit = near(subs)
        return hit[-1] if len(hit) == 1 else None
    hit = near(rets)
    if len(hit) == 1:
        return hit[0]
    open_ = [n for n, ds in subs.items() if min(ds) <= d and not any(x <= d for x in rets.get(n, []))]
    return max(open_) if len(open_) == 1 else None


def relabel_events(rows: list[dict], events: list[dict]) -> tuple[list[dict], dict[int, dict]]:
    events = place_unknown(rows, events)
    pairs, notes = _fold(rows, events)
    out = [{**e, "rev_num": t, "labelled_rev": e["rev_num"]} if t != e["rev_num"] else e for e, t in pairs]
    return out, notes


# ---------------- the resolved reference ----------------
@dataclass
class Resolved:
    key: str
    revs: list[dict]                                      # per-rev records, oldest rev first (the answer records)
    events: dict[int, list[dict]]                         # per rev, dated events from both sources, oldest first
    conflicts: list[dict] = field(default_factory=list)   # what the sources disagree on (audit, notes, guard)
    mail_events: list[dict] = field(default_factory=list)  # the email events after the rev-label rule
    unplaced: list[dict] = field(default_factory=list)     # unknown-rev mails left out (never tied to a revision)

    @property
    def latest(self) -> dict | None:
        """The latest revision, named like the logged revisions (a rev known only from email gets their ref/title)."""
        return named(self.revs[-1], self.revs) if self.revs else None

    def rev(self, n: int) -> dict | None:
        r = next((r for r in self.revs if r["rev_num"] == n), None)
        return named(r, self.revs) if r else None

    def logged_revs(self) -> set[int]:
        return {r["rev_num"] for r in self.revs if r["has_log"]}

    def last_return(self, min_rev: int = -1):
        """(date, rev) of the newest return in any source of a revision >= min_rev, or None (a late return of an
        older revision never answers a newer one)."""
        best = None
        for n, evs in self.events.items():
            if n < min_rev:
                continue
            for ev in evs:
                d = _date(ev.get("date"))
                if ev["kind"] == "returned" and d and (best is None or d > best[0]):
                    best = (d, n)
        return best

    def note(self, rev_num: int | None = None) -> dict | None:
        """The one disagreement worth a line for this revision (or the latest), by NOTE_ORDER."""
        n = self.revs[-1]["rev_num"] if rev_num is None and self.revs else rev_num
        mine = [c for c in self.conflicts if c.get("rev") == n and c["kind"] in NOTE_ORDER
                and (c["kind"] != "log_duplicate_row" or c.get("other") is not None)]
        mine.sort(key=lambda c: NOTE_ORDER.index(c["kind"]))
        return mine[0] if mine else None


def named(rec: dict, recs: list[dict]) -> dict:
    """A rev known only from email is named like the logged revs (ref and title)."""
    logged = next((r for r in reversed(recs) if r["has_log"]), None)
    if not rec["has_log"] and logged:
        return {**rec, "ref": logged["ref"], "title": logged["title"]}
    return rec


def _pick_rows(rows: list[dict], conflicts: list[dict]) -> dict[int, dict]:
    picked: dict[int, dict] = {}
    seen: dict[int, list[dict]] = {}
    for r in rows:
        n = rev_of(r)
        seen.setdefault(n, []).append(r)
        if _prefer_row(r, picked.get(n)):
            picked[n] = r
    for n, rs in seen.items():
        if len(rs) > 1:
            codes = {status_code(r.get("status_raw"), r.get("ref_type")) for r in rs}
            c = {"kind": "log_w_beside_row" if "W" in codes and len(codes) > 1 else "log_duplicate_row", "rev": n}
            shown = status_code(picked[n].get("status_raw"), picked[n].get("ref_type"))
            other = next((r for r in rs if status_code(r.get("status_raw"), r.get("ref_type")) != shown), None)
            if c["kind"] == "log_duplicate_row" and other is not None:
                c["other"] = str(other.get("status_raw") or "")
            conflicts.append(c)
    return picked


def _log_quirks(picked: dict[int, dict], conflicts: list[dict]) -> None:
    for n, r in picked.items():
        raw_rev = str(r.get("rev") or "").strip()
        if raw_rev and not raw_rev.isdigit():
            conflicts.append({"kind": "rev_format_variant", "rev": n})
        sent, ret = _date(r.get("sent")), _date(r.get("returned"))
        code = status_code(r.get("status_raw"), r.get("ref_type"))
        if sent and ret and ret < sent:
            conflicts.append({"kind": "return_before_submission", "rev": n, "log_sent": sent.isoformat(),
                              "log_returned": ret.isoformat()})
        if code and code not in ("UR", "W", "O") and is_decided(r.get("status_raw"), r.get("ref_type")) and not ret \
                and not str(r.get("returned_raw") or "").strip():
            conflicts.append({"kind": "log_status_no_return_date", "rev": n})
        if ret and not str(r.get("status_raw") or "").strip():
            conflicts.append({"kind": "log_return_no_status", "rev": n})
    if picked:
        missing = sorted(set(range(0, max(picked) + 1)) - set(picked))
        if missing and max(picked) > 0:
            conflicts.append({"kind": "rev_skipped", "rev": max(picked), "missing": missing})


def resolve(key: str, rows: list[dict], events: list[dict], now_iso: str = "", disc=None) -> Resolved:
    """rows: this key's MASTER LOGS rows; events: its usable email events (submission / return / withdrawal),
    oldest first. disc(key, rev, field, gmail_value, log_value, mail, now_iso): silent discrepancy sink."""
    log = (lambda *a: disc(*a)) if disc else (lambda *a: None)
    conflicts: list[dict] = []
    raw = list(events or [])
    mail, relabelled = relabel_events(rows, raw)
    kept = {(e.get("message_id"), e["direction"]) for e in mail}
    unplaced = [e for e in raw if not e.get("rev_known", True) and (e.get("message_id"), e["direction"]) not in kept]
    for n, r in relabelled.items():
        conflicts.append({"kind": "rev_label_slip", "rev": n, "label": r["label"], "date": r["date"],
                          "how": r.get("how", "returned"), "day": r.get("day", r["date"])})
    picked = _pick_rows(rows, conflicts)
    _log_quirks(picked, conflicts)
    revs = _records(key, picked, mail, relabelled, now_iso, log, conflicts)
    tl = _timeline(key, picked, mail, now_iso, log)
    top = max(picked) if picked else -1
    for r in revs:
        if not r["has_log"] and r["rev_num"] > top and not r["returned"] and r["ev"]["sub"]:
            conflicts.append({"kind": "email_rev_ahead_open", "rev": r["rev_num"]})
            known = {x["rev_num"] for x in revs if x["rev_num"] < r["rev_num"]}
            if top >= 0 and r["rev_num"] > top + 1 and not (set(range(top + 1, r["rev_num"])) & known):
                ev = r["ev"]["sub"]
                conflicts.append({"kind": "rev_jump", "rev": r["rev_num"], "top": top, "date": ev["date"],
                                  "day": (ev["dt"].date().isoformat() if ev.get("dt") else ev["date"])})
        if r["has_log"] and r["ev"]["ret"] and not r["log"]["returned"]:
            conflicts.append({"kind": "return_not_in_log", "rev": r["rev_num"], "date": r["ev"]["ret"]["date"]})
        if r["has_log"] and r["log"]["returned"] and not r["ev"]["ret"] and mail:
            conflicts.append({"kind": "log_return_no_mail", "rev": r["rev_num"]})
    _mail_quirks(mail, conflicts, list(events or []))
    res = Resolved(key, revs, tl, conflicts, mail, unplaced)
    for r in revs:
        c = res.note(r["rev_num"])
        if c:
            r["note"] = c                              # the one disagreement worth a line for this revision
    return res


def _mail_quirks(mail: list[dict], conflicts: list[dict], raw: list[dict] | None = None) -> None:
    by: dict[tuple, list] = {}
    for e in mail:
        p = _email_date(e)
        if p:
            by.setdefault((e["rev_num"], e["direction"]), []).append(p[1])
    for e in raw if raw is not None else mail:      # counted before placement (an unattached mail still counts)
        if (e.get("n_refs") or 1) > 1:
            conflicts.append({"kind": "multi_ref_mail", "rev": e["rev_num"]})
        if e.get("rev_known") is False:
            conflicts.append({"kind": "mail_rev_unknown", "rev": e["rev_num"]})
    for (n, d), dates in by.items():
        dates.sort()
        if any((b - a).days <= SAME_EVENT_DAYS for a, b in zip(dates, dates[1:])):
            conflicts.append({"kind": "duplicate_mail", "rev": n, "direction": d})
        if d == "submission" and any((b - a).days > SAME_EVENT_DAYS for a, b in zip(dates, dates[1:])):
            conflicts.append({"kind": "resend_same_rev", "rev": n})


def _choose_mail(slot_k: dict | None, e: dict, k: str, lg: dict, withdrawal_dt) -> bool:
    """Should mail `e` replace the current pick for this rev and direction?"""
    if slot_k is None:
        return True
    new, cur = _email_date(e), _email_date(slot_k)
    if not (new and cur):
        return False
    if k == "sub" and withdrawal_dt is not None and cur[1] <= withdrawal_dt < new[1]:
        return True                                   # the reissue after a withdrawal is the submission that stands
    ld = _date(lg.get("returned", "") if k == "ret" else lg.get("sent") or lg.get("consultant_received") or "")
    if ld is None and k == "sub" and e.get("labelled_rev") is not None and slot_k.get("labelled_rev") is None:
        return True                                   # no logged date: the mail the return answered (folded) stands
    return ld is not None and abs((new[1] - ld).days) < abs((cur[1] - ld).days)


def _records(key, picked, mail, relabelled, now_iso, log, conflicts) -> list[dict]:
    events = [e for e in mail if e["direction"] in ("submission", "return")]
    withdrawals: dict[int, dict] = {}
    for e in mail:
        if e["direction"] == "withdrawal":
            withdrawals.setdefault(e["rev_num"], e)   # earliest withdrawal mail per rev
    revs: dict[int, dict] = {n: {"log": r, "sub": None, "ret": None} for n, r in picked.items()}
    for e in events:
        slot = revs.setdefault(e["rev_num"], {"log": None, "sub": None, "ret": None})
        k = "sub" if e["direction"] == "submission" else "ret"
        wd = _email_date(withdrawals[e["rev_num"]]) if e["rev_num"] in withdrawals else None
        if _choose_mail(slot[k], e, k, slot["log"] or {}, wd[1] if wd else None):
            if slot[k] is not None and k == "sub" and wd and _email_date(slot[k])[1] <= wd[1]:
                conflicts.append({"kind": "withdrawn_then_reissued", "rev": e["rev_num"], "withdrawn": _mail_day(wd),
                                  "reissued": _email_date(e)[1].isoformat(), "day": _mail_day(_email_date(e))})
            slot[k] = e
    out = []
    for n in sorted(revs):
        s = revs[n]
        full = s["log"] or {}
        lg, reopened = full, _reopened(full, n, events, withdrawals.get(n))
        if reopened:                                  # events after a withdrawal reopen the revision
            s = {"log": full, "sub": reopened["sub"], "ret": reopened["ret"]}
            lg = {k: full.get(k) for k in ("ref", "ref_type", "rev", "title")}
            conflicts[:] = [c for c in conflicts if not (c["kind"] == "withdrawn_then_reissued" and c["rev"] == n)]
            conflicts.append({"kind": "withdrawn_then_reissued", "rev": n, "how": "reopened",
                              "withdrawn": reopened["withdrawn"], "reissued": reopened["reissued"],
                              "day": reopened["day"]})
        rec = {"key": key, "ref": lg.get("ref") or key, "ref_type": lg.get("ref_type") or key.split("-")[0],
               "rev": _rev_text(lg.get("rev"), n) if lg else str(n), "rev_num": n, "title": lg.get("title", ""),
               "sent": lg.get("sent", ""), "returned": lg.get("returned", ""),
               "returned_raw": lg.get("returned_raw", "") if not lg.get("returned") else "",
               "status_raw": lg.get("status_raw", ""), "consultant_received": lg.get("consultant_received", ""),
               "sent_email": None, "returned_email": None, "code_pending": False,
               "has_log": bool(full), "has_email": False, "email_other": False,
               "log": {"sent": full.get("sent", ""), "returned": full.get("returned", ""),
                       "status_raw": full.get("status_raw", "")},
               "ev": {"sub": None, "ret": None}}
        for k, fld, tgt in (("sub", "sent_date", "sent"), ("ret", "return_date", "returned")):
            e = s[k]
            if not e:
                continue
            lv = lg.get(tgt, "")
            ld = _date(lv)
            parsed = _email_date(e, ld)
            if parsed is None:
                continue
            email_dt, gd = parsed
            ls = _date(lg.get("sent"))
            # a log return date before its own submission (a typo) never pushes a later return mail away
            typo = tgt == "returned" and ld is not None and ls is not None and ld < ls and gd >= ls
            if ld is not None and abs((gd - ld).days) > SAME_EVENT_DAYS and not typo:
                rec["email_other"] = True
                continue  # a different event (follow-up / withdrawal): never merged
            lr = _date(lg.get("returned"))
            rp = _email_date(s["ret"]) if s["ret"] and s["ret"].get("status") else None
            lr = lr or (rp[1] if rp else None)     # the logged return, else a return mail that carries a decision
            if k == "sub" and ld is None and lr is not None and gd > lr:
                rec["email_other"] = True
                continue  # sent after this revision's return: a later event (a re-send), never its submission date
            if k == "ret" and _not_a_return(e, gd, lg, _first_sub(mail, n)):
                conflicts.append({"kind": "mail_not_a_return", "rev": n, "date": gd.isoformat()})
                early = bool(e.get("status")) or status_code(lg.get("status_raw"), lg.get("ref_type")) != "HOLD"
                rec["mail_ignored"] = "early" if early else "no_decision"
                continue  # a reminder / hold notice, not the consultant's return
            rec[tgt] = gd.isoformat()
            rec[tgt + "_email"] = email_dt
            rec["has_email"] = True
            rec["ev"][k] = {"date": gd.isoformat(), "dt": email_dt,
                            "status": e.get("status") if k == "ret" else None}
            if tgt == "returned":
                rec["returned_raw"] = ""
            if ld is not None and ld != gd:
                log(key, n, fld, gd.isoformat(), lv, e, now_iso)
                conflicts.append({"kind": "return_date_differs" if k == "ret" else "sent_date_differs", "rev": n})
            if k == "ret":
                rt = rec["ref_type"]
                mail_code = status_code(e.get("status"), rt) if e.get("status") else ""
                log_code = status_code(lg.get("status_raw"), rt) if lg.get("status_raw") else ""
                if mail_code and log_code and mail_code != log_code:
                    log(key, n, "status", e["status"], lg["status_raw"], e, now_iso)
                    if is_decided(lg.get("status_raw"), rt):  # MASTER LOGS decided it: MASTER LOGS stands
                        conflicts.append({"kind": "code_disagree", "rev": n, "log": lg["status_raw"],
                                          "mail": e["status"], "date": gd.isoformat(), "day": _mail_day(parsed)})
                        rec["code_conflict"] = {"log": lg["status_raw"], "mail": e["status"], "date": gd.isoformat()}
                    else:                                     # the log still says under review: the return decides
                        rec["status_raw"] = e["status"]
                elif mail_code:
                    rec["status_raw"] = e["status"]
                elif _text_code_ok(e, ld, lg.get("status_raw"), rt):
                    rec["status_raw"] = e["text_status"]   # the log holds this return, dated alike, no decision
                    rec["ev"][k]["status"] = e["text_status"]
                elif not lg.get("returned"):
                    rec["status_raw"], rec["code_pending"] = "", True
        _withdrawn(rec, withdrawals.get(n), now_iso, log)
        if n in relabelled:
            rec["relabelled"] = relabelled[n]          # a submission of this rev was mailed under another rev label
        rec["source"] = ("MASTER LOGS and email" if rec["has_log"] and rec["has_email"]
                         else "Email" if rec["has_email"] else "MASTER LOGS")
        out.append(rec)
    return out


def _rev_text(raw, n: int) -> str:
    """The revision as the log writes it when it is a plain number ('02'); 'R1' / 'Rev.02' -> the number."""
    t = str(raw or "").strip()
    if not t or t.isdigit():
        return t
    return str(n) if rev_label_num(t) >= 0 else t


def _first_sub(mail: list[dict], n: int):
    """The date of the EARLIEST submission mail of revision n (or None): a later re-send never moves it."""
    ds = [p[1] for e in mail if e["rev_num"] == n and e["direction"] == "submission" and (p := _email_date(e))]
    return min(ds) if ds else None


def _not_a_return(e: dict, gd, lg: dict, first_sub) -> bool:
    """A consultant mail is not this revision's return when it is dated before the revision's logged submission, or
    (no logged submission date) before the revision's FIRST submission mail: a reminder or a forward. A later re-send
    never pushes a genuine return away. One without a decision is not a return either when MASTER LOGS shows the
    item on hold (the hold notice). The record and the timeline call it with the same arguments."""
    sent = _date(lg.get("sent"))
    if sent is not None:
        if gd < sent and not lg.get("returned"):
            return True
    elif first_sub is not None and gd < first_sub and not e.get("status"):
        return True                                   # mail-only ordering never drops a mail that carries a decision
    return not e.get("status") and status_code(lg.get("status_raw"), lg.get("ref_type")) == "HOLD"


def _reopened(lg: dict, n: int, events: list[dict], wmail: dict | None) -> dict | None:
    """A revision MASTER LOGS shows withdrawn, mailed again under the same rev AFTER the withdrawal: the reissue (and
    any return after it) is the revision now. -> {"sub", "ret", "withdrawn", "reissued", "day"} or None."""
    if not lg or status_code(lg.get("status_raw"), lg.get("ref_type")) != "W":
        return None
    wp = _email_date(wmail) if wmail else None
    wd = _date(lg.get("returned")) or (wp[1] if wp else None)
    if wd is None:
        return None
    subs = sorted(((p, e) for e in events if e["rev_num"] == n and e["direction"] == "submission"
                   and (p := _email_date(e)) and p[1] > wd), key=lambda x: x[0][1])
    if not subs:
        return None
    sp, se = subs[0]
    rets = sorted(((p, e) for e in events if e["rev_num"] == n and e["direction"] == "return"
                   and (p := _email_date(e)) and p[1] >= sp[1]), key=lambda x: x[0][1])
    return {"sub": se, "ret": rets[0][1] if rets else None, "withdrawn": wd.isoformat(), "reissued": sp[1].isoformat(),
            "day": _mail_day(sp)}


def _withdrawn(rec: dict, mail: dict | None, now_iso: str, log) -> None:
    """Withdrawn date for a withdrawn rev: the earliest withdrawal mail when it is the same event
    (within 7 days of the log's date, or the log has none), else the log's returned date."""
    rec["withdrawn"], rec["withdrawn_email"] = "", None
    code = "" if rec["code_pending"] else status_code(rec["status_raw"], rec["ref_type"])
    if code != "W":
        if mail and rec["has_log"] and not rec["log"]["returned"]:  # email says withdrawn, log does not
            log(rec["key"], rec["rev_num"], "status", "withdrawal mail", rec["log"]["status_raw"], mail, now_iso)
        return
    base = _date(rec["returned"])
    parsed = _email_date(mail, base) if mail else None
    if parsed and (base is None or abs((parsed[1] - base).days) <= SAME_EVENT_DAYS):
        email_dt, gd = parsed
        rec["withdrawn"], rec["withdrawn_email"], rec["has_email"] = gd.isoformat(), email_dt, True
        if base is not None and base != gd:
            log(rec["key"], rec["rev_num"], "withdrawn_date", gd.isoformat(), rec["returned"], mail, now_iso)
    elif base is not None:
        rec["withdrawn"], rec["withdrawn_email"] = rec["returned"], rec.get("returned_email")


def _timeline(key, picked, mail, now_iso, log) -> dict[int, list[dict]]:
    """Per rev number, events oldest first from MASTER LOGS and email. The same event in both (same kind, within
    7 days, or the log date empty) is one event and the email gives its time; other emails are their own events."""
    revs = sorted(set(picked) | {e["rev_num"] for e in mail})
    out = {}
    for n in revs:
        lg = picked.get(n) or {}
        rt = lg.get("ref_type") or key.split("-")[0]
        sub_kind = "resubmitted" if n > revs[0] else "submitted"
        mk = lambda kind, date, src, dt=None, status=None, m=None: {  # noqa: E731
            "kind": kind, "date": date or None, "dt": dt, "status": status, "source": src, "mail": m}
        L = []
        if lg.get("sent"):
            L.append(mk(sub_kind, lg["sent"], "MASTER LOGS"))
        if lg.get("consultant_received"):
            L.append(mk("received_by_consultant", lg["consultant_received"], "MASTER LOGS"))
        code = status_code(lg.get("status_raw"), rt)
        if code == "W":
            L.append(mk("withdrawn", lg.get("returned"), "MASTER LOGS"))
        elif lg.get("returned"):
            L.append(mk("returned", lg["returned"], "MASTER LOGS", status=lg.get("status_raw") or None))
        E = []
        for e in mail:
            if e["rev_num"] != n:
                continue
            parsed = _email_date(e)
            if parsed is None:
                continue
            kind = {"submission": sub_kind, "return": "returned", "withdrawal": "withdrawn"}[e["direction"]]
            if kind == "returned" and status_code(e.get("status"), rt) == "W":
                kind = "withdrawn"
            gd = parsed[1]
            if kind == "returned" and _not_a_return(e, gd, lg, _first_sub(mail, n)):
                continue  # a reminder / hold notice: not a return event
            if any(x["kind"] == kind and abs((_date(x["date"]) - gd).days) <= SAME_EVENT_DAYS for x in E):
                continue  # the same event mailed again: the earliest mail stands
            E.append(mk(kind, gd.isoformat(), "email", parsed[0], e.get("status") if kind == "returned" else None, e))
        merged, used = [], set()
        for le in L:
            i = next((i for i, ee in enumerate(E) if i not in used and ee["kind"] == le["kind"] and
                      (le["date"] is None or abs((_date(ee["date"]) - _date(le["date"])).days)
                       <= SAME_EVENT_DAYS)), None) if le["kind"] in DISC_FIELD else None
            if i is None:
                merged.append(le)
                continue
            used.add(i)
            ee = E[i]
            if le["date"] and le["date"] != ee["date"] and ee.get("mail") is not None:
                aligned = _email_date(ee["mail"], _date(le["date"]))        # an unruled mail time: the log's day may stand
                if aligned and aligned[1].isoformat() == le["date"]:
                    ee = {**ee, "date": le["date"]}
            if le["date"] and le["date"] != ee["date"]:
                log(key, n, DISC_FIELD[le["kind"]], ee["date"], le["date"], ee["mail"], now_iso)
            status = ee["status"] or le["status"]
            if not status and le["kind"] == "returned" and _text_code_ok(ee.get("mail") or {}, _date(le["date"]),
                                                                        le["status"], rt):
                status = (ee.get("mail") or {}).get("text_status")    # the gated subject code (claude/dc-autosync)
            if le["kind"] == "returned" and ee["status"] and le["status"] and \
                    status_code(ee["status"], rt) != status_code(le["status"], rt):
                log(key, n, "status", ee["status"], le["status"], ee["mail"], now_iso)
                if is_decided(le["status"], rt):
                    status = le["status"]             # MASTER LOGS decided it: MASTER LOGS stands
            merged.append({**ee, "status": status})
        merged += [ee for i, ee in enumerate(E) if i not in used]
        merged.sort(key=lambda x: (x["date"] is None, x["date"] or "", KIND_ORDER.index(x["kind"])))
        out[n] = merged
    return out


def latest(recs: list[dict]) -> dict | None:
    """The one place a 'latest revision' is chosen: the highest revision after the rev-label rule, named like the
    logged revisions."""
    return named(recs[-1], recs) if recs else None


_REV_TOKEN = re.compile(r"^\s*(?:rev(?:ision)?|r)?[\s.\-_:#]*0*(\d{1,3})\s*$", re.I)


def rev_label_num(text) -> int:
    """'2', '02', 'R2', 'Rev.02', 'rev 2' -> 2; anything else (a letter revision, blank) -> -1."""
    m = _REV_TOKEN.match(str(text if text is not None else ""))
    return int(m.group(1)) if m else -1
