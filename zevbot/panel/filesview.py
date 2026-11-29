"""Files page of the panel: a read-only view of the file index (zevbot-state/fileindex/files.sqlite).

The store is opened per call, read-only (mode=ro URI), with a short timeout, and closed again: the panel never holds it.
What leaves this module: counts and times, and file names / folder names RELATIVE to a root (passed through
vault.redact). Never a full UNC path, a mail address, a phone number or a personal name; any row whose name, folder,
root or locator contains "Accounts" is dropped. A missing or unreadable store gives a friendly empty state, not an error.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from zevbot import fileindex as FI

TIMEOUT_S = 3.0
LOOKUP_MAX_ROWS = 200
REF_MAX_CHARS = 40
RECENT_DEFAULT = 15
RECENT_MAX = 50
RATE_MAX = 20                 # lookups per session ...
RATE_WINDOW_S = 60.0          # ... per this many seconds
_NOT_ACC = "lower(f.locator) NOT LIKE '%accounts%' AND lower(COALESCE(f.name,'')) NOT LIKE '%accounts%'"


class RateLimited(Exception):
    pass


class BadRef(ValueError):
    pass


def acc(*parts) -> bool:
    return any("accounts" in str(p or "").lower() for p in parts)


def _clean(text) -> str:
    return FI.safe_name(str(text or ""))


def _rel(row) -> str:
    return _clean(row["dir_rel"] or "")


def _iso(ts) -> str | None:
    if ts is None:
        return None
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class FilesView:
    def __init__(self, cfg_loader, clock=time.time):
        self._cfg = cfg_loader
        self.clock = clock
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    # ---------- the store ----------
    def _settings(self) -> dict | None:
        try:
            return FI.settings(self._cfg())
        except Exception:
            return None

    def _open(self):
        s = self._settings()
        db = s and s.get("db")
        if not db or not Path(db).is_file():
            return None, s
        try:
            con = sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True, timeout=TIMEOUT_S)
            con.row_factory = sqlite3.Row
            con.execute(f"PRAGMA busy_timeout={int(TIMEOUT_S * 1000)}")
            return con, s
        except sqlite3.Error:
            return None, s

    # ---------- rate limit ----------
    def allow(self, who: str) -> None:
        now = self.clock()
        with self._lock:
            q = [t for t in self._hits.get(who, []) if now - t < RATE_WINDOW_S]
            if len(q) >= RATE_MAX:
                self._hits[who] = q
                raise RateLimited("Too many look-ups in a minute. Wait a moment and try again.")
            q.append(now)
            self._hits[who] = q
            if len(self._hits) > 200:                       # a bounded table
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < RATE_WINDOW_S}

    # ---------- health + recent ----------
    def overview(self, n: int = RECENT_DEFAULT) -> dict:
        n = max(1, min(int(n), RECENT_MAX))
        con, _s = self._open()
        if con is None:
            return {"exists": False}
        try:
            return {"exists": True, "health": self._health(con), "recent": self._recent(con, n)}
        except sqlite3.Error:
            return {"exists": True, "readable": False}
        finally:
            con.close()

    def _health(self, con) -> dict:
        one = lambda sql, *a: con.execute(sql, a).fetchone()[0]       # noqa: E731
        hs = {r[0]: r[1] for r in con.execute(
            "SELECT f.hash_state, COUNT(*) FROM files f WHERE f.present=1 AND f.source='server' AND " + _NOT_ACC +
            " GROUP BY f.hash_state")}
        roots = con.execute("SELECT label, online, last_full_at FROM roots WHERE active=1 AND kind='server'").fetchall()
        roots = [r for r in roots if not acc(r["label"])]
        fulls = [r["last_full_at"] for r in roots]
        meta = {r[0]: r[1] for r in con.execute("SELECT name, value FROM meta")}

        def fnum(k):
            try:
                return float(meta[k])
            except (KeyError, TypeError, ValueError):
                return None
        downloaded = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(f.size),0) FROM files f WHERE f.source='gmail' AND f.present=1 AND "
            "f.hash_state='done' AND " + _NOT_ACC).fetchone()
        errors = [("Hashing failed (retried at the next run)", one(
                       "SELECT COUNT(*) FROM files f WHERE f.present=1 AND f.hash_state='error' AND " + _NOT_ACC)),
                  ("Folders that could not be listed", one(
                       "SELECT COUNT(*) FROM dirs d JOIN roots r ON r.id=d.root_id WHERE d.present=1 AND d.err>0 "
                       "AND r.active=1")),
                  ("Server shares offline", sum(1 for r in roots if not r["online"])),
                  ("Files marked changed or missing since the last listing", one(
                       "SELECT COUNT(*) FROM files f WHERE f.present=1 AND f.flags LIKE '%stale%' AND " + _NOT_ACC))]
        return {
            "server_files": sum(hs.values()),
            "hashed": hs.get("done", 0), "pending": hs.get("pending", 0),
            "last_full_at": None if not roots or any(f is None for f in fulls) else min(fulls),
            "last_restat_at": fnum("last_restat_at"), "last_crawl_at": fnum("last_crawl_at"),
            "roots_total": len(roots), "roots_online": sum(1 for r in roots if r["online"]),
            "mail_rows": one("SELECT COUNT(*) FROM files f WHERE f.source='gmail' AND f.present=1 AND " + _NOT_ACC),
            "downloaded": downloaded[0], "downloaded_bytes": int(downloaded[1]),
            "errors": [{"label": l, "count": c} for l, c in errors if c][:3],
            "now": self.clock()}

    def _recent(self, con, n: int) -> list[dict]:
        rows = con.execute(
            "SELECT f.*, d.rel AS dir_rel FROM files f LEFT JOIN dirs d ON d.id=f.dir_id LEFT JOIN roots r ON r.id=f.root_id "
            "WHERE f.present=1 AND f.first_seen IS NOT NULL AND (r.id IS NULL OR r.active=1) AND " + _NOT_ACC +
            " ORDER BY f.first_seen DESC, f.id DESC LIMIT ?", (n * 3,)).fetchall()
        out = []
        for r in rows:
            if acc(r["dir_rel"], r["name"]):
                continue
            out.append({"name": _clean(r["name_safe"] or r["name"]), "folder": _rel(r) if r["source"] == "server" else "",
                        "source": "mail" if r["source"] == "gmail" else "server", "kind": r["kind"] or "other",
                        "ref": r["ref_key"] or "", "rev": r["rev"], "seen": _iso(r["first_seen"]),
                        "seen_at": r["first_seen"]})
            if len(out) >= n:
                break
        return out

    # ---------- lookup ----------
    def lookup(self, ref: str) -> dict:
        text = str(ref or "").strip()
        if not text or len(text) > REF_MAX_CHARS:
            raise BadRef("Type a reference such as SD-MEC-0046.")
        t = FI._ref_tuple(text)
        if t is None:
            raise BadRef("That does not look like a reference. Try SD-MEC-0046.")
        label = f"{t[0]}-{t[1]}-{t[2]:04d}"
        con, s = self._open()
        if con is None:
            return {"exists": False, "ref": label}
        store = s.get("store_dir") if s else None
        try:
            rows = con.execute(
                FI._HIT_SQL + "WHERE f.ref_type=? AND f.disc=? AND f.num=? AND f.present=1 AND (r.id IS NULL OR r.active=1) "
                "AND " + _NOT_ACC + " ORDER BY COALESCE(f.rev,-1) DESC, f.kind, f.conf DESC, f.mtime DESC LIMIT ?",
                (t[0], t[1], t[2], LOOKUP_MAX_ROWS + 1)).fetchall()
        except sqlite3.Error:
            return {"exists": True, "readable": False, "ref": label}
        finally:
            con.close()
        truncated = len(rows) > LOOKUP_MAX_ROWS
        groups: dict = {}
        for r in rows[:LOOKUP_MAX_ROWS]:
            if acc(r["dir_rel"], r["name"], r["root_label"], r["root_path"]):
                continue
            h = FI._hit(r)
            local = None
            if h.source == "gmail":
                try:
                    cp = FI.local_copy(h, store)
                    local = bool(cp and cp.is_file())
                except OSError:
                    local = False
            groups.setdefault(r["rev"], []).append({
                "name": _clean(r["name_safe"] or r["name"]), "folder": _rel(r) if h.source == "server" else "",
                "kind": h.kind, "code": h.code or "", "source": "mail" if h.source == "gmail" else "server",
                "state": "stale" if "stale" in (r["flags"] or "") else "present", "pages": h.pages,
                "local_copy": local})
        ordered = sorted(groups.items(), key=lambda kv: (kv[0] is None, -(kv[0] or 0)))
        return {"exists": True, "ref": label, "count": sum(len(v) for v in groups.values()), "truncated": truncated,
                "groups": [{"rev": k, "rows": v} for k, v in ordered]}
