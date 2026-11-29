"""Local store of the DC "brain" (outside Git): guard cases, the last DC answer per sender, owner corrections and
their review queue, and where the self-audit writes audit.json.

Location: paths.brain_dir when configured, else a "brain" folder next to the Gmail index (../zevbot-state/brain in
the live setup); with neither, nothing is stored (the audit CLI then uses .sessions/brain). Everything here may hold company references: it never goes into the repo.
Every write is best effort: a failure is swallowed and never reaches an answer.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from zevbot.config import resolve_repo_path

SCHEMA = (
    "create table if not exists guard_cases(id integer primary key, ts real, sender text, query text, "
    "violations text, outcome text)",
    "create table if not exists last_answers(sender text primary key, ts real, query text, ref_key text, rev text, "
    "claim text)",
    "create table if not exists corrections(id integer primary key, ts real, sender text, text text, question text, "
    "ref_key text, rev text, claim text, status text default 'queued')",
)


def brain_dir(cfg: dict | None, default: Path | None = None) -> Path | None:
    """The brain folder, or `default` (None: nothing is stored) when neither brain_dir nor gmail_index is set."""
    paths = (cfg or {}).get("paths") or {}
    if paths.get("brain_dir"):
        return Path(resolve_repo_path(paths["brain_dir"]))
    if paths.get("gmail_index"):
        return Path(resolve_repo_path(paths["gmail_index"])).parent / "brain"
    return default


class BrainStore:
    def __init__(self, folder: Path | str | None, clock=time.time):
        self.dir = Path(folder) if folder else None
        self.clock = clock
        self._lock = threading.Lock()

    @property
    def db(self) -> Path | None:
        return self.dir / "brain.sqlite" if self.dir else None

    def _con(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db, timeout=5)
        for s in SCHEMA:
            con.execute(s)
        return con

    def _write(self, sql: str, args: tuple) -> bool:
        if not self.dir:
            return False
        try:
            with self._lock:
                con = self._con()
                try:
                    with con:
                        con.execute(sql, args)
                finally:
                    con.close()
            return True
        except Exception:
            return False

    def _read(self, sql: str, args: tuple = ()) -> list[tuple]:
        if not self.dir or not self.db.exists():
            return []
        try:
            con = sqlite3.connect(f"file:{self.db.as_posix()}?mode=ro", uri=True, timeout=5)
            try:
                return con.execute(sql, args).fetchall()
            finally:
                con.close()
        except Exception:
            return []

    # ---- guard ----
    def guard_case(self, sender: str, query: str, violations: list[dict], outcome: str) -> None:
        self._write("insert into guard_cases(ts, sender, query, violations, outcome) values (?,?,?,?,?)",
                    (self.clock(), sender or "", (query or "")[:300], json.dumps(violations, default=str)[:4000],
                     outcome))

    def guard_cases(self) -> list[dict]:
        return [{"ts": r[0], "sender": r[1], "query": r[2], "violations": json.loads(r[3] or "[]"), "outcome": r[4]}
                for r in self._read("select ts, sender, query, violations, outcome from guard_cases order by id")]

    # ---- the last DC answer per sender (for owner corrections) ----
    def last_answer(self, sender: str, query: str, ref_key: str, rev: str, claim: str) -> None:
        if not sender:
            return
        self._write("insert or replace into last_answers(sender, ts, query, ref_key, rev, claim) values (?,?,?,?,?,?)",
                    (sender, self.clock(), (query or "")[:300], ref_key or "", rev or "", (claim or "")[:600]))

    def clear_answer(self, sender: str) -> None:
        """Close the correction window (the owner moved on, or the correction was taken)."""
        if sender:
            self._write("delete from last_answers where sender = ?", (sender,))

    def recall_answer(self, sender: str, max_age_s: float) -> dict | None:
        rows = self._read("select ts, query, ref_key, rev, claim from last_answers where sender = ?", (sender or "",))
        if not rows or self.clock() - rows[0][0] > max_age_s:
            return None
        ts, query, key, rev, claim = rows[0]
        return {"ts": ts, "query": query, "ref_key": key, "rev": rev, "claim": claim}

    # ---- corrections ----
    def correction(self, sender: str, text: str, ans: dict) -> bool:
        ok = self._write("insert into corrections(ts, sender, text, question, ref_key, rev, claim) values (?,?,?,?,?,?,?)",
                         (self.clock(), sender, (text or "")[:600], ans.get("query", ""), ans.get("ref_key", ""),
                          ans.get("rev", ""), ans.get("claim", "")))
        if ok:
            try:
                with self._lock, open(self.dir / "review_queue.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": self.clock(), "question": ans.get("query", ""),
                                        "ref_key": ans.get("ref_key", ""), "rev": ans.get("rev", ""),
                                        "bot_claim": ans.get("claim", ""), "owner_said": (text or "")[:600],
                                        "status": "needs_review"}, ensure_ascii=False) + "\n")
            except Exception:
                pass
        return ok

    def corrections(self) -> list[dict]:
        cols = ("ts", "sender", "text", "question", "ref_key", "rev", "claim", "status")
        return [dict(zip(cols, r)) for r in self._read(f"select {', '.join(cols)} from corrections order by id")]
