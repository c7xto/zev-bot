"""Keep the Document Control data current. Incremental, idempotent, counts-only output.

    python -m zevbot.dc.sync                     indexes + MASTER LOGS re-index if the workbook changed
    python -m zevbot.dc.sync --pages DIR ...     also import mail fetched since the cursor (see below)
    python -m zevbot.dc.sync --cursor            print the Gmail query for the next fetch (after:YYYY/MM/DD)
    options: --config PATH  --force-masterlogs  --no-masterlogs

Steps:
  1. Mail (only with --pages): every *.json in the folders is either a gmail_import page (a list of
     {id, thread_id, date, subject, from, to, cc, labels, snippet}) or a raw Gmail connector response
     (search_threads {"threads": [...]}, get_thread {"id", "messages": [...]}) saved verbatim. Raw responses
     are converted to page records first. scripts/gmail_import.py then upserts by message id and moves the
     sync cursor. Mail is fetched by Claude with the Gmail connector (subscription, no paid API); this module
     never talks to Gmail itself. docs/DC_DATA.md has the scheduled prompt.
  2. Indexes (zevbot.dc.indexdb.migrate): gmail(date / thread / direction), gmail_refs, gmail_fts.
  3. MASTER LOGS: when the workbook's mtime or size differs from the `sources` row (or --force-masterlogs),
     it is byte-copied, parsed, mirrored into docs / docs_fts, and the bot's own cache (.sessions/dc_index.json)
     is rebuilt so the next lookup starts warm. The workbook is only read (a copy is parsed), so it may stay
     open in Excel; a locked or half-saved file is retried and otherwise left for the next run.
Output: one JSON line of counts (mail rows, newest mail date, refs, docs, timings). Never subjects, addresses
or snippets.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot.dc import indexdb
from zevbot.dc.cutoff import DUBAI

REPO = Path(__file__).resolve().parents[2]
SESSIONS = REPO / ".sessions"


# ---------------------------------------------------------------- connector responses -> page records
def _record(m: dict, thread_id: str | None) -> dict | None:
    if not isinstance(m, dict) or not m.get("id"):
        return None
    return {"id": m["id"], "thread_id": m.get("threadId") or m.get("thread_id") or thread_id,
            "date": m.get("date"), "subject": m.get("subject") or "", "from": m.get("sender") or m.get("from") or "",
            "to": m.get("toRecipients") or m.get("to") or [], "cc": m.get("ccRecipients") or m.get("cc") or [],
            "labels": m.get("labelIds") or m.get("labels") or [], "snippet": m.get("snippet") or ""}


def convert(data) -> tuple[list[dict], list[str]]:
    """(page records, ids of threads that were cut short and need a get_thread) for one JSON document."""
    if isinstance(data, list):                       # already a gmail_import page
        return [r for r in data if isinstance(r, dict)], []
    if not isinstance(data, dict):
        return [], []
    if isinstance(data.get("threads"), list):        # search_threads
        recs, short = [], []
        for t in data["threads"]:
            ms = t.get("messages") or []
            if int(t.get("messageCount") or len(ms)) > len(ms):
                short.append(t.get("id"))
            recs += [r for r in (_record(m, t.get("id")) for m in ms) if r]
        return recs, short
    if isinstance(data.get("messages"), list):       # get_thread (or a {"messages": [...]} wrapper)
        return [r for r in (_record(m, data.get("id")) for m in data["messages"]) if r], []
    return [], []


def recognised_pages(folders: list[Path]) -> int:
    """How many readable files are a search_threads / get_thread shape (what collect() would read as a page)."""
    n = 0
    for folder in folders:
        for f in (sorted(folder.glob("*.json")) if folder.is_dir() else [folder]):
            if f.name.startswith("_"):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            # the connector's real "zero matching items" is {} (dc_gmail_fetch result_class): a page, search_* only
            if isinstance(d, dict) and (isinstance(d.get("threads"), list) or isinstance(d.get("messages"), list)
                                        or (d == {} and f.name.startswith("search_"))):
                n += 1
    return n


def collect(folders: list[Path]) -> tuple[list[dict], list[str], int]:
    recs, short, bad = {}, set(), 0
    full = set()
    for folder in folders:
        files = sorted(folder.glob("*.json")) if folder.is_dir() else [folder]
        for f in files:
            if f.name.startswith("_"):
                continue
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                bad += 1
                continue
            rs, sh = convert(data)
            if isinstance(data, dict) and isinstance(data.get("messages"), list) and data.get("id"):
                full.add(data["id"])
            short |= {s for s in sh if s}
            for r in rs:
                recs[r["id"]] = r
    return list(recs.values()), sorted(short - full), bad


# ---------------------------------------------------------------- steps
def mail_domains(cfg: dict, index_path: Path) -> tuple[list, list]:
    """(consultant domains, company domains): gmail.* config, else what the index already shows. Our own domains
    (transmittals.our_senders, default: the profile's our-sender domains, and every gmail.company_domains) are company domains
    whatever else says so, and never consultant domains."""
    sys.path.insert(0, str(REPO))
    from scripts import gmail_import as GI
    g = cfg.get("gmail") if isinstance(cfg.get("gmail"), dict) else {}
    cons, comp = list(g.get("consultant_domains") or []), list(g.get("company_domains") or [])
    if not cons and not comp:
        cons, comp = GI.domains_from_index(index_path)
    try:
        from zevbot import transmittals as TX
        comp += [d for d in TX.our_senders(cfg) if "@" not in d]
    except Exception:
        pass
    comp = sorted({str(d).lower() for d in comp})
    return [d for d in dict.fromkeys(str(x).lower() for x in cons) if d not in comp], comp


def import_mail(folders: list[Path], index_path: Path, cfg: dict, hold_cursor: bool = False) -> dict:
    sys.path.insert(0, str(REPO))
    from scripts import gmail_import as GI
    recs, short, bad = collect(folders)
    out = {"fetched_messages": len(recs), "threads_still_short": len(short), "bad_files": bad}
    if not recs:
        # a complete fetch with zero new messages is still a successful check (owner, 24 Nov: Sync said "No new
        # messages" yet the answers kept the 19 Nov note). Partial (hold) or unreadable pages never move it.
        if not hold_cursor and not bad and Path(index_path).is_file() and recognised_pages(folders):
            GI.mark_checked(str(index_path))
            out["checked_empty"] = True
        return out
    cons, comp = mail_domains(cfg, index_path)
    with tempfile.TemporaryDirectory(prefix="dc_sync_") as td:
        page = Path(td) / "page_01.json"
        page.write_text(json.dumps(sorted(recs, key=lambda r: str(r.get("date") or ""))), encoding="utf-8")
        from zevbot.dc.mailcode import enabled
        c = GI.run([page], str(index_path), None, cons, comp, enabled(cfg), hold_cursor=hold_cursor)
    out.update({k: c.get(k) for k in ("indexed", "skipped", "bad_date", "with_refs", "flagged", "refs_added",
                                       "codes_from_text", "bad_date_hold", "bad_date_given_up")})
    out["cursor_held"] = bool(hold_cursor or c.get("bad_date_hold"))
    return out


def write_health(con, path: Path, rows: list[dict], health: Path, now: float) -> None:
    """masterlogs_health.json for the watchdog (sheet names and counts only). Called BEFORE the mirror is replaced:
    without an earlier file, the mirror is the previous sync."""
    from zevbot.dc.masterlogs import date_drops, dated_counts, missing_columns
    try:
        base = json.loads(health.read_text(encoding="utf-8"))["base"]
    except (OSError, ValueError, KeyError, TypeError):
        base = {s: [a, b] for s, a, b in con.execute(
            "select sheet, sum(coalesce(sent_date, '') <> ''), sum(coalesce(return_date, '') <> '') from docs "
            "where source = ? and src_path = ? group by sheet", (indexdb.MASTER_SOURCE, str(path)))}
    dropped, base = date_drops(base, dated_counts(rows), now)
    no_sent, no_return = missing_columns(rows)
    try:
        tmp = health.with_suffix(".tmp")
        tmp.write_text(json.dumps({"no_sent": no_sent, "no_return": no_return, "dropped": dropped, "base": base}),
                       encoding="utf-8")
        os.replace(tmp, health)
    except OSError:
        pass


def sync_masterlogs(con, path: Path | None, force: bool = False, tries: int = 3, now=None,
                    health: Path | None = None) -> dict:
    from zevbot.dc.masterlogs import MasterLogs, undated_sheets
    if not path:
        return {"masterlogs": "not_configured"}
    if not path.is_file():
        return {"masterlogs": "missing"}
    now = now if now is not None else time.time()
    indexdb.ensure_docs_schema(con)
    last_err = ""
    for i in range(max(1, tries)):
        try:
            st = os.stat(path)
            old = indexdb.source_stamp(con, path)
            if not force and old and abs(old[0] - st.st_mtime) < 1e-6 and old[1] == st.st_size:
                indexdb.mark_checked(con, path, now)
                return {"masterlogs": "unchanged", "docs": old[2]}
            t0 = time.perf_counter()
            ml = MasterLogs(path, 0, tmp_dir=None, cache_path=SESSIONS / "dc_index.json")
            rows = ml.rows()
            st2 = os.stat(path)
            if (st2.st_mtime_ns, st2.st_size) != (st.st_mtime_ns, st.st_size):
                raise OSError("workbook changed while it was read")   # still being saved: try again
            if health is not None:
                write_health(con, path, rows, health, now)
            res = indexdb.index_masterlogs(con, path, rows, st.st_mtime, st.st_size, now)
            res.update(masterlogs="reindexed", undated_sheets=len(undated_sheets(rows)), parse_ms=round((time.perf_counter() - t0) * 1000))
            return res
        except Exception as e:   # locked / half-saved / unreadable: keep the previous mirror
            last_err = type(e).__name__
            time.sleep(min(2.0, 0.5 * (i + 1)))
    return {"masterlogs": "unreadable", "error": last_err}


_WITHDRAW_SUBJ = re.compile(r"\bwithdrawal\s+of\b|\bwithdraw(?:ing)?\s+(?:of\s+)?(?:the\s+|our\s+)?"
                            r"(?:[\w-]+\s+){0,3}?(?:submissions?|submittals?)\b", re.I)
_NOT_WITHDRAW = re.compile(r"re-?submi|supersed|\bafter\s+(?:the\s+)?withdraw|\bfollowing\s+(?:the\s+)?withdraw", re.I)


def is_withdrawal_subject(subject: str) -> bool:
    """Our mail WITHDRAWS a submission: "Withdrawal of Submission ...", "Withdraw the material submittal ...". Never a
    resubmission ("... after withdrawal", "supersedes withdrawn Rev 01") or a passing word ("(Rev 01 withdrawn)")."""
    s = subject or ""
    return bool(_WITHDRAW_SUBJ.search(s)) and not _NOT_WITHDRAW.search(s)


def fix_withdrawal_direction(con) -> int:
    """Mail direction: a mail indexed as a "submission" whose subject withdraws one is a withdrawal
    (is_withdrawal_subject). Idempotent; returns how many rows changed (counts only)."""
    try:
        rows = con.execute("select message_id, subject from gmail where direction = 'submission' "
                           "and lower(coalesce(subject, '')) like '%withdraw%'").fetchall()
        ids = [(m,) for m, s in rows if is_withdrawal_subject(s)]
        with con:
            con.executemany("update gmail set direction = 'withdrawal' where message_id = ?", ids)
        return len(ids)
    except Exception:
        return 0


MARGIN_H = 6   # overlap of the epoch query: late-arriving mail and clock skew; upserts by id make it harmless


def cursor_query(index_path: Path, epoch: bool = False) -> dict:
    """The Gmail query for the next fetch. Default: one day of overlap (after:YYYY/MM/DD, day-granular). epoch=True:
    after:<unix seconds> of the newest indexed mail minus MARGIN_H hours: Gmail takes seconds there too (checked
    14 Nov 2026: a strict subset of the day query), so a routine 4-hourly fetch pages hours of mail, not days.
    Upserts are idempotent either way."""
    import sqlite3
    con = sqlite3.connect(Path(index_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        r = con.execute("select value from sync_cursor where name='gmail_newest_date'").fetchone()
    finally:
        con.close()
    newest = _dt.datetime.fromisoformat(r[0].replace("Z", "+00:00")) if r and r[0] else None
    if newest is None:
        return {"query": "", "newest_mail": None}
    if epoch:
        return {"query": f"after:{int(newest.timestamp() - MARGIN_H * 3600)}", "newest_mail": newest.isoformat()}
    day = (newest.astimezone(DUBAI) - _dt.timedelta(days=1)).strftime("%Y/%m/%d")
    return {"query": f"after:{day}", "newest_mail": newest.isoformat()}


def run(cfg: dict, pages: list[Path] | None = None, masterlogs: bool = True, force: bool = False,
        hold_cursor: bool = False) -> dict:
    from zevbot.config import resolve_repo_path
    paths = cfg.get("paths") or {}
    gi = paths.get("gmail_index")
    if not gi:
        return {"error": "paths.gmail_index not configured"}
    index_path = Path(resolve_repo_path(gi))
    t0 = time.perf_counter()
    out = {}
    if pages:
        out.update(import_mail(pages, index_path, cfg, hold_cursor))
    if not index_path.is_file():
        out["error"] = "gmail index missing"
        return out
    con = indexdb.open_rw(index_path)
    try:
        if not indexdb.has_table(con, "gmail"):
            out["error"] = "gmail table missing"
            return out
        m = indexdb.migrate(con)
        out["refs_added_by_migrate"] = m["refs_added"]
        out["withdrawals_fixed"] = fix_withdrawal_direction(con)
        sys.path.insert(0, str(REPO))
        from scripts import gmail_import as GI
        cons, comp = mail_domains(cfg, index_path)
        out["company_direction_fixed"] = GI.relabel_company_direction(con, cons, comp)   # a number only
        if masterlogs:
            ml = paths.get("master_logs")
            out.update(sync_masterlogs(con, Path(resolve_repo_path(ml)) if ml else None, force,
                                       health=index_path.parent / "masterlogs_health.json"))
        c = indexdb.counts(con)
        out.update(mail_rows=c["gmail"], newest_mail=c["newest_mail"], gmail_refs=c["gmail_refs"], docs=c["docs"],
                   fts=c["fts"])
        r = con.execute("select value from sync_cursor where name='gmail_last_sync'").fetchone()
        out["mail_checked_at"] = r[0] if r else None
    finally:
        con.close()
    out["seconds"] = round(time.perf_counter() - t0, 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.dc.sync")
    ap.add_argument("--pages", nargs="*", default=None, help="folders / files of fetched mail (see module doc)")
    ap.add_argument("--config", default=None)
    ap.add_argument("--cursor", action="store_true")
    ap.add_argument("--hold-cursor", action="store_true", help="a partial fetch: index the pages, move no cursor")
    ap.add_argument("--force-masterlogs", action="store_true")
    ap.add_argument("--no-masterlogs", action="store_true")
    a = ap.parse_args(argv)
    from zevbot.config import load_config, resolve_repo_path
    cfg = load_config(a.config) if a.config else load_config()
    if a.cursor:
        gi = (cfg.get("paths") or {}).get("gmail_index")
        print(json.dumps(cursor_query(Path(resolve_repo_path(gi))) if gi else {"error": "no gmail_index"}))
        return 0
    res = run(cfg, [Path(p) for p in a.pages] if a.pages else None, not a.no_masterlogs, a.force_masterlogs,
              a.hold_cursor)
    print(json.dumps(res, default=str))
    try:  # the brain page snapshot (counts only, outside Git); never blocks the sync
        from zevbot.brain.snapshot import snapshot_quietly
        snapshot_quietly(cfg)
    except Exception:
        pass
    return 1 if res.get("error") or res.get("masterlogs") == "unreadable" else 0


if __name__ == "__main__":
    raise SystemExit(main())
