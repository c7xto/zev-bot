"""Durable pilot state in SQLite under .sessions/ (gitignored).

Tables:
  seen(chat_key, message_id)  every DM event is marked here BEFORE any Claude call (at-most-once),
                              so a restart or a stream reconnect never reprocesses a message.
  cursor(k, v)                last processed event timestamp (status / resume information).
  outbox(key, ...)            one row per idempotency key; status queued/deferred/sending/sent/failed/
                              unknown/blocked/expired/dry_run. 'sending' rows left by a crash become
                              'unknown' at startup (manual review, never resent). The recipient is kept as a
                              keyed hash (recipient_key) so a failed reply can get one 'may not have arrived'
                              note (mapped back through the allow-list).
  pending(key, ...)           the text of a reply that is queued, or held by pacing or a rate limit ('deferred'), so a
                              crash or restart does not lose it: the pilot resends it after the restart (Outbox.restore_pending)
                              or, when it is too old, gives the sender the 'may not have arrived' note. The row
                              is deleted in the same transaction that marks the send 'sending' (or settles it
                              otherwise), so a reply is never sent twice. A queued / 'deferred' row without a pending
                              text (an older version, or a file send) becomes 'failed' at startup.
Chat ids are stored as keyed hashes, recipients only masked.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import threading
import time
from pathlib import Path

from zevbot.config import SESSIONS

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (chat_key TEXT NOT NULL, message_id TEXT NOT NULL, seen_at REAL NOT NULL,
                                 PRIMARY KEY (chat_key, message_id));
CREATE TABLE IF NOT EXISTS cursor (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (key TEXT PRIMARY KEY, recipient_masked TEXT NOT NULL, status TEXT NOT NULL,
                                   reason TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
                                   attempted_at REAL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS outbox_attempted ON outbox(attempted_at);
CREATE TABLE IF NOT EXISTS pending (key TEXT PRIMARY KEY, recipient_key TEXT NOT NULL, text TEXT NOT NULL,
                                    origin_ts REAL NOT NULL, klass TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
"""
# columns added after the first release (old databases are migrated at startup)
OUTBOX_EXTRA = (("recipient_key", "TEXT NOT NULL DEFAULT ''"), ("klass", "TEXT NOT NULL DEFAULT ''"),
                ("notified", "INTEGER NOT NULL DEFAULT 0"))
FAILURE_NOTE_STATUSES = ("unknown", "failed")
# 'blocked' rows that also get the note: the reply was refused only because the bridge was down / disconnected
BRIDGE_DOWN_REASONS = ("bridge_connected:%", "no_bridge_client")
SEEN_KEEP_S = 7 * 24 * 3600


def local_key(sessions_dir: Path) -> bytes:
    """Random per-install key for hashing ids (phone numbers are too small a space for a plain hash)."""
    p = Path(sessions_dir) / ".idkey"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_bytes(os.urandom(32))
    return p.read_bytes()


def hash_id(key: bytes, value: str) -> str:
    return hmac.new(key, str(value).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


class StateStore:
    def __init__(self, path: Path | str | None = None, clock=time.time, recover: bool = True):
        """recover=False: a second process (the watchdog) shares the db while the pilot runs. It must not run the
        restart recovery below, which would mark the live pilot's in-flight and held sends as unknown / failed."""
        path = Path(path) if path else SESSIONS / "pilot_state.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.clock = clock
        self.key = local_key(path.parent)
        self._lock = threading.Lock()
        self.con = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=5)
        self.con.execute("PRAGMA secure_delete=ON")       # a deleted reply text is overwritten, not left in the file
        self.con.executescript(SCHEMA)
        have = {r[1] for r in self.con.execute("PRAGMA table_info(outbox)")}
        for col, decl in OUTBOX_EXTRA:
            if col not in have:
                self.con.execute(f"ALTER TABLE outbox ADD COLUMN {col} {decl}")
                if col == "notified":   # failures from before the upgrade never trigger a note
                    self.con.execute("UPDATE outbox SET notified=1")
        self.con.execute("CREATE INDEX IF NOT EXISTS outbox_recipient ON outbox(recipient_key, attempted_at)")
        if not self.con.execute("SELECT 1 FROM cursor WHERE k='migr_bridge_down_note'").fetchone():
            # bridge-down blocks get the note from this version on; older ones never do (no burst after upgrade)
            self.con.execute("UPDATE outbox SET notified=1 WHERE status='blocked' AND "
                             "(reason LIKE ? OR reason = ?)", BRIDGE_DOWN_REASONS)
            self.con.execute("INSERT OR IGNORE INTO cursor (k, v) VALUES ('migr_bridge_down_note', '1')")
        if not recover:
            return
        now = self.clock()
        # The watchdog's alerts (notice:watchdog:*) belong to that process, which may be draining one right now while
        # the pilot starts: the pilot's recovery never touches them (the watchdog settles its own rows).
        self.con.execute("UPDATE outbox SET status='unknown', reason='interrupted_during_send', updated_at=? "
                         "WHERE status='sending' AND key NOT LIKE 'notice:watchdog:%'", (now,))
        # queued when the process died, before the send began: from here it is a held reply like any other
        self.con.execute("UPDATE outbox SET status='deferred', reason='queued_at_restart', updated_at=? "
                         "WHERE status='queued' AND key NOT LIKE 'notice:watchdog:%'", (now,))
        # held by pacing / the rate limit when the process stopped: with its text saved it stays 'deferred' for
        # Outbox.restore_pending(); without it (older version, file send) the sender gets the failure note
        self.con.execute("UPDATE outbox SET status='failed', reason='deferred_lost_on_restart', updated_at=? "
                         "WHERE status='deferred' AND key NOT IN (SELECT key FROM pending) "
                         "AND key NOT LIKE 'notice:watchdog:%'", (now,))
        self.con.execute("DELETE FROM pending WHERE key NOT IN (SELECT key FROM outbox WHERE status='deferred')")
        self.con.execute("DELETE FROM seen WHERE seen_at < ?", (now - SEEN_KEEP_S,))

    def close(self) -> None:
        self.con.close()

    def _read(self, sql: str, params=()) -> "_Rows":
        """Reads hold the lock too: job workers, the stream thread and the outbox share one connection."""
        with self._lock:
            return _Rows(self.con.execute(sql, params).fetchall())

    def hid(self, value: str) -> str:
        return hash_id(self.key, value)

    # ---- inbound dedupe ----
    def mark_seen(self, chat_jid: str, message_id: str) -> bool:
        """True if this (chat, message id) is new. Marks it in the same statement."""
        with self._lock:
            cur = self.con.execute("INSERT OR IGNORE INTO seen (chat_key, message_id, seen_at) VALUES (?,?,?)",
                                   (self.hid(chat_jid), message_id, self.clock()))
            return cur.rowcount == 1

    def get_cursor(self) -> float | None:
        """Epoch seconds of the newest event processed so far (survives restarts)."""
        row = self._read("SELECT v FROM cursor WHERE k='last_event_ts'").fetchone()
        return float(row[0]) if row else None

    def set_cursor(self, ts_epoch: float) -> None:
        with self._lock:
            self.con.execute("INSERT INTO cursor (k, v) VALUES ('last_event_ts', ?) ON CONFLICT(k) DO UPDATE "
                             "SET v=excluded.v WHERE CAST(excluded.v AS REAL) > CAST(cursor.v AS REAL)",
                             (repr(float(ts_epoch)),))

    # ---- outbox ----
    def outbox_insert(self, key: str, recipient_masked: str, status: str, reason: str = "",
                      recipient_key: str = "", klass: str = "") -> bool:
        """klass: 'text:' / 'text:<class>' / 'file:<class>' (what kind of send this row is)."""
        now = self.clock()
        with self._lock:
            cur = self.con.execute(
                "INSERT OR IGNORE INTO outbox (key, recipient_masked, status, reason, created_at, updated_at, "
                "recipient_key, klass) VALUES (?,?,?,?,?,?,?,?)",
                (key, recipient_masked, status, reason, now, now, recipient_key, klass or reason))
            return cur.rowcount == 1

    def outbox_update(self, key: str, status: str, reason: str = "", attempted: bool = False) -> None:
        now = self.clock()
        with self._lock:
            if attempted:
                self.con.execute("UPDATE outbox SET status=?, reason=?, updated_at=?, attempted_at=? WHERE key=?",
                                 (status, reason, now, now, key))
            else:
                self.con.execute("UPDATE outbox SET status=?, reason=?, updated_at=? WHERE key=?",
                                 (status, reason, now, key))

    CLAIMABLE = ("queued", "deferred")

    def mark_sending(self, key: str) -> bool:
        """The commit point of a send, written BEFORE the network call: status 'sending' and the saved text gone,
        in one transaction. A compare-and-set: it wins only while the row is still queued / deferred, so of two
        processes holding the same item (pilot and watchdog share this db) exactly one sends; False = lost, do not
        send. After a crash the row is 'unknown' (never resent) and nothing is left to restore."""
        now = self.clock()
        with self._lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                cur = self.con.execute("UPDATE outbox SET status='sending', reason='', updated_at=?, attempted_at=? "
                                       "WHERE key=? AND status IN (?, ?)", (now, now, key, *self.CLAIMABLE))
                won = cur.rowcount == 1
                if won:
                    self.con.execute("DELETE FROM pending WHERE key=?", (key,))
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")
            return won

    def settle_if_held(self, key: str, status: str, reason: str) -> bool:
        """Settle a row only while it is still queued / deferred (nobody claimed it), and drop its saved text.
        Used by a process that gives up on an item it held (the watchdog's drain timeout)."""
        now = self.clock()
        with self._lock:
            cur = self.con.execute("UPDATE outbox SET status=?, reason=?, updated_at=? WHERE key=? AND status IN (?, ?)",
                                   (status, reason, now, key, *self.CLAIMABLE))
            self.con.execute("DELETE FROM pending WHERE key=?", (key,))
            return cur.rowcount == 1

    # ---- held replies (survive a restart) ----
    def pending_put(self, key: str, recipient_key: str, text: str, origin_ts: float, klass: str = "") -> None:
        with self._lock:
            self.con.execute("INSERT OR REPLACE INTO pending (key, recipient_key, text, origin_ts, klass, created_at) "
                             "VALUES (?,?,?,?,?,?)", (key, recipient_key, text, float(origin_ts), klass, self.clock()))

    def pending_drop(self, key: str) -> None:
        with self._lock:
            self.con.execute("DELETE FROM pending WHERE key=?", (key,))

    def pending_held(self) -> list[dict]:
        """Saved texts whose outbox row is still 'deferred' (oldest first): the only ones that may be resent."""
        rows = self._read("SELECT p.key, p.recipient_key, p.text, p.origin_ts, p.klass FROM pending p JOIN outbox o "
                          "ON o.key = p.key WHERE o.status='deferred' ORDER BY p.created_at, p.rowid").fetchall()
        return [dict(zip(("key", "recipient_key", "text", "origin_ts", "klass"), r)) for r in rows]

    def lost_file_steps(self) -> set[str]:
        """The steps (key without its last part) whose file send was lost in a restart: file sends are not saved."""
        rows = self._read("SELECT key FROM outbox WHERE status='failed' AND reason='deferred_lost_on_restart' "
                          "AND klass LIKE 'file:%'").fetchall()
        return {r[0].rsplit(":", 1)[0] for r in rows if r[0].count(":") > 1}

    def pending_count(self) -> int:
        return self._read("SELECT COUNT(*) FROM pending").fetchone()[0]

    def get_flag(self, name: str) -> str | None:
        row = self._read("SELECT v FROM cursor WHERE k=?", (name,)).fetchone()
        return row[0] if row else None

    def set_flag(self, name: str, value: str) -> None:
        with self._lock:
            self.con.execute("INSERT INTO cursor (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                             (name, value))

    def outbox_get(self, key: str) -> dict | None:
        row = self._read("SELECT key, recipient_masked, status, reason, created_at, attempted_at "
                               "FROM outbox WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        return dict(zip(("key", "recipient_masked", "status", "reason", "created_at", "attempted_at"), row))

    def attempts_since(self, since: float) -> int:
        return self._read("SELECT COUNT(*) FROM outbox WHERE attempted_at IS NOT NULL AND attempted_at >= ?",
                                (since,)).fetchone()[0]

    def recipient_last_attempt(self, recipient_key: str) -> float | None:
        row = self._read("SELECT MAX(attempted_at) FROM outbox WHERE recipient_key=?", (recipient_key,)).fetchone()
        return row[0] if row and row[0] is not None else None

    def answered_since(self, recipient_key: str, since: float) -> bool:
        """A message or a file was queued for this recipient at or after `since`. Not one: an 'on it', a progress card
        (ack: / ...:get), a notice, an error card."""
        return self._read("SELECT 1 FROM outbox WHERE recipient_key=? AND created_at>=? AND key NOT LIKE 'ack:%' AND "
                          "key NOT LIKE '%:get' AND key NOT LIKE 'notice:%' AND key NOT LIKE 'error:%' LIMIT 1",
                          (recipient_key, since)).fetchone() is not None

    def recipient_attempts_since(self, recipient_key: str, since: float) -> int:
        return self._read("SELECT COUNT(*) FROM outbox WHERE recipient_key=? AND attempted_at IS NOT NULL "
                                "AND attempted_at >= ?", (recipient_key, since)).fetchone()[0]

    def unnotified_failures(self) -> list[dict]:
        """Rows whose delivery failed or is uncertain and whose recipient was not told yet (oldest first)."""
        rows = self._read(
            "SELECT key, recipient_key, klass, status, reason, created_at FROM outbox WHERE notified=0 AND "
            f"(status IN ({','.join('?' * len(FAILURE_NOTE_STATUSES))}) OR "
            "(status='blocked' AND (reason LIKE ? OR reason = ?))) ORDER BY created_at",
            FAILURE_NOTE_STATUSES + BRIDGE_DOWN_REASONS).fetchall()
        return [dict(zip(("key", "recipient_key", "klass", "status", "reason", "created_at"), r)) for r in rows]

    def mark_notified(self, keys: list[str]) -> None:
        with self._lock:
            self.con.executemany("UPDATE outbox SET notified=1 WHERE key=?", [(k,) for k in keys])

    def by_status(self, status: str) -> list[dict]:
        rows = self._read("SELECT key, recipient_masked, status, reason, created_at FROM outbox "
                                "WHERE status=? ORDER BY created_at", (status,)).fetchall()
        return [dict(zip(("key", "recipient_masked", "status", "reason", "created_at"), r)) for r in rows]


class _Rows(list):
    """fetchall() result with the cursor methods the callers use."""

    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)
