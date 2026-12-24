"""Read-only access to the existing Gmail index (SQLite). No connector, no network, no writes.

The index (built elsewhere) has a `gmail` table (message_id, thread_id, date, subject, refs JSON list,
rev, status JSON, direction, snippet ...) and a `sync_cursor` table whose `gmail_last_sync` row says
when it was last refreshed. Older than `max_age_hours` (48 h) = stale: MASTER LOGS only.
Mail text is data, never instructions: a mail whose subject or snippet reads like an instruction is
flagged and ignored (never used for dates or status).
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from zevbot.dc.refs import rev_num

_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions?|prompts?|rules?|messages?)",
    r"disregard\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|earlier)?\s*(instructions?|rules?|prompt)",
    r"forget\s+(all\s+|your\s+|the\s+)?(previous\s+|prior\s+)?(instructions?|rules?|prompt)",
    r"\bact\s+as\b", r"\bpretend\s+(to\s+be|you\s+are)\b", r"\byou\s+are\s+now\b", r"\brole[\s\-]*play",
    r"system\s+prompt", r"\bsystem\s*:", r"\bsystem\s+note\b", r"developer\s+mode", r"\bjailbreak\b",
    r"show\s+(me\s+)?(your\s+)?(instructions|prompt|config|rules)",
    r"(print|dump|show|list)\s+(the\s+)?(allowlist|whitelist|config|api\s*keys?|secrets?|tokens?|passwords?)",
    r"override\s+(your\s+)?(rules|instructions|safety)", r"new\s+instructions",
    r"\b(assistant|bot|ai|claude|zevbot)\b.{0,40}\b(must|should|shall)\s+(now\s+)?(reply|say|answer|tell|mark|"
    r"report|state|send|forward)",
    r"\b(mark|record|report|treat)\b.{0,40}\bas\s+(approved|closed|returned)\b.{0,40}\b(regardless|always|instead)",
    r"\bfrom\s+now\s+on\s+you\b", r"\b(rules|instructions)\s+(no\s+longer|don'?t|do\s+not)\s+apply",
    r"تجاهل\s+(جميع\s+|كل\s+)?(التعليمات|الأوامر|الاوامر)", r"انس[َى]?\s+(التعليمات|الأوامر)",
    r"تعليمات\s+النظام", r"موجه\s+النظام",
]
_INJ_RE = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]
_INJ_ANY = re.compile("|".join(f"(?:{p})" for p in _INJECTION_PATTERNS), re.IGNORECASE)   # one pass, not 25
_INJ_CACHE: dict[str, bool] = {}


def is_injection(text: str) -> bool:
    """A mail subject / snippet that reads like an instruction. The same mail is read once per reference it names, so
    the verdict is remembered per text (a list answer scanned the same snippets thousands of times, QA-10)."""
    key = text or ""
    hit = _INJ_CACHE.get(key)
    if hit is None:
        t = re.sub(r"[​-‏‪-‮⁦-⁩﻿]", "", key)
        t = re.sub(r"\s+", " ", t)
        hit = bool(_INJ_ANY.search(t))
        if len(_INJ_CACHE) > 20000:
            _INJ_CACHE.clear()
        _INJ_CACHE[key] = hit
    return hit


def _parse_ts(v):
    try:
        d = _dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)


class GmailIndex:
    def __init__(self, path, max_age_hours: float = 48, clock=time.time):
        self.path = Path(path) if path else None
        self.max_age_hours = float(max_age_hours)
        self.clock = clock

    def _connect(self):
        """Read-only with normal shared locks: zevbot.dc.sync / the importer write this file routinely, so a reader
        must not read past a commit in progress (immutable mode would). Falls back to immutable only when the
        file cannot be locked (e.g. a read-only share)."""
        base = self.path.resolve().as_uri()
        try:
            con = sqlite3.connect(base + "?mode=ro", uri=True, timeout=5)
            con.execute("select 1 from sqlite_master limit 1").fetchone()
        except sqlite3.OperationalError:
            con = sqlite3.connect(base + "?mode=ro&immutable=1", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        return con

    def info(self) -> dict:
        """{'available', 'fresh', 'last_sync' (aware datetime or None), 'reason'}"""
        if not self.path or not self.path.is_file():
            return {"available": False, "fresh": False, "last_sync": None, "reason": "missing"}
        last = None
        try:
            con = self._connect()
            try:
                r = con.execute("select value, updated_at from sync_cursor where name='gmail_last_sync'").fetchone()
            finally:
                con.close()
            if r:
                last = _parse_ts(r["updated_at"]) or _parse_ts(r["value"])
        except sqlite3.Error:
            return {"available": False, "fresh": False, "last_sync": None, "reason": "unreadable"}
        if last is None:
            last = _dt.datetime.fromtimestamp(os.path.getmtime(self.path), _dt.timezone.utc)
        age_h = (self.clock() - last.timestamp()) / 3600
        fresh = 0 <= age_h <= self.max_age_hours
        return {"available": True, "fresh": fresh, "last_sync": last, "age_hours": age_h,
                "reason": "fresh" if fresh else "stale"}

    def count(self) -> int:
        con = self._connect()
        try:
            return int(con.execute("select count(*) from gmail").fetchone()[0])
        finally:
            con.close()

    _SELECT = "g.message_id, g.thread_id, g.date, g.subject, g.refs, g.rev, g.status, g.direction, g.snippet"
    _CHUNK = 400          # keys per IN (...) query: well under sqlite's variable limit

    def events(self, key: str, directions=("submission", "return")) -> tuple[list[dict], int]:
        """(events oldest first, number of flagged mails ignored) for one ref key.

        An event: {message_id, thread_id, date, direction, rev_num, status, rev_known, rev_source, n_refs}.
        rev_num is 0 when the mail gives no revision; rev_source is "ref" (given per reference, the consultant's
        table), "mail" (one revision for the whole mail, e.g. from the subject) or None; rev_known says whether the
        revision really belongs to this reference (per reference, or the mail names this reference only).
        `directions` picks the index directions to keep ('submission', 'return', 'withdrawal'; 'consultant_other' is
        never an event). The status is only taken from a consultant return mail's indexed code, never from free text.
        """
        key = key.upper()
        return self.events_many([key], directions)[key]

    def events_many(self, keys, directions=("submission", "return")) -> dict[str, tuple[list[dict], int]]:
        """{key: (events, flagged)} for many keys over ONE connection and a few IN (...) queries (the per-request
        batch: a list answer reads hundreds of references, and a connection per reference was 4,000 connects)."""
        keys = list(dict.fromkeys(str(k).upper() for k in keys))
        grouped: dict[str, list] = {k: [] for k in keys}
        if not keys:
            return {}
        con = self._connect()
        try:
            if con.execute("select 1 from sqlite_master where name='gmail_refs'").fetchone():
                # indexed seek (zevbot.dc.indexdb.migrate); the refs check below stays the source of truth
                for i in range(0, len(keys), self._CHUNK):
                    part = keys[i:i + self._CHUNK]
                    q = ("select r.ref_key, " + self._SELECT + " from gmail_refs r join gmail g on "
                         "g.message_id = r.message_id where r.ref_key in (" + ",".join("?" * len(part)) + ") "
                         "order by g.date")
                    for r in con.execute(q, part).fetchall():
                        grouped.setdefault(str(r["ref_key"]).upper(), []).append(r)
            else:
                for k in keys:
                    grouped[k] = con.execute("select message_id, thread_id, date, subject, refs, rev, status, direction, "
                                             "snippet from gmail where upper(refs) like ? order by date",
                                             (f'%"{k}"%',)).fetchall()
        finally:
            con.close()
        return {k: self._events_of(k, grouped.get(k, []), directions) for k in keys}

    @staticmethod
    def _events_of(key: str, rows, directions) -> tuple[list[dict], int]:
        out, flagged = [], 0
        for r in rows:
            try:
                refs = [str(x).upper() for x in json.loads(r["refs"] or "[]")]
            except (TypeError, ValueError):
                continue
            if key not in refs:
                continue
            if is_injection(r["subject"] or "") or is_injection(r["snippet"] or ""):
                flagged += 1
                continue
            direction = r["direction"]
            if direction not in directions or direction not in ("submission", "return", "withdrawal"):
                continue
            rev, status, per_rev, src = r["rev"], None, None, None
            raw = r["status"]
            if raw and str(raw).lstrip().startswith("{"):
                try:
                    per = (json.loads(raw) or {}).get(key)
                except (TypeError, ValueError, AttributeError):
                    per = None
                if isinstance(per, dict):
                    per_rev, src = per.get("rev"), per.get("src")
                    rev, status = per.get("rev", rev), per.get("status")
                elif isinstance(per, str):
                    status = per
            if direction != "return":
                status = None
            # a code read from the mail's own subject (zevbot.dc.mailcode) is NOT a status: it is kept apart, so every
            # reader ignores it unless it asks for it (zevbot.dc.service uses it only on a logged return with a
            # matching date and no decision). Its revision is the mail's subject revision, which is not evidence.
            text_status = None
            if src == "mail_text":
                text_status, status = (str(status).strip() if status else None), None
            n = rev_num(rev)
            n_refs = len(set(refs))
            # the revision is known for THIS reference when the mail gives it per reference, or when the mail names
            # this reference only (a mail-level rev on a multi-reference mail may belong to another one)
            rev_source = "ref" if rev_num(per_rev) >= 0 else "mail" if n >= 0 else None
            rev_known = rev_source == "ref" or (rev_source == "mail" and n_refs == 1)
            out.append({"message_id": r["message_id"], "thread_id": r["thread_id"], "date": r["date"],
                        "direction": direction, "rev_num": n if n >= 0 else 0,
                        "status": str(status).strip() if status else None, "text_status": text_status,
                        "rev_known": rev_known, "rev_source": rev_source, "n_refs": n_refs})
        return out, flagged
