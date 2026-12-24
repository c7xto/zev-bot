"""Durable inbox + job queue (SQLite, outside Git: inbox.db_path, default next to the pilot state db).

Every accepted event is written here BEFORE it is processed, so a crash or a power cut loses nothing:

  events      one row per accepted event (keyed hash of chat|message id, UNIQUE = never twice). The
              sender is stored only as the keyed hash; after a restart it is mapped back through the
              allow-list, so a sender removed from config is never answered. Message text is kept only
              until its job ends.
  jobs        queued -> running -> done | failed | expired. Album batching: media (and follow-up text)
              from one sender within media.album_window_s join ONE job with N attachments. Catch-up
              batching: messages received while the bot was down (text and media) from one sender whose
              send times are within jobs.catchup_batch_gap_s of each other join ONE job, so the model
              sees the whole request together. Jobs run oldest first, one at a time per sender.
  attachments metadata only (type, size, time, message id, sha256, caption as DATA, stored file path).
  captures    read-only group capture metadata (time, sender key, type, size, file).
  notices     rate limits for the 'on it' acknowledgement and the 'missed while down' line.
  downtime    intervals when the pilot was down or the stream was disconnected.
  meta        heartbeat, bridge message-store cursor.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from zevbot.config import resolve_repo_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (eid INTEGER PRIMARY KEY, msg_key TEXT NOT NULL UNIQUE, sender_key TEXT NOT NULL,
    chat_ref TEXT NOT NULL, kind TEXT NOT NULL, message_id TEXT NOT NULL, media_type TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '', ts REAL NOT NULL, accepted_at REAL NOT NULL, while_down INTEGER NOT NULL DEFAULT 0,
    job_id INTEGER, state TEXT NOT NULL DEFAULT 'pending');
CREATE INDEX IF NOT EXISTS events_job ON events(job_id);
CREATE TABLE IF NOT EXISTS jobs (jid INTEGER PRIMARY KEY, sender_key TEXT NOT NULL, kind TEXT NOT NULL,
    state TEXT NOT NULL, created_at REAL NOT NULL, ready_at REAL NOT NULL, batch_until REAL NOT NULL DEFAULT 0,
    first_ts REAL NOT NULL, started_at REAL, finished_at REAL, attempts INTEGER NOT NULL DEFAULT 0,
    acked INTEGER NOT NULL DEFAULT 0, has_media INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
    down_batch INTEGER NOT NULL DEFAULT 0, last_ts REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, ready_at);
CREATE TABLE IF NOT EXISTS attachments (id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, eid INTEGER NOT NULL,
    kind TEXT NOT NULL, ext TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, rel_path TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '', ts REAL NOT NULL, message_id TEXT NOT NULL, caption TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', UNIQUE(job_id, eid));
CREATE TABLE IF NOT EXISTS captures (id INTEGER PRIMARY KEY, ts REAL NOT NULL, group_key TEXT NOT NULL,
    sender_key TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL, rel_path TEXT NOT NULL,
    message_id TEXT NOT NULL UNIQUE, saved_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notices (k TEXT PRIMARY KEY, sent_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS downtime (start REAL NOT NULL, end REAL NOT NULL);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""
JOB_STATES = ("queued", "running", "done", "failed", "expired")
ACK_TEXT = "On it. This may take a few minutes."
ALBUM_LATE_JOIN_S = 10.0   # a photo still joins a queued (not started) album job whose batch closed this recently
_DIGITS_RX = re.compile(r"\d{6,}")


def masked_traceback() -> str:
    """The current exception's traceback for the log, last lines only, long digit runs (ids) masked."""
    import traceback
    lines = traceback.format_exc().strip().splitlines()[-8:]
    return _DIGITS_RX.sub("#", " | ".join(x.strip() for x in lines))


TOO_OLD_TEXT = ("Some messages you sent while I was offline were too old, so I skipped them. "
                "Please send again anything you still need.")
LATE_TEXT = "Sorry for the late reply, I was offline."
# the owner's card for a message the 600 s stale rule dropped (never silently)
STALE_CARD_TEXT = ("⚠️ *Old message not handled*\n{rows}\n\n_It reached me too late, so nothing was done with it. "
                   "Please check there. If it was just sent, check the date and time on the PC._")
# the one card for a message an internal error left without an answer
ERROR_TEXT = {"en": "⚠️ *Something went wrong*\n💬 *Note:* I may not have finished your last message.\n\n"
                    "_Please check before you send it again._",
              "ar": "⚠️ *حدث خطأ*\n💬 *ملاحظة:* ربما لم أكمل رسالتك الأخيرة.\n\n"
                    "_يرجى التحقق قبل إرسالها مرة أخرى._"}
# The code adds LATE_TEXT itself (once per sender per catch-up), so any offline apology the model writes is
# removed from its reply: a sentence with an apology word AND a lateness word (English or Arabic).
_APOLOGY_RE = re.compile(r"\b(sorry|apolog\w*|pardon)\b|عذر|آسف|اسف|أعتذر|اعتذر|نعتذر", re.I)
_LATENESS_RE = re.compile(r"\b(late|later|delay\w*|offline|wait\w*|slow)\b|تأخ|تاخ|متأخر|غير متصل", re.I)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?؟])\s+")


def strip_late_apology(reply: str | None) -> str:
    """Drop sentences that apologise for being late/offline; every other sentence stays as written."""
    if not reply:
        return reply or ""
    out = []
    for line in reply.split("\n"):
        kept = [s for s in _SENTENCE_SPLIT.split(line) if not (_APOLOGY_RE.search(s) and _LATENESS_RE.search(s))]
        if kept or not line.strip():
            out.append(" ".join(kept))
    return "\n".join(out).strip()


@dataclass(frozen=True)
class JobSettings:
    timeout_s: float = 90.0
    attachment_timeout_s: float = 300.0
    timeout_grace_s: float = 30.0
    ack_after_s: float = 20.0
    ack_media_after_s: float = 20.0   # jobs with attachments: the same wait; 0 = 'on it' up front (the old rule)
    ack_min_interval_s: float = 120.0
    max_concurrency: int = 2
    missed_hard_limit_s: float = 14 * 86400.0
    too_old_notice_interval_s: float = 86400.0
    catchup_s: float = 15 * 60.0
    catchup_batch_gap_s: float = 300.0
    catchup_settle_s: float = 10.0
    album_text_close_s: float = 3.0     # a text after photos completes the request: the album closes this soon
    late_reply_after_s: float = 3600.0
    gap_scan_interval_s: float = 60.0
    gap_scan_limit: int = 500
    heartbeat_s: float = 30.0
    poll_s: float = 0.5
    approver_roles: frozenset = frozenset({"approver"})
    max_files_per_reply: int = 3


def _num(d: dict, k: str, default: float, lo: float = 0.0) -> float:
    try:
        return max(lo, float(d.get(k, default)))
    except (TypeError, ValueError):
        return default


def job_settings(cfg: dict) -> JobSettings:
    j = cfg.get("jobs") if isinstance(cfg.get("jobs"), dict) else {}
    roles = j.get("approver_roles", ["approver"])
    roles = frozenset(str(r) for r in roles) if isinstance(roles, list) else frozenset({"approver"})
    return JobSettings(
        timeout_s=_num(j, "timeout_s", float(cfg.get("claude_timeout_s", 90)), 1),
        attachment_timeout_s=_num(j, "attachment_timeout_s", 300, 1),
        timeout_grace_s=_num(j, "timeout_grace_s", 30),
        ack_after_s=_num(j, "ack_after_s", 20),
        ack_media_after_s=_num(j, "ack_media_after_s", 20),
        ack_min_interval_s=_num(j, "ack_min_interval_s", 120),
        max_concurrency=int(_num(j, "max_concurrency", 2, 1)),
        missed_hard_limit_s=_num(j, "missed_hard_limit_days", 14) * 86400,
        too_old_notice_interval_s=_num(j, "too_old_notice_interval_hours", 24) * 3600,
        catchup_s=_num(j, "catchup_minutes", 15) * 60,
        catchup_batch_gap_s=_num(j, "catchup_batch_gap_s", 300),
        catchup_settle_s=_num(j, "catchup_settle_s", 10),
        album_text_close_s=_num(j, "album_text_close_s", 3),
        late_reply_after_s=_num(j, "late_reply_after_minutes", 60) * 60,
        gap_scan_interval_s=_num(j, "gap_scan_interval_s", 60, 1),
        gap_scan_limit=int(_num(j, "gap_scan_limit", 500, 1)),
        heartbeat_s=_num(j, "heartbeat_s", 30, 1),
        poll_s=_num(j, "poll_s", 0.5, 0.01),
        approver_roles=roles,
        max_files_per_reply=int(_num(j, "max_files_per_reply", 3)),
    )


def inbox_path(cfg: dict, default_dir: Path) -> Path:
    p = (cfg.get("inbox") or {}).get("db_path") if isinstance(cfg.get("inbox"), dict) else None
    return resolve_repo_path(p) if isinstance(p, str) and p.strip() else Path(default_dir) / "inbox.db"


def bridge_messages_db(cfg: dict) -> Path:
    p = (cfg.get("inbox") or {}).get("bridge_messages_db") if isinstance(cfg.get("inbox"), dict) else None
    if isinstance(p, str) and p.strip():
        return resolve_repo_path(p)
    return resolve_repo_path(cfg.get("bridge_data_dir", "bridge_data")) / "store" / "messages.db"


_JOB_COLS = ("jid", "sender_key", "kind", "state", "created_at", "ready_at", "batch_until", "first_ts",
             "started_at", "finished_at", "attempts", "acked", "has_media", "reason", "down_batch", "last_ts")
_EV_COLS = ("eid", "msg_key", "sender_key", "chat_ref", "kind", "message_id", "media_type", "text", "ts",
            "accepted_at", "while_down", "job_id", "state")


class JobStore:
    def __init__(self, path: Path | str, clock=time.time):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.clock = clock
        self._lock = threading.RLock()
        self.con = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=5)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)

    def close(self) -> None:
        self.con.close()

    def __del__(self):  # a store owned by a Pilot that was never closed (tests, one-shot tools)
        try:
            self.con.close()
        except Exception:
            pass

    def _tx(self):
        return _Tx(self)

    # ---------- events ----------
    def add_event(self, msg_key: str, sender_key: str, chat_ref: str, kind: str, message_id: str, media_type: str,
                  text: str, ts: float, while_down: bool = False) -> int | None:
        """Persist one accepted event. None if this message was already persisted (never twice)."""
        with self._lock:
            cur = self.con.execute(
                "INSERT OR IGNORE INTO events (msg_key, sender_key, chat_ref, kind, message_id, media_type, text, ts, "
                "accepted_at, while_down) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (msg_key, sender_key, chat_ref, kind, message_id, media_type or "", text or "", float(ts),
                 self.clock(), 1 if while_down else 0))
            return cur.lastrowid if cur.rowcount == 1 else None

    def mark_event(self, eid: int, state: str) -> None:
        with self._lock:
            self.con.execute("UPDATE events SET state=?, text='' WHERE eid=?", (state, eid))

    def drop_pending(self, msg_key: str) -> None:
        """An event whose intake failed half-way (its sender was told to send it again): never picked up at a restart."""
        with self._lock:
            self.con.execute("UPDATE events SET state='done', text='' WHERE msg_key=? AND state='pending'", (msg_key,))

    def assign(self, eid: int, window_s: float, catchup_gap_s: float = 300.0, settle_s: float = 10.0,
               text_close_s: float | None = None, text_opens_batch: bool = False, media_extend_s: float = 0.0,
               media_cap_s: float = 20.0) -> int:
        """Put the event into a job and return the job id.

        - received while down (text or media): joins the sender's queued catch-up job when its send time is
          within catchup_gap_s of that job's messages; the job becomes ready settle_s after the last join.
        - live media: joins an open album (batch_until in the future) or opens one for window_s.
        - live text: joins an open album, else its own job, ready now. Photos + a text are a complete request:
          with text_close_s set, the album then closes text_close_s later instead of at the end of the window.
        - media_extend_s: each photo that joins the open album keeps it open media_extend_s longer (a sliding
          window, capped at media_cap_s after the album opened), so a big album that trickles in stays ONE job.
        - text_opens_batch: a live text with no open album opens one for window_s itself (a gate pass material
          text sent just before the album photos: the photos join it instead of starting a second job).
        """
        now = self.clock()
        with self._tx():
            ev = self._event(eid)
            media = ev["kind"] == "media"
            jid = None
            if ev["kind"] in ("text", "media") and ev["while_down"]:
                row = self.con.execute(
                    "SELECT jid FROM jobs WHERE sender_key=? AND kind='chat' AND state='queued' AND down_batch=1 "
                    "AND ? BETWEEN first_ts - ? AND last_ts + ? ORDER BY jid LIMIT 1",
                    (ev["sender_key"], ev["ts"], catchup_gap_s, catchup_gap_s)).fetchone()
                if row:
                    jid = row[0]
                    self.con.execute("UPDATE jobs SET ready_at=MAX(ready_at, ?), has_media=MAX(has_media, ?) "
                                     "WHERE jid=?", (now + settle_s, 1 if media else 0, jid))
                else:
                    jid = self.con.execute(
                        "INSERT INTO jobs (sender_key, kind, state, created_at, ready_at, first_ts, last_ts, has_media, "
                        "down_batch) VALUES (?,?,?,?,?,?,?,?,1)",
                        (ev["sender_key"], "chat", "queued", now, now + settle_s, ev["ts"], ev["ts"],
                         1 if media else 0)).lastrowid
            elif ev["kind"] in ("text", "media"):
                # media also joins an album job whose batch closed moments ago but that has not started yet (a
                # text arriving mid-album closes the batch at once; the rest of the album must not start a new job)
                since = now - ALBUM_LATE_JOIN_S if media else now
                row = self.con.execute(
                    "SELECT jid FROM jobs WHERE sender_key=? AND kind='chat' AND state='queued' AND batch_until > ? "
                    "AND (? = 0 OR created_at + ? > ?) ORDER BY jid LIMIT 1",
                    (ev["sender_key"], since, 1 if (media and media_extend_s > 0) else 0, media_cap_s, now)).fetchone()
                if row:
                    jid = row[0]
                    if media:
                        self.con.execute("UPDATE jobs SET has_media=1 WHERE jid=?", (jid,))
                        if media_extend_s > 0:
                            until = now + media_extend_s
                            self.con.execute(
                                "UPDATE jobs SET batch_until=MIN(created_at + ?, MAX(batch_until, ?)), "
                                "ready_at=MIN(created_at + ?, MAX(ready_at, ?)) WHERE jid=?",
                                (media_cap_s, until, media_cap_s, until, jid))
                    elif text_close_s is not None:
                        close = now + max(0.0, text_close_s)
                        self.con.execute("UPDATE jobs SET batch_until=MIN(batch_until, ?), ready_at=MIN(ready_at, ?) "
                                         "WHERE jid=?", (close, close, jid))
            if jid is None:
                kind = "capture" if ev["kind"] == "capture" else "chat"
                opens = media or (text_opens_batch and ev["kind"] == "text" and not ev["while_down"])
                batch_until = now + window_s if (opens and window_s > 0) else 0.0
                ready = batch_until if batch_until else now
                jid = self.con.execute(
                    "INSERT INTO jobs (sender_key, kind, state, created_at, ready_at, batch_until, first_ts, last_ts, "
                    "has_media) VALUES (?,?,?,?,?,?,?,?,?)", (ev["sender_key"], kind, "queued", now, ready,
                                                             batch_until, ev["ts"], ev["ts"], 1 if media else 0)
                ).lastrowid
            self.con.execute("UPDATE events SET job_id=?, state='assigned' WHERE eid=?", (jid, eid))
            self.con.execute("UPDATE jobs SET first_ts=MIN(first_ts, ?), last_ts=MAX(last_ts, ?) WHERE jid=?",
                             (ev["ts"], ev["ts"], jid))
        return jid

    # Every statement holds self._lock (an RLock, so it nests inside _tx): the connection is shared by the stream
    # thread, the job workers and the worker tick, and unlocked reads raised InterfaceError / returned wrong rows.
    def _all(self, sql: str, params=()) -> list:
        with self._lock:
            return self.con.execute(sql, params).fetchall()

    def _one(self, sql: str, params=()):
        with self._lock:
            return self.con.execute(sql, params).fetchone()

    def _event(self, eid: int) -> dict:
        row = self._one(f"SELECT {', '.join(_EV_COLS)} FROM events WHERE eid=?", (eid,))
        return dict(zip(_EV_COLS, row))

    def job_events(self, jid: int) -> list[dict]:
        rows = self._all(f"SELECT {', '.join(_EV_COLS)} FROM events WHERE job_id=? ORDER BY ts, eid", (jid,))
        return [dict(zip(_EV_COLS, r)) for r in rows]

    # ---------- jobs ----------
    def job(self, jid: int) -> dict | None:
        row = self._one(f"SELECT {', '.join(_JOB_COLS)} FROM jobs WHERE jid=?", (jid,))
        return dict(zip(_JOB_COLS, row)) if row else None

    def jobs(self, state: str | None = None) -> list[dict]:
        q = f"SELECT {', '.join(_JOB_COLS)} FROM jobs" + (" WHERE state=?" if state else "") + " ORDER BY jid"
        return [dict(zip(_JOB_COLS, r)) for r in self._all(q, (state,) if state else ())]

    def counts(self) -> dict:
        out = {s: 0 for s in JOB_STATES}
        for st, n in self._all("SELECT state, COUNT(*) FROM jobs GROUP BY state"):
            out[st] = n
        return out

    def claim_next(self, cap: int) -> dict | None:
        """Atomically move the oldest ready job to running: one job at a time per sender, at most `cap`
        running jobs overall."""
        now = self.clock()
        with self._tx():
            running = self.con.execute("SELECT COUNT(*) FROM jobs WHERE state='running'").fetchone()[0]
            if running >= cap:
                return None
            row = self.con.execute(
                "SELECT jid FROM jobs j WHERE state='queued' AND ready_at <= ? AND NOT EXISTS "
                "(SELECT 1 FROM jobs r WHERE r.sender_key=j.sender_key AND r.state='running') "
                "ORDER BY first_ts, jid LIMIT 1", (now,)).fetchone()
            if not row:
                return None
            self.con.execute("UPDATE jobs SET state='running', started_at=?, attempts=attempts+1 WHERE jid=?",
                             (now, row[0]))
        return self.job(row[0])

    def finish(self, jid: int, state: str, reason: str = "") -> None:
        if state not in JOB_STATES or state in ("queued", "running"):
            raise ValueError("bad terminal state")
        with self._tx():
            self.con.execute("UPDATE jobs SET state=?, reason=?, finished_at=? WHERE jid=?",
                             (state, reason, self.clock(), jid))
            self.con.execute("UPDATE events SET state='done', text='' WHERE job_id=?", (jid,))

    def requeue(self, jid: int, reason: str = "") -> None:
        with self._lock:
            self.con.execute("UPDATE jobs SET state='queued', reason=? WHERE jid=? AND state='running'", (reason, jid))

    def set_acked(self, jid: int) -> bool:
        """True exactly once per job."""
        with self._lock:
            return self.con.execute("UPDATE jobs SET acked=1 WHERE jid=? AND acked=0", (jid,)).rowcount == 1

    def recover(self, hard_limit_s: float, max_attempts: int = 2) -> list[str]:
        """Startup: jobs left running by a crash are re-queued (or failed after max_attempts); every queued
        job is kept and processed (oldest first) unless its oldest message is past the hard limit
        (jobs.missed_hard_limit_days). Returns the sender keys whose jobs expired that way (each gets ONE
        short 'too old, skipped' note from the caller, rate limited)."""
        now = self.clock()
        with self._tx():
            self.con.execute("UPDATE jobs SET state='failed', reason='interrupted_repeatedly', finished_at=? "
                             "WHERE state='running' AND attempts >= ?", (now, max_attempts))
            self.con.execute("UPDATE jobs SET state='queued', reason='requeued_after_restart' WHERE state='running'")
            rows = self.con.execute("SELECT jid, sender_key, kind FROM jobs WHERE state='queued' AND first_ts < ?",
                                    (now - hard_limit_s,)).fetchall()
            for jid, _key, _kind in rows:
                self.con.execute("UPDATE jobs SET state='expired', reason='past_hard_limit', finished_at=? "
                                 "WHERE jid=?", (now, jid))
                self.con.execute("UPDATE events SET state='done', text='' WHERE job_id=?", (jid,))
            # events persisted but never assigned (crash between the two writes)
            orphans = [r[0] for r in self.con.execute("SELECT eid FROM events WHERE state='pending'").fetchall()]
        for eid in orphans:
            ev = self._event(eid)
            if ev["kind"] == "approver":
                continue  # approver events are handled inline by the interceptor, never by a job
            self.assign(eid, 0.0)
        return sorted({k for _j, k, kind in rows if kind == "chat"})

    # ---------- attachments / captures ----------
    def add_attachment(self, jid: int, eid: int, kind: str, status: str, ts: float, message_id: str,
                       caption: str = "", ext: str = "", size: int = 0, rel_path: str = "", sha256: str = "",
                       reason: str = "") -> None:
        with self._lock:
            self.con.execute(
                "INSERT OR REPLACE INTO attachments (job_id, eid, kind, ext, size, rel_path, sha256, ts, message_id, "
                "caption, status, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (jid, eid, kind, ext, size, rel_path, sha256, ts, message_id, caption, status, reason))

    def attachments(self, jid: int) -> list[dict]:
        cols = ("eid", "kind", "ext", "size", "rel_path", "sha256", "ts", "message_id", "caption", "status", "reason")
        rows = self._all(f"SELECT {', '.join(cols)} FROM attachments WHERE job_id=? ORDER BY ts, eid", (jid,))
        return [dict(zip(cols, r)) for r in rows]

    ATT_COLS = ("eid", "kind", "ext", "size", "rel_path", "sha256", "ts", "message_id", "caption", "status", "reason")

    def attachment_by_message(self, message_id: str) -> dict | None:
        """The saved attachment of one WhatsApp message id (a quoted PDF that was received earlier), or None."""
        row = self._one(f"SELECT {', '.join(self.ATT_COLS)} FROM attachments WHERE message_id=? AND status='saved' "
                        "ORDER BY ts DESC LIMIT 1", (str(message_id),))
        return dict(zip(self.ATT_COLS, row)) if row else None

    def recent_attachments(self, sender_key: str, ext: str, since: float, limit: int = 5) -> list[dict]:
        """This sender's newest saved attachments with this extension received at or after `since` (newest first)."""
        cols = ", ".join("a." + c for c in self.ATT_COLS)
        rows = self._all(f"SELECT {cols} FROM attachments a JOIN jobs j ON j.jid = a.job_id WHERE j.sender_key=? "
                         "AND a.status='saved' AND a.ext=? AND a.ts>=? ORDER BY a.ts DESC LIMIT ?",
                         (sender_key, ext, since, int(limit)))
        return [dict(zip(self.ATT_COLS, r)) for r in rows]

    def add_capture(self, ts: float, group_key: str, sender_key: str, kind: str, size: int, rel_path: str,
                    message_id: str) -> bool:
        with self._lock:
            return self.con.execute(
                "INSERT OR IGNORE INTO captures (ts, group_key, sender_key, kind, size, rel_path, message_id, saved_at) "
                "VALUES (?,?,?,?,?,?,?,?)", (ts, group_key, sender_key, kind, size, rel_path, message_id,
                                            self.clock())).rowcount == 1

    def captures(self) -> list[dict]:
        cols = ("ts", "group_key", "sender_key", "kind", "size", "rel_path", "message_id")
        return [dict(zip(cols, r)) for r in self._all(f"SELECT {', '.join(cols)} FROM captures ORDER BY id")]

    # ---------- notices (rate limits) ----------
    def notice_seen(self, key: str) -> bool:
        with self._lock:
            return self.con.execute("SELECT 1 FROM notices WHERE k=?", (key,)).fetchone() is not None

    def notice_allowed(self, key: str, interval_s: float) -> bool:
        """True (and records now) if no notice with this key was recorded in the last interval_s."""
        now = self.clock()
        with self._lock:
            cur = self.con.execute(
                "INSERT INTO notices (k, sent_at) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET sent_at=excluded.sent_at "
                "WHERE notices.sent_at <= ?", (key, now, now - interval_s))
            return cur.rowcount == 1

    # ---------- liveness / downtime / meta ----------
    def meta_get(self, k: str) -> str | None:
        row = self._one("SELECT v FROM meta WHERE k=?", (k,))
        return row[0] if row else None

    def meta_set(self, k: str, v) -> None:
        with self._lock:
            self.con.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                             (k, str(v)))

    def heartbeat(self) -> None:
        self.meta_set("last_alive", repr(float(self.clock())))

    def last_alive(self) -> float | None:
        v = self.meta_get("last_alive")
        return float(v) if v else None

    def add_downtime(self, start: float, end: float) -> None:
        if end > start:
            with self._lock:
                self.con.execute("INSERT INTO downtime (start, end) VALUES (?, ?)", (float(start), float(end)))

    def was_down(self, ts: float, margin_s: float = 0.0) -> bool:
        row = self._one("SELECT 1 FROM downtime WHERE ? BETWEEN start - ? AND end LIMIT 1",
                        (float(ts), float(margin_s)))
        return row is not None


class _Tx:
    def __init__(self, store: JobStore):
        self.s = store

    def __enter__(self):
        self.s._lock.acquire()
        self.s.con.execute("BEGIN IMMEDIATE")
        return self.s.con

    def __exit__(self, et, ev, tb):
        try:
            self.s.con.execute("ROLLBACK" if et else "COMMIT")
        finally:
            self.s._lock.release()
        return False


class JobWorker:
    """N worker threads (global concurrency cap); the store guarantees one running job per sender."""

    def __init__(self, store: JobStore, run_fn, settings: JobSettings, stop: threading.Event, log=None,
                 should_pause=None, on_tick=None):
        self.store, self.run_fn, self.s, self.stop = store, run_fn, settings, stop
        self.on_tick = on_tick          # optional non-blocking work, called every loop turn
        self.log = log or (lambda m: None)
        self.should_pause = should_pause or (lambda: False)
        self.threads: list[threading.Thread] = []

    def _loop(self) -> None:
        while not self.stop.is_set():
            if self.should_pause():
                self.stop.wait(self.s.poll_s)
                continue
            if self.on_tick is not None:
                try:
                    self.on_tick()
                except Exception as e:  # traceback with ids masked, never message content
                    self.log(f"jobs: tick error {type(e).__name__}: {masked_traceback()}")
            job = self.store.claim_next(self.s.max_concurrency)
            if job is None:
                self.stop.wait(self.s.poll_s)
                continue
            try:
                self.run_fn(job)
            except Exception as e:  # never kill the worker; traceback with ids masked
                self.log(f"jobs: job {job['jid']} error {type(e).__name__}: {masked_traceback()}")
                self.store.finish(job["jid"], "failed", f"error:{type(e).__name__}")

    def start(self) -> None:
        for i in range(self.s.max_concurrency):
            t = threading.Thread(target=self._loop, name=f"zevbot-job-{i}", daemon=True)
            t.start()
            self.threads.append(t)


# ---------------- model-requested file sends: a file id, never a path ----------------
FILE_ID_RE = re.compile(r"^[0-9a-f]{12}$")
FILE_DIRECTIVE_RE = re.compile(r"\[\[\s*send_file\s*:\s*([^\]]{0,300})\]\]", re.I)


def extract_file_requests(reply: str | None) -> tuple[str, list[str]]:
    """Strip [[send_file:<id>]] directives from the model's reply. The raw argument is returned as is and
    validated by JobFiles (a path or anything that is not a 12-hex id is refused there)."""
    if not reply:
        return reply or "", []
    ids = [m.strip() for m in FILE_DIRECTIVE_RE.findall(reply)]
    return FILE_DIRECTIVE_RE.sub("", reply).strip(), ids


class JobFiles:
    """Each job may only offer files from its own output folder: <out_dir>/<recipient key>/job-<id>/.

    The model sees (and can name) only opaque file ids; this class maps an id back to a file in that
    folder and hands it to the outbox as class 'reply', origin 'model'. No path from the model is ever
    used, and the recipient is always the job's verified sender."""

    def __init__(self, out_dir: Path | None, hid):
        self.out_dir = Path(out_dir) if out_dir else None
        self.hid = hid

    def job_dir(self, recipient: str, jid: int) -> Path | None:
        return self.out_dir / self.hid(recipient) / f"job-{int(jid)}" if self.out_dir else None

    def file_id(self, jid: int, name: str) -> str:
        return self.hid(f"job-file:{int(jid)}:{name}")[:12]

    def list_files(self, recipient: str, jid: int) -> dict[str, Path]:
        d = self.job_dir(recipient, jid)
        if d is None or not d.is_dir() or d.is_symlink():
            return {}
        out = {}
        for p in sorted(d.iterdir()):
            if p.is_file() and not p.is_symlink():
                out[self.file_id(jid, p.name)] = p
        return out

    def request_reply_file(self, outbox, recipient: str, jid: int, file_id, origin_ts: float,
                           origin: str = "model", caption: str = "") -> dict:
        """origin 'model' for ids named in a model reply, 'engine' for trusted code (gate pass hand-off).
        Both use the same idempotency key, so one file is sent once per job whoever asks."""
        if not isinstance(file_id, str) or not FILE_ID_RE.match(file_id):
            return {"status": "refused", "reason": "file_id_invalid"}
        path = self.list_files(recipient, jid).get(file_id)
        if path is None:
            return {"status": "refused", "reason": "file_id_unknown"}
        key = "file:" + self.hid(f"{int(jid)}|{file_id}")
        return outbox.enqueue_file(recipient, path, key, origin_ts, klass="reply",
                                   origin="engine" if origin == "engine" else "model",
                                   caption=caption if origin == "engine" else "")
