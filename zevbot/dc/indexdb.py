"""Indexes and the MASTER LOGS mirror inside the Gmail index SQLite (zevbot-state/gmail_index.sqlite).

Idempotent migration (`migrate`), safe to run any number of times:
  * gmail(date), gmail(thread_id), gmail(direction, date) and a partial index on rows with a status;
  * gmail_refs(message_id, ref_key): one row per (mail, reference) parsed from gmail.refs, indexed by
    ref_key, so a reference lookup is an index seek instead of a LIKE scan over every mail;
  * gmail_fts (FTS5, external content = gmail): subject / refs / snippet, for free-text mail search;
  * sync_cursor 'dc_schema_version'.
MASTER LOGS mirror (`index_masterlogs`): the parsed workbook rows in `docs` (source 'master_logs'), the
workbook's path / mtime / size / row count in `sources`, and `docs_fts` (ref_key, title, body) rebuilt from
`docs`. The bot's hot path keeps reading the workbook through zevbot.dc.masterlogs (its own cache, keyed by
mtime + size); the mirror is a queryable, always-current index for search, the panel and the bench.

Reference parser version: `reparse_refs` re-reads every subject with zevbot.dc.refs when sync_cursor 'refs_parser' is
older than REFS_PARSER (the "-AA-BB-0046-00" -> "SD-MEC-00" keys of the old parser are dropped, "-CodeC" names read),
once. Attachment names add references too: gmail_att_refs(message_id, ref_key) is the durable list the backfill writes,
and gmail_refs.refs_src says where each row came from ('subject' | 'attachment').

Nothing here reads message bodies or prints mail text; callers print counts only.
"""
from __future__ import annotations

import datetime as _dt
import json
import sqlite3
from pathlib import Path

from zevbot import profile as P
from zevbot.dc.cutoff import DUBAI

SCHEMA_VERSION = 2
REFS_PARSER = "3"            # 1 = first parser; 2 = revision after the number; 3 = number anchored (-0005-031, -Rev-01, known type first)
MASTER_SOURCE = "master_logs"


def has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("select 1 from sqlite_master where name=?", (name,)).fetchone() is not None


def fts5_available(con: sqlite3.Connection) -> bool:
    try:
        con.execute("create virtual table if not exists temp._fts5_probe using fts5(x)")
        con.execute("drop table if exists temp._fts5_probe")
        return True
    except sqlite3.Error:
        return False


def _now() -> str:
    return _dt.datetime.now(DUBAI).isoformat(timespec="seconds")


def _keys(refs_json) -> list[str]:
    try:
        refs = json.loads(refs_json or "[]")
    except (TypeError, ValueError):
        return []
    return list(dict.fromkeys(str(r).upper() for r in refs if isinstance(r, str) and r.strip()))


def migrate(con: sqlite3.Connection) -> dict:
    """Create the indexes / tables above (if missing) and fill gmail_refs / gmail_fts for every mail.
    Returns counts. The gmail table must exist (created by scripts/gmail_import.py)."""
    out = {"refs_added": 0, "fts": False, "reparsed": {}, "att_returns": 0}
    with con:
        con.execute("create index if not exists gmail_date on gmail(date)")
        con.execute("create index if not exists gmail_thread on gmail(thread_id)")
        con.execute("create index if not exists gmail_dir_date on gmail(direction, date)")
        con.execute("create index if not exists gmail_has_status on gmail(date) where status is not null")
        con.execute("create table if not exists gmail_refs(message_id text not null, ref_key text not null, "
                    "refs_src text default 'subject', primary key(message_id, ref_key)) without rowid")
        if "refs_src" not in {r[1] for r in con.execute("pragma table_info(gmail_refs)")}:
            con.execute("alter table gmail_refs add column refs_src text default 'subject'")
        con.execute("create table if not exists gmail_att_refs(message_id text not null, ref_key text not null, "
                    "primary key(message_id, ref_key)) without rowid")
        con.execute("create index if not exists gmail_refs_key on gmail_refs(ref_key)")
        con.execute("create table if not exists sync_cursor(name text primary key, value text, updated_at text)")
    out["reparsed"] = reparse_refs(con)
    out["att_returns"] = relabel_attachment_returns(con)
    out["refs_added"] = refresh_refs(con)
    if fts5_available(con):
        with con:
            con.execute("create virtual table if not exists gmail_fts using fts5(subject, refs, snippet, "
                        "content='gmail', content_rowid='rowid')")
            con.execute("insert into gmail_fts(gmail_fts) values('rebuild')")
        out["fts"] = True
    with con:
        con.execute("insert into sync_cursor(name, value, updated_at) values('dc_schema_version', ?, ?) "
                    "on conflict(name) do update set value=excluded.value, updated_at=excluded.updated_at",
                    (str(SCHEMA_VERSION), _now()))
    return out


def reparse_refs(con: sqlite3.Connection, force: bool = False) -> dict:
    """Re-read every subject with the current parser, once per REFS_PARSER version (sync_cursor 'refs_parser').
    A mail's stored keys lose exactly the keys the OLD parser made from its subject and the new one does not
    ("-AA-BB-0046-00" was read as the reference SD-MEC-00); every other stored key (a status key, an attachment key)
    stays, and the keys the new parser reads are added. gmail.rev follows the new reading of a changed row. Counts only:
    {'checked', 'rows_changed', 'keys_dropped' (distinct malformed keys), 'keys_added'}."""
    from zevbot.dc.refs import parse_refs
    if not force:
        r = con.execute("select value from sync_cursor where name='refs_parser'").fetchone()
        if r and r[0] == REFS_PARSER:
            return {}
    rows = con.execute("select message_id, subject, refs, rev from gmail").fetchall()
    changed = added = 0
    dropped: set = set()
    with con:
        for mid, subject, refs, rev in rows:
            new_p, old_p = parse_refs(subject or ""), parse_refs(subject or "", legacy=True)
            new_keys, old_keys = [p["key"] for p in new_p], {p["key"] for p in old_p}
            stored = _keys(refs)
            bad = old_keys - set(new_keys)
            keep = [k for k in stored if k not in new_keys and k not in bad]
            want = list(dict.fromkeys(new_keys + keep))
            if want == stored:
                continue
            changed += 1
            added += len(set(want) - set(stored))
            dropped |= bad & set(stored)
            new_rev = next((p["rev"] for p in new_p if p["rev"]), None)
            con.execute("update gmail set refs=?, rev=? where message_id=?",
                        (json.dumps(want), new_rev if (new_rev or rev in (None, "")) else rev, mid))
        con.execute("insert into sync_cursor(name, value, updated_at) values('refs_parser', ?, ?) "
                    "on conflict(name) do update set value=excluded.value, updated_at=excluded.updated_at",
                    (REFS_PARSER, _now()))
    return {"checked": len(rows), "rows_changed": changed, "keys_dropped": len(dropped), "keys_added": added}


RETURN_TYPES = P.get_strs("doctypes.return")      # = scripts/gmail_import.SUBMITTAL_TYPES


def relabel_attachment_returns(con: sqlite3.Connection, consultant=None) -> int:
    """A mail from a consultant domain whose subject names no reference (direction 'consultant_other') but whose attachment
    names carry a submittal reference (gmail_att_refs) is a return mail: the same rule the importer applies to a subject
    reference. A withdrawal stays one. Idempotent (the importer resets the label on a re-import, migrate puts it back).
    -> rows relabelled."""
    if not has_table(con, "gmail_att_refs"):
        return 0
    like = " or ".join("a.ref_key like ?" for _ in RETURN_TYPES)
    cur = con.execute(
        "update gmail set direction='return' where direction='consultant_other' and message_id in ("
        f"select a.message_id from gmail_att_refs a where {like})", tuple(f"{t}-%" for t in RETURN_TYPES))
    con.commit()
    return cur.rowcount


def refresh_refs(con: sqlite3.Connection) -> int:
    """Make gmail_refs equal what the mails and their attachment names say: the keys in gmail.refs (refs_src 'subject')
    and the keys in gmail_att_refs (refs_src 'attachment' unless the subject names the key too), which are also written
    into gmail.refs. A row that is wrong is rewritten, a malformed one removed. -> rows added (negative: removed)."""
    from zevbot.dc.refs import parse_refs
    before = con.execute("select count(*) from gmail_refs").fetchone()[0]
    att: dict = {}
    for mid, k in con.execute("select message_id, ref_key from gmail_att_refs"):
        att.setdefault(mid, []).append(k.upper())
    have: dict = {}
    for mid, k, src in con.execute("select message_id, ref_key, coalesce(refs_src, 'subject') from gmail_refs"):
        have.setdefault(mid, {})[k] = src
    rows = con.execute("select message_id, subject, refs from gmail where (refs is not null and refs != '[]') "
                       "or message_id in (select message_id from gmail_att_refs)").fetchall()
    seen = set()
    with con:
        for mid, subject, refs in rows:
            seen.add(mid)
            keys = _keys(refs)
            extra = [k for k in att.get(mid, []) if k not in keys]
            subj = {p["key"] for p in parse_refs(subject or "")} if mid in att else set()
            want = {k: ("attachment" if (k in att.get(mid, []) and k not in subj) else "subject") for k in keys + extra}
            if extra:                                   # the attachment keys are part of the mail's references too
                con.execute("update gmail set refs=? where message_id=?", (json.dumps(keys + extra), mid))
            if want == have.get(mid, {}):
                continue
            con.execute("delete from gmail_refs where message_id=?", (mid,))
            con.executemany("insert or ignore into gmail_refs(message_id, ref_key, refs_src) values(?, ?, ?)",
                            [(mid, k, v) for k, v in sorted(want.items())])
        stale = [(m,) for m in have if m not in seen]    # a mail whose references are all gone
        con.executemany("delete from gmail_refs where message_id=?", stale)
    return con.execute("select count(*) from gmail_refs").fetchone()[0] - before


# ---------------------------------------------------------------- MASTER LOGS mirror
def ensure_docs_schema(con: sqlite3.Connection) -> bool:
    """docs / sources / docs_fts as created by scripts/gmail_import.py (created here when missing)."""
    with con:
        con.execute("create table if not exists docs(id integer primary key, source text, src_path text, "
                    "ref text, ref_key text, ref_type text, discipline text, title text, rev text, rev_num integer, "
                    "sent_date text, return_date text, status text, status_text text, is_latest integer default 0, "
                    "sheet text, row integer, origin text, body text, extra text)")
        con.execute("create index if not exists docs_key on docs(src_path, ref_key)")
        con.execute("create index if not exists docs_refkey on docs(ref_key, is_latest)")
        con.execute("create table if not exists sources(path text primary key, kind text, mtime real, size integer, "
                    "indexed_at text, checked_at real, rows integer)")
    if not has_table(con, "docs_fts") and fts5_available(con):
        with con:
            con.execute("create virtual table docs_fts using fts5(ref_key, title, body, content='docs', "
                        "content_rowid='id')")
    return has_table(con, "docs_fts")


def _parser_kind() -> str:
    from zevbot.dc.masterlogs import _COLS_ID, CACHE_VERSION
    return f"{MASTER_SOURCE}@{CACHE_VERSION}/{_COLS_ID}"          # new column rules rebuild the mirror too


def source_stamp(con: sqlite3.Connection, path) -> tuple | None:
    """(mtime, size, rows) of the mirrored workbook; None when absent or built by an older parser."""
    r = con.execute("select mtime, size, rows, kind from sources where path=?", (str(path),)).fetchone()
    return (r[0], r[1], r[2]) if r and r[3] == _parser_kind() else None


def index_masterlogs(con: sqlite3.Connection, path, rows: list[dict], mtime: float, size: int, now=None) -> dict:
    """Replace the mirror of one workbook with `rows` (zevbot.dc.masterlogs.parse_masterlogs output)."""
    from zevbot.dc.codes import plain_status
    fts = ensure_docs_schema(con)
    src = str(path)
    with con:
        con.execute("delete from docs where source=? and src_path=?", (MASTER_SOURCE, src))
        con.executemany(
            "insert into docs(source, src_path, ref, ref_key, ref_type, discipline, title, rev, rev_num, sent_date, "
            "return_date, status, status_text, is_latest, sheet, row, origin, body, extra) "
            "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(MASTER_SOURCE, src, r.get("ref"), r.get("ref_key"), r.get("ref_type"), r.get("discipline"), r.get("title"),
              r.get("rev"), r.get("rev_num"), r.get("sent"), r.get("returned"), r.get("status_raw"),
              plain_status(r.get("status_raw"), r.get("ref_type") or ""), 1 if r.get("is_latest") else 0,
              r.get("sheet"), r.get("row"), "masterlogs", "", json.dumps(
                  {"consultant_received": r.get("consultant_received")}, ensure_ascii=False))
             for r in rows])
        con.execute("insert into sources(path, kind, mtime, size, indexed_at, checked_at, rows) values(?,?,?,?,?,?,?) "
                    "on conflict(path) do update set kind=excluded.kind, mtime=excluded.mtime, size=excluded.size, "
                    "indexed_at=excluded.indexed_at, checked_at=excluded.checked_at, rows=excluded.rows",
                    (src, _parser_kind(), float(mtime), int(size), _now(), float(now or 0), len(rows)))
        if fts:
            con.execute("insert into docs_fts(docs_fts) values('rebuild')")
    return {"docs": len(rows), "latest": sum(1 for r in rows if r.get("is_latest")), "fts": fts}


def mark_checked(con: sqlite3.Connection, path, now: float) -> None:
    with con:
        con.execute("update sources set checked_at=? where path=?", (float(now), str(path)))


def counts(con: sqlite3.Connection) -> dict:
    c = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
    out = {"gmail": c("select count(*) from gmail"), "newest_mail": c("select max(date) from gmail")}
    for t in ("gmail_refs", "docs", "sources"):
        out[t] = c(f"select count(*) from {t}") if has_table(con, t) else None
    out["indexes"] = sorted(r[0] for r in con.execute(
        "select name from sqlite_master where type='index' and name not like 'sqlite_%'"))
    out["fts"] = sorted(t for t in ("gmail_fts", "docs_fts") if has_table(con, t))
    return out


def open_rw(path) -> sqlite3.Connection:
    con = sqlite3.connect(str(Path(path)), timeout=10)
    con.execute("pragma busy_timeout=10000")
    return con
