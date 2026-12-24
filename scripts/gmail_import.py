"""Index an entire mailbox (metadata only) into the Gmail index SQLite that zevbot.dc.gmail reads.

Input : a folder of page_NN.json files (each a JSON list of message records
        {id, thread_id, date, subject, from, to[], cc[], labels[], snippet}) or explicit files, plus an
        optional --statuses JSON {"<message_id>": {"<REF-KEY>": {"rev": "NN", "status": "C"}}} (codes only).
Output: upsert into --out (default ../zevbot-state/gmail_index.sqlite; outside Git). Idempotent.
Stored: ids, dates, subject (<=300), sender display name, sender/recipient domains, refs, rev, status codes,
        direction, snippet (<=160). NO bodies, NO attachments, NO addresses. Drafts are skipped.
Output printed: counts only (never subjects, senders or snippets).

Usage : python scripts/gmail_import.py PAGES_DIR_OR_FILES... [--statuses FILE] [--out FILE]
            [--consultant-domain D ...] [--company-domain D ...] [--config config.local.json]
Domains come from the options, else from the `gmail` key (consultant_domains, company_domains) of --config.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import email.utils
import glob
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from zevbot import names  # noqa: E402
from zevbot.dc.cutoff import DUBAI  # noqa: E402
from zevbot.dc.gmail import is_injection  # noqa: E402
from zevbot.dc.refs import parse_refs  # noqa: E402
from zevbot.dc.sync import is_withdrawal_subject  # noqa: E402

DEFAULT_OUT = names.pick(ROOT.parent, "state") / "gmail_index.sqlite"
SUBMITTAL_TYPES = {"SD", "MAT", "PRQ", "MS", "TEC", "SAM", "RFI", "WIR", "MIR", "CVI"}
SNIPPET_MAX = 160
SUBJECT_MAX = 300

SCHEMA = """
create table if not exists docs(id integer primary key, source text, src_path text, ref text, ref_key text,
  ref_type text, discipline text, title text, rev text, rev_num integer, sent_date text, return_date text,
  status text, status_text text, is_latest integer default 0, sheet text, row integer, origin text,
  body text, extra text);
create index if not exists docs_key on docs(src_path, ref_key);
create table if not exists sources(path text primary key, kind text, mtime real, size integer,
  indexed_at text, checked_at real, rows integer);
create table if not exists gmail(message_id text primary key, thread_id text, date text, subject text,
  from_addr text, from_domain text, to_domain text, refs text, rev text, status text, direction text,
  snippet text, imported_at text);
create table if not exists discrepancies(id integer primary key, ref text, rev text, field text,
  gmail_value text, log_value text, gmail_message_id text, gmail_thread_id text, gmail_date text, logged_at text,
  unique(ref, rev, field, gmail_value, log_value));
create table if not exists sync_cursor(name text primary key, value text, updated_at text);
"""


def connect(path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.executescript(SCHEMA)
    try:
        con.execute("create virtual table if not exists docs_fts using fts5(ref_key, title, body, "
                    "content='docs', content_rowid='id')")
    except sqlite3.OperationalError:
        pass  # FTS5 missing: same as the old importer
    return con


def parse_date(v):
    """ISO-8601 or RFC-2822 string -> aware datetime, or None. Naive values are taken as UTC."""
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    d = None
    try:
        d = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = email.utils.parsedate_to_datetime(s)
        except (TypeError, ValueError, IndexError):
            return None
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)


def _domain(s) -> str:
    m = re.search(r"@([A-Za-z0-9.\-]+)", s or "")
    return m.group(1).lower().rstrip(".") if m else ""


def _display_name(s) -> str:
    name = email.utils.parseaddr(s or "")[0]
    return re.sub(r"\s+", " ", name).strip()[:120]


def _as_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return " ".join(str(x) for x in v if x is not None)
    return str(v)


def normalise(m, statuses, consultant, company, now_iso):
    """-> (record or None, reason). reason in {'draft','no_id','bad_date'} when skipped."""
    if not isinstance(m, dict):
        return None, "no_id"
    mid = m.get("id")
    if mid is None or str(mid).strip() == "":
        return None, "no_id"
    mid = str(mid)
    labels = [str(x).upper() for x in (m.get("labels") or m.get("labelIds") or []) if x is not None]
    if "DRAFT" in labels:
        return None, "draft"
    d = parse_date(m.get("date"))
    if d is None:       # a deleted draft in the Trash never gets a date: it must not hold the sync
        return None, "draft" if "TRASH" in labels else "bad_date"
    subj = _as_str(m.get("subject"))
    parsed = parse_refs(subj)
    refs = [p["key"] for p in parsed]
    frm = _as_str(m.get("from"))
    fd, td = _domain(frm), _domain(_as_str(m.get("to")))
    rtype = parsed[0]["ref_type"] if parsed else ""
    reply = bool(re.match(r"^\s*(re|fw|fwd)\s*:", subj, re.I))
    snip = _as_str(m.get("snippet"))[:SNIPPET_MAX]
    if fd in consultant:
        if re.search(r"withdraw", subj + " " + snip, re.I):
            direction = "withdrawal"
        elif rtype in SUBMITTAL_TYPES:
            direction = "return"
        else:
            direction = "consultant_other"
    elif fd in company and td in consultant and not reply and is_withdrawal_subject(subj):
        direction = "withdrawal"            # our "Withdrawal of Submission ..." mail is a withdrawal, never a submission
    elif fd in company and td in consultant and not reply:
        direction = "submission"
    else:
        direction = "other"
    st = statuses.get(mid) if isinstance(statuses.get(mid), dict) else None
    for k in (st or {}):
        if k not in refs:
            refs.append(k)
    return {"message_id": mid, "thread_id": str(m.get("thread_id") or m.get("threadId") or ""),
            "date": d.isoformat(), "_dt": d, "subject": subj[:SUBJECT_MAX], "from_addr": _display_name(frm),
            "from_domain": fd, "to_domain": td, "refs": refs,
            "rev": next((p["rev"] for p in parsed if p["rev"]), None),
            "status": json.dumps(st) if st else None, "direction": direction, "snippet": snip,
            "imported_at": now_iso}, None


def upsert(con, r):
    con.execute(
        "insert into gmail(message_id, thread_id, date, subject, from_addr, from_domain, to_domain, refs, rev, "
        "status, direction, snippet, imported_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "on conflict(message_id) do update set thread_id=excluded.thread_id, date=excluded.date, "
        "subject=excluded.subject, from_addr=excluded.from_addr, from_domain=excluded.from_domain, "
        "to_domain=excluded.to_domain, refs=excluded.refs, rev=excluded.rev, "
        "status=coalesce(excluded.status, gmail.status), direction=excluded.direction, "
        "snippet=excluded.snippet, imported_at=excluded.imported_at",
        (r["message_id"], r["thread_id"], r["date"], r["subject"], r["from_addr"], r["from_domain"],
         r["to_domain"], json.dumps(r["refs"]), r["rev"], r["status"], r["direction"], r["snippet"],
         r["imported_at"]))


def _load_messages(path):
    """-> list of records from a page file (JSON list, or {"messages": [...]}); None if unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict):
        data = data.get("messages")
    return data if isinstance(data, list) else None


def expand_inputs(items):
    files = []
    for it in items:
        if os.path.isdir(it):
            files += sorted(glob.glob(os.path.join(it, "page_*.json")))
        else:
            files += sorted(glob.glob(it)) or [it]
    return files


def load_statuses(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def relabel_company_direction(con, consultant, company) -> int:
    """Mail from OUR domain is never a return (live, 16 Nov: our own submission of SD-STR-0085 was labelled 'return').
    Rows from a company domain labelled 'return' or 'consultant_other' get the direction normalise() gives a mail of
    ours: a withdrawal / submission when it goes to a consultant domain and is not a reply, else 'other'. Idempotent;
    returns how many rows changed (a number only)."""
    consultant = {d.lower() for d in consultant} - {d.lower() for d in company}
    company = {d.lower() for d in company}
    if not company:
        return 0
    marks = ",".join("?" * len(company))
    try:
        rows = con.execute(f"select message_id, direction, to_domain, subject from gmail where lower(from_domain) in "
                           f"({marks}) and direction in ('return', 'consultant_other')", tuple(sorted(company))).fetchall()
        fixed = []
        for mid, old, td, subj in rows:
            reply = bool(re.match(r"^\s*(re|fw|fwd)\s*:", subj or "", re.I))
            if (td or "").lower() in consultant and not reply:
                new = "withdrawal" if is_withdrawal_subject(subj or "") else "submission"
            else:
                new = "other"
            if new != old:
                fixed.append((new, mid))
        with con:
            con.executemany("update gmail set direction = ? where message_id = ?", fixed)
        return len(fixed)
    except Exception:
        return 0


BAD_DATE_GIVE_UP = 3


def bad_date_gate(con, n: int, now_iso: str) -> tuple[bool, int]:
    """(hold the cursor, messages given up). A run with messages that have no readable date skipped them, so it is NOT
    a complete check: gmail_last_sync must not be stamped and gmail_newest_date must not move. After BAD_DATE_GIVE_UP
    runs in a row with such messages the cursor moves on (a message that never gets a date cannot hold the sync
    forever) and the count is reported as given up, never silently dropped. A run with none resets the streak."""
    row = con.execute("select value from sync_cursor where name='bad_date_streak'").fetchone()
    try:
        streak = int(row[0]) if row else 0
    except (TypeError, ValueError):
        streak = 0
    if n <= 0:
        if streak:
            con.execute("insert or replace into sync_cursor values ('bad_date_streak', '0', ?)", (now_iso,))
        return False, 0
    streak += 1
    con.execute("insert or replace into sync_cursor values ('bad_date_streak', ?, ?)", (str(streak), now_iso))
    return (False, n) if streak > BAD_DATE_GIVE_UP else (True, 0)


def _clamp_now(d, now):
    """L-4: a mail dated in the future (a bad clock, a forged header) never becomes the cursor."""
    return min(d, now) if d is not None else d


def mark_checked(out) -> str:
    """A complete mail check that found nothing new still counts as a check: gmail_last_sync moves to now, and
    gmail_newest_date (the newest EMAIL) only moves up to the newest mail the index already holds. The fetch query is built
    from gmail_newest_date, never from gmail_last_sync, so this cannot make a later fetch skip mail. Never call it for a partial / failed fetch."""
    if not Path(out).is_file():                      # never create an index just to stamp a check
        return ""
    now_iso = _dt.datetime.now(DUBAI).isoformat(timespec="seconds")
    con = connect(out)
    try:
        with con:
            con.execute("insert or replace into sync_cursor values ('gmail_last_sync', ?, ?)", (now_iso, now_iso))
            # a held (partial) catch-up indexed mail without moving gmail_newest_date; the check that finally
            # completes brings it up to the newest mail the index holds, so the next fetch asks for hours, not days
            try:
                old = con.execute("select value from sync_cursor where name='gmail_newest_date'").fetchone()
                old_d = parse_date(old[0]) if old else None
                top = [parse_date(r[0]) for r in con.execute("select date from gmail order by date desc limit 30")]
                top = [_clamp_now(d, _dt.datetime.now(_dt.timezone.utc)) for d in top if d]
                if top and (old_d is None or max(top) > old_d):
                    con.execute("insert or replace into sync_cursor values ('gmail_newest_date', ?, ?)",
                                (max(top).isoformat(), now_iso))
            except Exception:
                pass
    finally:
        con.close()
    return now_iso


def run(files, out, statuses_path=None, consultant=(), company=(), text_codes=False, hold_cursor=False):
    """hold_cursor: a partial fetch (a gap in the pages): the mail is indexed, but neither gmail_newest_date nor
    gmail_last_sync moves, so the next fetch covers the same window again (upserts are idempotent)."""
    company = {d.lower() for d in company}
    consultant = {d.lower() for d in consultant} - company      # our own domain is never a consultant
    statuses = load_statuses(statuses_path)
    now_iso = _dt.datetime.now(DUBAI).isoformat(timespec="seconds")
    c = {"indexed": 0, "skipped": 0, "bad_date": 0, "drafts": 0, "no_id": 0, "duplicates": 0, "bad_files": 0,
         "with_refs": 0, "flagged": 0}
    recs, seen = [], set()
    for f in files:
        msgs = _load_messages(f)
        if msgs is None:
            c["bad_files"] += 1
            continue
        for m in msgs:
            r, why = normalise(m, statuses, consultant, company, now_iso)
            if r is None:
                c["skipped"] += 1
                c[{"draft": "drafts", "no_id": "no_id", "bad_date": "bad_date"}[why]] += 1
            elif r["message_id"] in seen:
                c["skipped"] += 1
                c["duplicates"] += 1
            else:
                seen.add(r["message_id"])
                recs.append(r)
    con = connect(out)
    try:
        with con:
            for r in recs:
                upsert(con, r)
        newest = max((r["_dt"] for r in recs), default=None)
        newest = _clamp_now(newest, _dt.datetime.now(_dt.timezone.utc))
        old = con.execute("select value from sync_cursor where name='gmail_newest_date'").fetchone()
        old_d = parse_date(old[0]) if old else None
        with con:
            gate_hold, given_up = bad_date_gate(con, c["bad_date"], now_iso)
            c["bad_date_hold"], c["bad_date_given_up"] = int(gate_hold), given_up
            hold_cursor = bool(hold_cursor or gate_hold)       # skipped (undated) mail: not a complete check
            if not hold_cursor:
                con.execute("insert or replace into sync_cursor values ('gmail_last_sync', ?, ?)", (now_iso, now_iso))
            if newest and (old_d is None or newest > old_d) and not hold_cursor:
                con.execute("insert or replace into sync_cursor values ('gmail_newest_date', ?, ?)",
                            (newest.isoformat(), now_iso))
        row = con.execute("select value from sync_cursor where name='gmail_newest_date'").fetchone()
        c["newest_date"] = row[0] if row else None
        c["indexed"] = len(recs)
        c["with_refs"] = sum(1 for r in recs if r["refs"])
        c["flagged"] = sum(1 for r in recs if is_injection(r["subject"]) or is_injection(r["snippet"]))
        c["total_in_index"] = con.execute("select count(*) from gmail").fetchone()[0]
        # keep the reference index / FTS current (zevbot.dc.indexdb; idempotent)
        from zevbot.dc.indexdb import migrate
        c["refs_added"] = migrate(con)["refs_added"]
        # the consultant's code where a return mail spells it out ("Code B", "Status: C"); never guessed, never over
        # a stored status (zevbot.dc.mailcode)
        from zevbot.dc.mailcode import backfill
        c["codes_from_text"] = backfill(con, text_codes)      # gmail.text_codes, off by default
    finally:
        con.close()
    return c


def _config_domains(path):
    try:
        g = json.loads(Path(path).read_text(encoding="utf-8-sig")).get("gmail") or {}
    except (OSError, ValueError, AttributeError):
        return [], []
    return list(g.get("consultant_domains") or []), list(g.get("company_domains") or [])


def domains_from_index(path):
    """Consultant / company domains already used by an existing index (returns from / submissions to the
    consultant), so a re-import without config keeps the same directions."""
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    except (sqlite3.Error, OSError, ValueError):
        return [], []
    try:
        cons = [r[0] for r in con.execute("select from_domain from gmail where direction in ('return', 'withdrawal') "
                                          "and from_domain != '' group by 1 having count(*) >= 5")]
        comp = [r[0] for r in con.execute("select from_domain from gmail where direction='submission' "
                                          "and from_domain != '' group by 1 having count(*) >= 5")]
        cons = [d for d in cons if d not in comp]       # the cause: 5 mislabelled rows made our domain a consultant
    except sqlite3.Error:
        return [], []
    finally:
        con.close()
    return cons, comp


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("inputs", nargs="+", help="folder of page_NN.json files, or JSON files")
    ap.add_argument("--statuses")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--consultant-domain", action="append", default=[])
    ap.add_argument("--company-domain", action="append", default=[])
    ap.add_argument("--config", default=str(ROOT / "config.local.json"))
    a = ap.parse_args(argv)
    cons, comp = a.consultant_domain, a.company_domain
    if not cons and not comp:
        cons, comp = _config_domains(a.config)
    if not cons and not comp:
        cons, comp = domains_from_index(a.out)
    try:
        from zevbot.config import load_config
        from zevbot.dc.mailcode import enabled
        text_codes = enabled(load_config(a.config))
    except (OSError, ValueError):
        text_codes = False
    c = run(expand_inputs(a.inputs), a.out, a.statuses, cons, comp, text_codes)
    print(json.dumps(c, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
