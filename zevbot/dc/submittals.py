"""Phase 2 submittal tracking (first slice): what is pending with the consultant, and where the mail is ahead of
MASTER LOGS. Read-only; design in docs/PHASE2_SUBMITTALS.md.

Built on the Phase 1 pieces, never a second parser:
  * MASTER LOGS rows from DCService.master (byte-copy read), the standing row per revision from
    service._prefer_row (owner's withdrawn rule);
  * mails from DCService._resolved (the one resolver, zevbot/dc/timeline.py: the rev-label rule applied; the one
    family rule: a mail spelled 66 / 066 joins a logged item only through refs.mail_belongs), dates through the
    cutoff rule (timeline._email_date);
  * statuses through codes.status_code / plain_status (raw codes are never shown).

Accuracy over coverage: a mail whose revision is not known for this reference is never tied to a revision; a mail
over 7 days from the log date is another event; a return mail dated before the revision's logged submission is
skipped; anything not decidable is counted, never guessed. Discrepancies are NOTES: nothing is written anywhere
(not to MASTER LOGS, not to the Gmail index, not to the discrepancy store).
"""
from __future__ import annotations

import datetime as _dt
import re

from zevbot import profile as P
from zevbot.dc.cutoff import DUBAI
from zevbot.dc import display as D
from zevbot.dc import submittal_ask as SA
from zevbot.dc.codes import PENDING, is_decided, plain_status, status_code
from zevbot.dc.service import ADMIN, SAME_EVENT_DAYS, DCService, _date, _email_date, _prefer_row

SUBMITTAL_TYPES = P.get_strs("doctypes.submittal_with_rfi")
GRACE_DAYS = 1          # a mail from today is not "log behind" yet: the log is updated the same day
MAX_ITEMS = 8
HIGH = ("status_mismatch", "return_not_logged", "withdrawal_not_logged", "rev_not_logged")
LOW = ("rev_named_in_mail", "return_date_differs", "sent_date_differs")
KIND_ORDER = {k: i for i, k in enumerate(HIGH + LOW)}
NO_MAIL_DISCREPANCY = "The discrepancy check needs fresh email data."
NOTES_ONLY = "Notes only: MASTER LOGS is not changed."


def _freshness(gmail: dict) -> dict:
    """{state: fresh | stale | missing, at}: what the answer says about the age of the mail data (rendered in either
    language by zevbot.dc.submittal_ask.fresh_line)."""
    last = gmail.get("last_sync")
    dubai = DUBAI
    if gmail.get("fresh") and last is not None:
        d = last.astimezone(dubai)
        return {"state": "fresh", "at": f"{d.day} {d:%b} {d:%H:%M}"}
    if last is not None:
        return {"state": "stale", "at": D.fmt_date(last.astimezone(dubai).date())}
    return {"state": "missing", "at": ""}


def _rev_label(row: dict, n: int) -> str:
    r = str((row or {}).get("rev") or "").strip()
    if r.isdigit() or not r:
        return f"Rev {int(r) if r.isdigit() else n:02d}"
    return f"Rev {r}"


def _period_name(start: _dt.date, end: _dt.date, today: _dt.date) -> str:
    """The period words for a plain window (the English display of returns())."""
    if start == end == today:
        return "today"
    if start == end:
        return "yesterday" if today - start == _dt.timedelta(days=1) else "on " + D.fmt_date(start)
    return "from " + D.fmt_date(start) + " to " + D.fmt_date(end)


# ---------------------------------------------------------------- log quirks (reported, never guessed)
_GENERIC = frozenset("""the and for with from into of to in on at by a an or as is are was were be this that
submittal submittals submission material materials method statement statements shop drawing drawings request rev
revision supply installation proposed works work system systems details detail technical clarification""".split())
TWO_ITEMS_OVERLAP = 0.25     # titles of one reference share less than this share of the SHORTER title's content words


def _title_tokens(title) -> frozenset:
    return frozenset(w for w in re.findall(r"[a-z]{3,}", str(title or "").lower()) if w not in _GENERIC)


def log_quirks(rows, types=SUBMITTAL_TYPES) -> list[dict]:
    """Oddities in MASTER LOGS itself, reported as facts and never repaired or guessed:
    - two_items: one reference number whose rows carry clearly different titles (it holds two different items);
    - duplicate_rev: the same revision of one reference logged on more than one row.
    [{"kind", "key", "rows": [row numbers], "revs": [...]}], sorted by key."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("ref_type") in types:
            by.setdefault(r["ref_key"], []).append(r)
    out = []
    for key in sorted(by):
        rs = by[key]
        titled: dict = {}
        for r in rs:
            tt = _title_tokens(r.get("title"))
            if len(tt) >= 2:
                titled.setdefault(tt, r)
        sets = list(titled)
        if any(len(a & b) / min(len(a), len(b)) < TWO_ITEMS_OVERLAP for i, a in enumerate(sets) for b in sets[i + 1:]):
            out.append({"kind": "two_items", "key": key, "rows": sorted(int(r["row"]) for r in titled.values())[:4],
                        "revs": []})
        seen: dict = {}
        for r in rs:
            seen.setdefault((r.get("sheet"), max(r["rev_num"], 0)), []).append(r)
        dup = sorted({n for (_sh, n), g in seen.items() if len(g) > 1})
        if dup:
            out.append({"kind": "duplicate_rev", "key": key, "rows": [], "revs": dup[:4]})
    return out


class SubmittalTracker:
    def __init__(self, svc: DCService, types=SUBMITTAL_TYPES, grace_days: int = GRACE_DAYS):
        self.svc = svc
        self.types = tuple(types)
        self.grace_days = int(grace_days)

    # ---------------------------------------------------------------- shared
    def _start(self, role, tool):
        """(ctx, None) or (None, final refused / unavailable result)."""
        _q, ctx = self.svc._start("", role, tool)
        if not isinstance(ctx, dict) or "rows" not in ctx:
            return None, ctx
        return ctx, None

    def _submittals(self, ctx, mail: bool = False) -> list[dict]:
        """One record per logged key of the tracked types: {key, ref, type, title, revs {n: standing row}, top}.
        mail: the caller reads the mail of these keys, so it is fetched in ONE batched query up front (QA-10)."""
        by: dict[str, dict] = {}
        for r in ctx["rows"]:
            if r.get("ref_type") not in self.types:
                continue
            s = by.setdefault(r["ref_key"], {"key": r["ref_key"], "type": r["ref_type"], "revs": {}})
            n = max(r["rev_num"], 0)  # a blank revision cell is the first issue
            if _prefer_row(r, s["revs"].get(n)):
                s["revs"][n] = r
        out = []
        for key in sorted(by):
            s = by[key]
            s["top"] = max(s["revs"])
            row = s["revs"][s["top"]]
            s["ref"], s["title"] = row.get("ref") or key, row.get("title") or ""
            out.append(s)
        if mail:
            self.svc.prime_mail([s["key"] for s in out], ctx)
        return out

    def _mails(self, key: str, ctx) -> list[dict]:
        """The one resolver's mail events for a key (rev-label rule applied), plus the unknown-revision mails it left
        unattached: those are counted here, never tied to a revision."""
        r = self.svc._resolved(key, ctx, quiet=True)
        return sorted(r.mail_events + r.unplaced, key=lambda e: str(e.get("date") or ""))

    def _today(self, ctx) -> _dt.date:
        return ctx["today"]

    # ---------------------------------------------------------------- pending with the consultant
    def pending(self, role, min_days: int = 14, limit: int | None = 20) -> dict:
        """Latest revisions sent to the consultant and not returned, older than `min_days` days (0 = all).
        `items` holds the oldest `limit` (None = all); `count` is the full number."""
        ctx, refused = self._start(role, "dc_pending")
        if refused is not None:
            return refused
        min_days = max(int(min_days), 0)
        today, fresh = self._today(ctx), bool(ctx["gmail"].get("fresh"))
        items, mail_ahead = [], []
        counts = {"tracked": 0, "pending_all": 0, "listed": 0, "mail_ahead": 0, "no_sent_date": 0, "unclear": 0,
                  "on_hold": 0, "upcoming": 0}
        upcoming: list[str] = []      # submission dates after today (planned / typed ahead): said as "upcoming"
        for s in self._submittals(ctx, mail=True):
            counts["tracked"] += 1
            n, row = s["top"], s["revs"][s["top"]]
            raw = str(row.get("status_raw") or "").strip()
            code = status_code(raw, s["type"])
            if row.get("returned") or str(row.get("returned_raw") or "").strip():
                continue  # returned (decided or not): not with the consultant
            if code == "HOLD":
                counts["on_hold"] += 1
                continue
            if raw and code != "UR":
                if not code:
                    counts["unclear"] += 1  # status text the table does not know: never listed as pending
                continue  # decided / withdrawn without a return date: not pending
            sent = _date(row.get("sent"))
            if sent is None:
                counts["no_sent_date"] += 1
                continue
            age = (today - sent).days
            if age < 0:
                counts["upcoming"] += 1  # dated after today: never stated as submitted, said as "upcoming"
                upcoming.append(sent.isoformat())
                continue
            counts["pending_all"] += 1
            if min_days and age <= min_days:
                continue
            ahead = self._mail_ahead(s, n, sent, ctx) if fresh else None
            item = {"ref": s["ref"], "key": s["key"], "rev": row.get("rev") or "", "rev_num": n, "title": s["title"],
                    "sent": row["sent"], "sent_source": row.get("sent_source") or "submitted", "days": age,
                    "status": plain_status(raw, s["type"]), "sheet": row.get("sheet"), "row": row.get("row")}
            if ahead:
                item["mail"] = ahead
                mail_ahead.append(item)
                continue
            items.append(item)
        items.sort(key=lambda i: (-i["days"], i["key"]))
        counts["listed"], counts["mail_ahead"] = len(items), len(mail_ahead)
        status = "found" if items else "none"
        ahead = [{"key": i["key"], "ref": i["ref"], "rev": i["rev"], "mail": i["mail"]} for i in mail_ahead]
        extra = {"consultant": self.svc.consultant, "today": today.isoformat(), "freshness": _freshness(ctx["gmail"]),
                 "upcoming": sorted(upcoming)}
        display = SA.render_pending({"items": items, "count": len(items), "counts": counts, "min_days": min_days,
                                     "mail_ahead": ahead, **extra}, "en")
        return self.svc._result(status, display, ctx, tool="dc_pending", min_days=min_days, items=items[:limit],
                                mail_ahead=ahead, count=len(items), counts=counts, **extra)

    def _mail_ahead(self, s: dict, n: int, sent: _dt.date, ctx) -> dict | None:
        """What the mail shows beyond a pending revision: its return or withdrawal (same revision, dated on or
        after its submission), or a newer revision named in the consultant's per-reference table. None when
        nothing (or only mails with no known revision, or a newer revision read from a subject line)."""
        for e in self._mails(s["key"], ctx):
            if not e.get("rev_known"):
                continue
            parsed = _email_date(e)
            if parsed is None or parsed[1] < sent:
                continue
            rn = e["rev_num"]
            if rn == n and e["direction"] == "withdrawal" and self._reissued_after(s, n, parsed[1], ctx):
                continue  # withdrawn, then reissued: the reissue is the item (owner rule), still pending
            if rn == n and e["direction"] in ("return", "withdrawal"):
                return {"kind": "returned" if e["direction"] == "return" else "withdrawn", "rev_num": rn,
                        "date": parsed[1].isoformat(), "message_id": e.get("message_id")}
            # a newer revision only from the consultant's per-reference table: a subject-line revision can be a
            # labelling slip ("_03" that is Rev 02) and stays a "check the cover" note, the item stays listed
            if rn > n and e["direction"] in ("submission", "return") and e.get("rev_source") == "ref":
                return {"kind": "newer_rev", "rev_num": rn, "date": parsed[1].isoformat(),
                        "message_id": e.get("message_id")}
        return None

    def _reissued_after(self, s: dict, n: int, withdrawn: _dt.date, ctx) -> bool:
        """Owner rule "if it is withdrawn, replace that with the latest": was revision n issued again after its
        withdrawal? Yes when the log's standing row for n is dated after the withdrawal, a newer logged revision is
        dated on or after it, or a submission mail (revision known for this reference) does the same."""
        for m, row in s["revs"].items():
            sent = _date(row.get("sent"))
            if sent is not None and m >= n and (sent > withdrawn or (m > n and sent == withdrawn)):
                return True
        for e in self._mails(s["key"], ctx):
            if e["direction"] != "submission" or not e.get("rev_known") or e["rev_num"] < n:
                continue
            parsed = _email_date(e)
            if parsed and (parsed[1] > withdrawn or (e["rev_num"] > n and parsed[1] == withdrawn)):
                return True
        return False

    # ---------------------------------------------------------------- snapshot (the morning digest)
    def snapshot(self, role, overdue_days: int = 14) -> dict:
        """The state of every tracked submittal's latest revision, for the digest's day-to-day comparison:
        {"date", "mail_fresh", "items": {key: {rev, st (pending | returned | withdrawn | hold | unknown), code,
        sent, ret, title, ref, days}}, "overdue": [keys], "notes": ["kind|key|rev|message_id"],
        "quirks": ["kind|key|..."]}. Same classification as pending(): a pending item whose mail shows a return
        is still pending here (the note says the log is behind) and is not overdue."""
        ctx, refused = self._start(role, "dc_digest")
        if refused is not None:
            return refused
        today, fresh = self._today(ctx), bool(ctx["gmail"].get("fresh"))
        items, overdue = {}, []
        for s in self._submittals(ctx, mail=True):
            n, row = s["top"], s["revs"][s["top"]]
            raw = str(row.get("status_raw") or "").strip()
            code = status_code(raw, s["type"])
            sent, ret = _date(row.get("sent")), _date(row.get("returned"))
            returned = ret is not None or bool(str(row.get("returned_raw") or "").strip())
            if code == "W":
                st = "withdrawn"
            elif returned or is_decided(raw, s["type"]):
                st = "returned"
            elif code == "HOLD":
                st = "hold"
            elif (not raw or code == "UR") and sent is not None and sent <= today:
                st = "pending"
            else:
                st = "unknown"
            days = (today - sent).days if sent is not None else None
            items[s["key"]] = {"rev": n, "st": st, "code": code if st in ("returned", "withdrawn") else "",
                               "sent": sent.isoformat() if sent else "", "ret": ret.isoformat() if ret else "",
                               "title": D.short_title(s["title"], 40), "ref": s["ref"], "days": days}
            if st == "pending" and days is not None and days > overdue_days:
                if not (fresh and self._mail_ahead(s, n, sent, ctx)):
                    overdue.append(s["key"])
        notes = []
        if fresh:
            res = self.discrepancies(role, "high", limit=None)
            notes = [f"{x['kind']}|{x['key']}|{x['rev_num']}|{x.get('message_id')}" for x in res.get("notes") or []]
        quirks = [f"{q['kind']}|{q['key']}|{','.join(map(str, q['revs']))}" for q in log_quirks(ctx["rows"], self.types)]
        return {"date": today.isoformat(), "mail_fresh": fresh, "items": items, "overdue": sorted(overdue),
                "notes": notes, "quirks": quirks}

    # ---------------------------------------------------------------- what came back in a period
    def returns(self, role, start: _dt.date, end: _dt.date, kind: str = "returned", limit: int | None = None) -> dict:
        """Consultant returns dated start..end (Dubai dates, both included), from MASTER LOGS and, when the mail is
        fresh, return mails the log does not hold yet (the cutoff rule applied). kind: returned (every return),
        rejected (code D), approved (A or B). A return with no decision (mail without an indexed code, or a logged
        return with no status) is listed under `returned` as "decision not recorded yet" and is never counted as
        rejected / approved: it goes to `undecided` for those two kinds. A withdrawal is not a return."""
        ctx, refused = self._start(role, "dc_returned")
        if refused is not None:
            return refused
        today, fresh = self._today(ctx), bool(ctx["gmail"].get("fresh"))
        found: dict[tuple, dict] = {}
        skipped = {"undated": 0, "rev_unknown": 0}
        for s in self._submittals(ctx, mail=True):
            t = s["type"]
            for n, row in s["revs"].items():
                raw = str(row.get("status_raw") or "").strip()
                if status_code(raw, t) == "W":
                    continue
                rd = _date(row.get("returned"))
                if rd is not None:
                    if start <= rd <= end:
                        found[(s["key"], n)] = self._return_item(s, n, row, rd, raw, "log")
                elif is_decided(raw, t) or str(row.get("returned_raw") or "").strip():
                    skipped["undated"] += 1      # returned, but the log has no usable date: no window to put it in
            if not fresh:
                continue
            for e in self._mails(s["key"], ctx):
                if e["direction"] != "return":
                    continue
                if not e.get("rev_known"):
                    skipped["rev_unknown"] += 1
                    continue
                parsed = _email_date(e)
                if parsed is None or not start <= parsed[1] <= end or parsed[1] > today:
                    continue
                n, key = e["rev_num"], (s["key"], e["rev_num"])
                if key in found:
                    continue
                row = s["revs"].get(n)
                if row is not None:
                    raw = str(row.get("status_raw") or "").strip()
                    if (status_code(raw, t) == "W" or _date(row.get("returned")) is not None
                            or str(row.get("returned_raw") or "").strip() or is_decided(raw, t)):
                        continue                 # the log already holds this return (or it is withdrawn)
                    sent = _date(row.get("sent"))
                    if sent is not None and parsed[1] < sent:
                        continue                 # dated before its own submission: not this revision's return
                elif e.get("rev_source") != "ref":
                    skipped["rev_unknown"] += 1  # a revision from a subject line is no evidence of a new revision
                    continue
                found[key] = self._return_item(s, n, row or {}, parsed[1], e.get("status") or "", "mail")
        every = sorted(found.values(), key=lambda i: (i["returned"], i["key"]), reverse=True)
        decided = [i for i in every if i["code"]]
        undecided = [] if kind == "returned" else [i for i in every if not i["code"]]
        if kind == "rejected":
            items = [i for i in decided if i["code"] == "D"]
        elif kind == "approved":
            items = [i for i in decided if i["code"] in ("A", "B")]
        else:
            items = every
        counts = {"returned": len(every), "decided": len(decided), "undecided": len(every) - len(decided)}
        counts.update({"skipped_" + k: v for k, v in skipped.items()})
        extra = {"consultant": self.svc.consultant, "today": today.isoformat(), "freshness": _freshness(ctx["gmail"]),
                 "kind": kind, "start": start.isoformat(), "end": end.isoformat(), "counts": counts,
                 "all_returned": decided, "undecided": undecided}
        res = self.svc._result("found" if items else "none", "", ctx, tool="dc_returned", items=items[:limit],
                               count=len(items), **extra)
        res["display"] = SA.render_returns({**res, "items": items}, SA.Ask(kind, "en", 0, start.isoformat(),
                                                                          end.isoformat(), _period_name(start, end,
                                                                                                         today)), "en")
        return res

    @staticmethod
    def _return_item(s: dict, n: int, row: dict, when: _dt.date, raw: str, source: str) -> dict:
        t = s["type"]
        code = status_code(raw, t) if is_decided(raw, t) else ""
        return {"key": s["key"], "ref": s["ref"], "rev": row.get("rev") or "", "rev_num": n, "title": s["title"],
                "returned": when.isoformat(), "code": code, "source": source,
                "status": plain_status(code, t) if code else PENDING}

    # ---------------------------------------------------------------- director questions: overview, submitted
    def overview(self, role, types: str = "") -> dict:
        """The register at a glance for a director ("overall status", "where do we stand"): per submittal type, the
        latest revision of every reference counted by its state in MASTER LOGS. "With the consultant" comes from
        pending() itself (same rules, same mail check), so it always agrees with "what's pending with the consultant".
        Nothing is guessed: states the log does not explain are counted as such."""
        ctx, refused = self._start(role, "dc_overview")
        if refused is not None:
            return refused
        today = self._today(ctx)
        want = {t for t in str(types or "").split(",") if t}
        total: dict[str, int] = {}
        by_type: dict[str, dict] = {}
        upcoming = []
        for s in self._submittals(ctx):
            if want and s["type"] not in want:
                continue
            row = s["revs"][s["top"]]
            raw = str(row.get("status_raw") or "").strip()
            code = status_code(raw, s["type"])
            sent = _date(row.get("sent"))
            returned = row.get("returned") or str(row.get("returned_raw") or "").strip()
            if code in ("A", "B", "C", "D", "R", "FI", "W", "NA", "HOLD"):
                b = code
            elif returned:
                b = "returned_no_decision"
            elif raw and code != "UR":
                b = "unclear"
            elif sent is None:
                b = "no_date"
            elif sent > today:
                b, _ = "upcoming", upcoming.append(sent.isoformat())
            else:
                b = "open"
            total[b] = total.get(b, 0) + 1
            t = by_type.setdefault(s["type"], {"n": 0})
            t["n"] += 1
            t[b] = t.get(b, 0) + 1
        pend = self.pending(role, 0, limit=None)
        if pend.get("status") not in ("found", "none"):
            return pend                           # never an invented "With the consultant: 0"
        items = [i for i in pend.get("items") or [] if not want or i["key"].split("-")[0] in want]
        ahead = [a for a in pend.get("mail_ahead") or [] if not want or a["key"].split("-")[0] in want]
        n = sum(t["n"] for t in by_type.values())
        return self.svc._result("found" if n else "none", "", ctx, tool="dc_overview", total=n, buckets=total,
                                by_type=by_type, with_consultant=len(items),
                                over14=sum(1 for i in items if i["days"] > 14), mail_ahead=len(ahead),
                                upcoming=sorted(upcoming), types=sorted(want), consultant=self.svc.consultant,
                                today=today.isoformat(), freshness=_freshness(ctx["gmail"]))

    def submissions(self, role, start: _dt.date, end: _dt.date, limit: int | None = None, types: str = "") -> dict:
        """Revisions MASTER LOGS shows as submitted start..end (both included, Dubai dates): every revision whose
        submission date falls in the window, with its state now. A date after today is never "submitted": such rows
        are counted as upcoming (with their dates) when they fall in the next 7 days. Source: the log only (a
        submission mail without a logged row cannot name its revision safely)."""
        ctx, refused = self._start(role, "dc_submitted")
        if refused is not None:
            return refused
        today, fresh = self._today(ctx), bool(ctx["gmail"].get("fresh"))
        end = min(end, today)
        want = {t for t in str(types or "").split(",") if t}
        items, upcoming = [], []
        for s in self._submittals(ctx, mail=True):
            if want and s["type"] not in want:
                continue
            for n, row in s["revs"].items():
                sent = _date(row.get("sent"))
                if sent is None:
                    continue
                if sent > today:
                    if sent <= today + _dt.timedelta(days=7):
                        upcoming.append(sent.isoformat())
                    continue
                if not start <= sent <= end:
                    continue
                state, code, status, newer = self._revision_state(s, n, row, sent, ctx, fresh)
                items.append({"key": s["key"], "ref": s["ref"], "type": s["type"], "rev": row.get("rev") or "",
                              "rev_num": n, "title": s["title"], "sent": sent.isoformat(), "code": code,
                              "status": status, "state": state, "newer_rev": newer})
        items.sort(key=lambda i: (i["sent"], i["key"]), reverse=True)
        return self.svc._result("found" if items else "none", "", ctx, tool="dc_submitted", items=items[:limit],
                                count=len(items), start=start.isoformat(), end=end.isoformat(),
                                upcoming=sorted(upcoming), consultant=self.svc.consultant, today=today.isoformat(),
                                freshness=_freshness(ctx["gmail"]))

    def _revision_state(self, s: dict, n: int, row: dict, sent: _dt.date, ctx, fresh: bool):
        """(state, code, plain words, newer revision) of ONE logged revision, never a guess (Fable review of D-B):
        decided (its code) | returned_nd (returned, no decision) | hold | na | unclear (a status the log does not
        explain) | superseded (a newer revision is logged; this one has no decision) | mail_ahead (the mail shows it
        returned / withdrawn / replaced, the log is not updated) | open (latest revision, blank or under review)."""
        t = s["type"]
        raw = str(row.get("status_raw") or "").strip()
        code = status_code(raw, t)
        if is_decided(raw, t) and code not in ("NA",):
            return "decided", code, plain_status(code, t), None
        if row.get("returned") or str(row.get("returned_raw") or "").strip():
            return "returned_nd", "", PENDING, None
        if code == "HOLD":
            return "hold", "", plain_status("HOLD", t), None
        if code == "NA":
            return "na", "", plain_status("NA", t), None
        if raw and code != "UR":
            return "unclear", "", "", None
        if n < s["top"]:
            return "superseded", "", "", s["top"]
        if fresh and self._mail_ahead(s, n, sent, ctx):
            return "mail_ahead", "", "", None
        return "open", "", "", None

    # ---------------------------------------------------------------- discrepancies (notes only)
    def discrepancies(self, role, severity: str = "high", limit: int | None = 50) -> dict:
        """Notes where the mail and MASTER LOGS disagree. severity 'high' lists the high kinds, 'all' adds the
        date differences. Counts always cover every kind."""
        ctx, refused = self._start(role, "dc_discrepancies")
        if refused is not None:
            return refused
        if not ctx["gmail"].get("fresh"):
            display = "\n".join(x for x in (NO_MAIL_DISCREPANCY, D.email_line(ctx["gmail"])) if x)
            return self.svc._result("no_email", display, ctx, tool="dc_discrepancies", notes=[], count=0,
                                    counts={})
        notes, skipped = [], {"rev_unknown": 0, "too_recent": 0, "before_submission": 0, "older_rev_not_logged": 0,
                              "other_event": 0, "reissued_after_withdrawal": 0}
        for s in self._submittals(ctx, mail=True):
            notes.extend(self._check(s, ctx, skipped))
        notes.sort(key=lambda x: (KIND_ORDER[x["kind"]], -int(x["mail_date"].replace("-", "")), x["key"]))
        counts = {k: sum(1 for x in notes if x["kind"] == k) for k in HIGH + LOW}
        counts.update({"skipped_" + k: v for k, v in skipped.items()})
        shown = [x for x in notes if severity == "all" or x["severity"] == "high"]
        status = "found" if shown else "none"
        return self.svc._result(status, self._notes_display(shown, ctx, counts), ctx, tool="dc_discrepancies",
                                notes=shown[:limit], count=len(shown), counts=counts)

    def _check(self, s: dict, ctx, skipped: dict) -> list[dict]:
        today = self._today(ctx)
        latest_ok = today - _dt.timedelta(days=self.grace_days)
        revs, top, t = s["revs"], s["top"], s["type"]
        found: dict[tuple, dict] = {}

        def note(kind, n, e, mail_date, log_side, mail_side):
            k = (kind, n)
            if k not in found:  # events come oldest first: the earliest mail per kind and revision
                found[k] = {"kind": kind, "severity": "high" if kind in HIGH else "low", "key": s["key"],
                            "ref": s["ref"], "rev_num": n, "rev": _rev_label(revs.get(n), n), "title": s["title"],
                            "log": log_side, "mail": mail_side, "mail_date": mail_date.isoformat(),
                            "message_id": e.get("message_id"), "sheet": (revs.get(n) or {}).get("sheet"),
                            "row": (revs.get(n) or {}).get("row")}

        for e in self._mails(s["key"], ctx):
            if not e.get("rev_known"):
                skipped["rev_unknown"] += 1
                continue
            n, d = e["rev_num"], e["direction"]
            # the log's own date for this event: at an unruled time (exact 16:00 / 10:00, Sunday outgoing) either candidate
            field = {"return": "returned", "submission": "sent"}.get(d)   # a withdrawal has no logged date to match
            logged = _date((revs.get(n) or {}).get(field)) if field else None
            parsed = _email_date(e, logged)
            if parsed is None:
                skipped["rev_unknown"] += 1
                continue
            gd = parsed[1]
            if gd > latest_ok:
                skipped["too_recent"] += 1
                continue
            lab = e.get("labelled_rev")
            if lab is not None and lab > top and d == "submission":
                # the resolver folded a subject-line revision into the revision that answered / holds it: still a
                # "check the cover" note on the label the mail used; the item keeps its logged revision
                note("rev_named_in_mail", lab, e, gd, "no such revision", "submitted")
                continue
            if n > top:
                if d in ("submission", "return"):
                    # a revision from a subject line can be a labelling slip (owner lesson: a "_03" subject was
                    # formally Rev 02): only the consultant's per-reference return table makes it a claim, else "check"
                    kind = "rev_not_logged" if d == "return" and e.get("rev_source") == "ref" else "rev_named_in_mail"
                    note(kind, n, e, gd, "no such revision", "returned" if d == "return" else "submitted")
                continue
            row = revs.get(n)
            if row is None:
                skipped["older_rev_not_logged"] += 1  # the log may keep only some early revisions: not a claim
                continue
            raw = str(row.get("status_raw") or "").strip()
            code = status_code(raw, t)
            ld_sent, ld_ret = _date(row.get("sent")), _date(row.get("returned"))
            if d == "return":
                if ld_ret is None:
                    if ld_sent is not None and gd < ld_sent:
                        skipped["before_submission"] += 1
                        continue
                    if not str(row.get("returned_raw") or "").strip() and (code == "UR" or not raw):
                        note("return_not_logged", n, e, gd, plain_status(raw, t), e.get("status"))
                    continue
                if abs((gd - ld_ret).days) > SAME_EVENT_DAYS:
                    skipped["other_event"] += 1
                    continue
                mail_code = status_code(e.get("status"), t)
                if mail_code and mail_code != code:
                    note("status_mismatch", n, e, gd, plain_status(raw, t), e.get("status"))
                if gd != ld_ret:
                    note("return_date_differs", n, e, gd, row["returned"], gd.isoformat())
            elif d == "withdrawal":
                if code != "W" and ld_ret is None:
                    if self._reissued_after(s, n, gd, ctx):
                        skipped["reissued_after_withdrawal"] += 1  # owner rule: the reissue replaces it
                    else:
                        note("withdrawal_not_logged", n, e, gd, plain_status(raw, t), "withdrawn")
            elif d == "submission" and row.get("sent_source") == "submitted" and ld_sent is not None:
                # only a real "Submitted" column: <consultant> Received Date is the hard-copy stamp, another event
                if abs((gd - ld_sent).days) <= SAME_EVENT_DAYS and gd != ld_sent:
                    note("sent_date_differs", n, e, gd, row["sent"], gd.isoformat())
        return list(found.values())

    def _note_line(self, x: dict, today: _dt.date) -> str:
        who, t = self.svc.consultant, x["key"].split("-")[0]
        when = D._short_date(x["mail_date"], today)
        head = f"*{x['key']}* {x['rev']}: "
        if x["kind"] == "return_not_logged":
            dec = plain_status(x["mail"], t) if status_code(x["mail"], t) else "decision not in the mail index"
            return head + f"no return logged; email shows {who} returned it {when} ({dec.lower()})"
        if x["kind"] == "status_mismatch":
            return head + (f"MASTER LOGS says {x['log'].lower()}; {who}'s return email says "
                           f"{plain_status(x['mail'], t).lower()} ({when})")
        if x["kind"] == "withdrawal_not_logged":
            return head + f"email shows it withdrawn {when}; MASTER LOGS says {x['log'].lower()}"
        if x["kind"] == "rev_not_logged":
            return head + f"not in MASTER LOGS; email shows it {x['mail']} {when}"
        if x["kind"] == "rev_named_in_mail":
            return head + f"named only in an email subject ({x['mail']} {when}); check the cover"
        if x["kind"] == "return_date_differs":
            return head + f"return logged {D._short_date(x['log'], today)}, email {when}"
        return head + f"submission logged {D._short_date(x['log'], today)}, email {when}"

    def _notes_display(self, notes: list[dict], ctx, counts: dict | None = None) -> str:
        today = self._today(ctx)
        if not notes:
            lines = ["*No open notes: MASTER LOGS is not behind the email.*"]
        else:
            n = len(notes)
            lines = [f"*{n} note{'s' if n != 1 else ''}: email ahead of MASTER LOGS*"]
            lines += [self._note_line(x, today) for x in notes[:MAX_ITEMS]]
            if n > MAX_ITEMS:
                lines.append(f"First {MAX_ITEMS} of {n} shown.")
            lines.append(NOTES_ONLY)
        hidden = {k: v for k, v in (counts or {}).items() if k in LOW and v and not any(x["kind"] == k for x in notes)}
        if hidden:
            words = {"rev_named_in_mail": ("revision named only in an email subject",
                                           "revisions named only in email subjects"),
                     "return_date_differs": ("return date a few days apart", "return dates a few days apart"),
                     "sent_date_differs": ("submission date a few days apart", "submission dates a few days apart")}
            lines.append("Also to check: " + ", ".join(f"{v} {words[k][v != 1]}" for k, v in hidden.items()) + ".")
        tail = D.freshness(ctx["gmail"])
        if tail:
            lines.append(tail)
        return D.cap("\n".join(lines))
