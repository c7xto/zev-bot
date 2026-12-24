"""Complete file index (design 24 Nov 2026, branch B1): a catalogue of every request-class file on the project share.

    python -m zevbot.fileindex crawl | hash | status | lookup REF [--rev N] [--kind k]

Store   <dir>/files.sqlite, <dir> = next to paths.gmail_index (default zevbot-state/fileindex), outside Git. WAL; the
        crawler is the only long-running writer, readers open it read-only (mode=ro).
Crawl   roots = transmittals.server_roots only (the submittals tree; owner 24 Nov). Breadth-first os.scandir, the type
        folders of the share first, resumable: a directory found but not yet listed stays "pending" in the dirs table, so
        a run that hits its budget ends cleanly and the next run goes on. After the first full pass: re-stat of known
        directories (a changed directory mtime means a re-list), hot directories (refs somebody waits for) and a rolling
        1/7 re-list of all directories, spread over the day in small slices (a file overwritten in place does not change
        its directory's mtime).
Hours   the office server is not reachable at night: crawl, re-list and hash only inside file_index.hours (default
        07:00-19:00, local time). Outside them every step is a quiet no-op ("outside_hours"), never an offline report.
Safety  never follows a link or junction, never enters a denied directory, never lists or records anything whose name
        contains "Accounts". A file is marked gone ONLY by a successful listing of its parent that no longer shows it
        (and an emptied directory is believed on the second look); an unreadable or offline root changes nothing.
Kinds   from the file name and its folders (filing and return-forwarding naming rules): submitted, rc, cs,
        comment_sheet, letter, transmittal, drawing, other. cover / full / full_returned only come from the transmittals
        classifier verdict of that file's sha256 (set_verdict). conf: 1.0 verdict, 0.9 the name alone says it, 0.7 name
        plus folder, 0.5 a reference only, 0.4 a mail subject only.
Hash    qhash (size + first and last 64 KB) as soon as a file is listed; full sha256 later from a budgeted hasher that
        does a little each daytime round, files that matter first (a reference with cs / rc / submitted), the rest after;
        nothing over 64 MB. The page count of
        a PDF up to 12 MB is read in the same pass (blobs.pages).
Privacy name_safe = vault.redact(name) for anything shown or logged; logs and the CLI print counts only.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot import filereq as FR
from zevbot import profile as P
from zevbot import transmittals as TX

SCHEMA_VERSION = 1
EXTS = frozenset({"pdf", "xlsx", "xlsm", "xls", "docx", "doc", "dwg", "jpg", "jpeg", "png", "zip"})   # outbox "request"
MAX_HASH_BYTES = 64 << 20                 # bigger files are listed, never hashed (unless someone asks for them)
PAGES_MAX_BYTES = 12 << 20                # a PDF up to this size gets its page count in the hashing read
EDGE = 64 << 10
HASH_BUDGET_BYTES = 300 << 20
CRAWL_BUDGET_S = 600.0
DEFAULT_HOURS = "07:00-19:00"
ROLLING_MIN_AGE_S = 12 * 3600             # a directory listed within this long is not re-listed by the rolling pass
ROLLING_ROUNDS = 12                       # the day's 1/7 re-list is spread over about this many rounds (gentle rate)
RESTAT_MIN_S = 600.0                      # a directory listed more recently than this is not re-stat'ed again
RESTAT_SHARE = 0.4                        # at most this share of a run's budget goes to the re-stat pass
OFFLINE_AFTER_ERRORS = 5                  # this many unreadable directories in a row: the share is gone
LOCK_STALE_S = 2 * 3600
HASH_ERR_MAX = 3                          # a file that failed this many hashing runs is "error" (until retry_errors)
KIND_PRIORITY = ("cs", "rc", "submitted", "comment_sheet")
KINDS = ("submitted", "rc", "cs", "comment_sheet", "cover", "full", "full_returned", "letter", "transmittal",
         "drawing", "other")

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots(
  id INTEGER PRIMARY KEY, label TEXT, path TEXT UNIQUE, kind TEXT, active INTEGER DEFAULT 1, online INTEGER DEFAULT 1,
  last_ok_at REAL, last_full_at REAL, full_cursor TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS dirs(
  id INTEGER PRIMARY KEY, root_id INTEGER NOT NULL, rel TEXT NOT NULL, rel_key TEXT NOT NULL, depth INTEGER DEFAULT 0,
  prio INTEGER DEFAULT 1, mtime REAL, listed_at REAL, n_files INTEGER DEFAULT 0, present INTEGER DEFAULT 1,
  err INTEGER DEFAULT 0, suspect INTEGER DEFAULT 0, UNIQUE(root_id, rel_key));
CREATE INDEX IF NOT EXISTS ix_dirs_pending ON dirs(root_id, present, listed_at);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'server', locator TEXT UNIQUE NOT NULL, root_id INTEGER,
  dir_id INTEGER, name TEXT, name_safe TEXT, ext TEXT, size INTEGER, mtime REAL, mail_date TEXT, message_id TEXT,
  thread_id TEXT, from_domain TEXT, direction TEXT, sha256 TEXT, qhash TEXT, hash_state TEXT DEFAULT 'pending',
  ref_key TEXT, ref_type TEXT, disc TEXT, num INTEGER, rev INTEGER, kind TEXT, code TEXT, disc_folder TEXT,
  conf REAL DEFAULT 0, basis TEXT, flags TEXT DEFAULT '', present INTEGER DEFAULT 1, first_seen REAL, last_seen REAL,
  gone_at REAL, hash_err INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_files_ref ON files(ref_key, rev);
CREATE INDEX IF NOT EXISTS ix_files_refn ON files(ref_type, disc, num);
CREATE INDEX IF NOT EXISTS ix_files_sha ON files(sha256);
CREATE INDEX IF NOT EXISTS ix_files_present ON files(present, source);
CREATE INDEX IF NOT EXISTS ix_files_name ON files(name);
CREATE INDEX IF NOT EXISTS ix_files_dir ON files(dir_id);
CREATE INDEX IF NOT EXISTS ix_files_hash ON files(hash_state, present);
CREATE TABLE IF NOT EXISTS blobs(
  sha256 TEXT PRIMARY KEY, size INTEGER, pages INTEGER, verdict TEXT, verdict_basis TEXT, tx_cache_path TEXT);
CREATE TABLE IF NOT EXISTS mail_scan(
  window TEXT PRIMARY KEY, status TEXT, threads INTEGER, msgs INTEGER, atts INTEGER, ran_at REAL);
CREATE TABLE IF NOT EXISTS mail_msgs(
  message_id TEXT PRIMARY KEY, thread_id TEXT, atts_listed_at REAL, n_atts INTEGER, status TEXT);
CREATE TABLE IF NOT EXISTS meta(name TEXT PRIMARY KEY, value TEXT);
"""


# ---------------------------------------------------------------- settings
def settings(cfg: dict) -> dict:
    """{'enabled', 'dir', 'db', 'store_dir', 'hours', 'roots': [{'path','kind','label'}], 'exts', 'hash_bytes',
    'max_hash_bytes', 'crawl_budget_s', 'max_budget_s', 'threads', 'rejected', 'deny'}. Purely lexical: it never touches
    the share (no stat, no link check, no realpath on a root), so it is safe outside the working hours. The small database sits next to paths.gmail_index (the way
    the transmittals cache does); store_dir (file_index.store_dir, default <dir>/blobs, nothing is written there in B1) is
    where downloaded / cached file blobs will go, so big data can live on another drive. The roots are the transmittals
    server_roots only."""
    from zevbot.config import resolve_repo_path
    fi = cfg.get("file_index") if isinstance(cfg.get("file_index"), dict) else {}
    d = fi.get("dir")
    if not (isinstance(d, str) and d.strip()):
        gi = (cfg.get("paths") or {}).get("gmail_index") if isinstance(cfg.get("paths"), dict) else None
        d = str(Path(resolve_repo_path(gi)).parent / "fileindex") if isinstance(gi, str) and gi.strip() else ""
    t = TX.settings(cfg)
    wanted: list[tuple[str, str]] = [(r, "server") for r in t["server_roots"]]      # the submittals tree only
    deny = FR._deny_paths(cfg)                         # the bot's own local folders; no share I/O happens in here
    roots, rejected, seen = [], 0, set()
    for path, kind in wanted:
        ok = root_ok(path, deny)
        key = os.path.normcase(os.path.normpath(path))
        if not ok or key in seen:
            rejected += 0 if key in seen and ok else 1
            continue
        seen.add(key)
        roots.append({"path": path, "kind": kind, "label": _label(path, kind, len(roots))})
    sd = fi.get("store_dir")
    store_dir = Path(resolve_repo_path(sd)) if isinstance(sd, str) and sd.strip() else (
        Path(resolve_repo_path(d)) / "blobs" if d else None)
    hours = fi.get("hours") if parse_hours(fi.get("hours")) else DEFAULT_HOURS
    exts = fi.get("exts")
    exts = frozenset(str(x).lower().lstrip(".") for x in exts) if isinstance(exts, list) and exts else EXTS

    def num(k, default, lo, hi):
        try:
            return max(lo, min(float(fi.get(k, default)), hi))
        except (TypeError, ValueError):
            return default
    return {"enabled": fi.get("enabled", True) is not False, "dir": Path(resolve_repo_path(d)) if d else None,
            "db": (Path(resolve_repo_path(d)) / "files.sqlite") if d else None, "roots": roots, "exts": exts,
            "store_dir": store_dir, "hours": hours,
            "hash_bytes": int(num("hash_budget_mb", 300, 1, 4096) * (1 << 20)),
            "max_hash_bytes": int(num("max_hash_mb", 64, 1, 4096) * (1 << 20)),
            "crawl_budget_s": num("crawl_budget_s", CRAWL_BUDGET_S, 5, 7200),
            "max_budget_s": num("max_budget_s", 1800, 5, 14400), "deny": deny,
            "threads": int(num("threads", 4, 1, 16)), "rejected": rejected}


def parse_hours(spec) -> tuple[int, int] | None:
    """'07:00-19:00' or ['07:00', '19:00'] -> (start minute, end minute) of the local day; None when it is not that."""
    if isinstance(spec, (list, tuple)) and len(spec) == 2:
        spec = f"{spec[0]}-{spec[1]}"
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", spec) if isinstance(spec, str) else None
    if not m:
        return None
    a, b = int(m.group(1)) * 60 + int(m.group(2)), int(m.group(3)) * 60 + int(m.group(4))
    return (a, b) if 0 <= a < 1440 and 0 < b <= 1440 and a != b else None


def in_hours(spec, ts: float) -> bool:
    """Is local time `ts` inside the working window (a window past midnight is read as such)."""
    a, b = parse_hours(spec) or parse_hours(DEFAULT_HOURS)
    t = _dt.datetime.fromtimestamp(ts)
    m = t.hour * 60 + t.minute
    return a <= m < b if a < b else (m >= a or m < b)


def root_ok(path: str, deny=()) -> bool:
    """Lexical only: an absolute path, no '..', no denied or "Accounts" part, not inside / around a state folder. It does
    not touch the disk; links and real paths are checked by root_runtime_ok, inside a crawler run within the hours."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        return False
    p = Path(path)
    if not p.is_absolute() or ".." in p.parts:
        return False
    if any(_accounts(part) or FR.denied_dir(part) for part in p.parts[1:]):
        return False
    np = Path(os.path.normpath(path))
    return not any(FR._inside(np, d) or FR._inside(d, np) for d in deny)


def root_runtime_ok(path: str, deny=()) -> bool:
    """The disk checks a root needs before a run uses it: not a link or junction, and its real path is not inside or around
    a state folder. Touches the share: only called from a run inside the working hours."""
    try:
        p = Path(path)
        if FR._is_link(p):
            return False
        rp = FR._real(p)
        return rp is not None and not any(FR._inside(rp, d) or FR._inside(d, rp) for d in deny)
    except OSError:
        return False


def clamp_budget(requested, default: float, cap: float) -> float:
    """A requested budget in seconds, held to the configured ceiling; none given = the default."""
    try:
        b = float(requested) if requested else float(default)
    except (TypeError, ValueError):
        b = float(default)
    return max(1.0, min(b, float(cap)))


def _label(path: str, kind: str, n: int) -> str:
    base = Path(path).name.strip()
    return base or f"{kind}{n + 1}"


def _accounts(name: str) -> bool:
    return "accounts" in str(name).lower()


# ---------------------------------------------------------------- the store
def connect(db: Path | str, readonly: bool = False) -> sqlite3.Connection:
    p = Path(db)
    if readonly:
        con = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(p), timeout=60)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    if not readonly:
        con.executescript(SCHEMA)
        if "hash_err" not in {r[1] for r in con.execute("PRAGMA table_info(files)")}:      # a store older than this column
            con.execute("ALTER TABLE files ADD COLUMN hash_err INTEGER DEFAULT 0")
        con.execute("INSERT OR IGNORE INTO meta(name, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
        con.commit()
    return con


def _proc_start(pid: int) -> str | None:
    """When the process with this id started. "" = no such process; None = cannot tell."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return "" if ctypes.get_last_error() == 87 else None     # 87: no process has this id
        try:
            code = wintypes.DWORD()
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return None
            if code.value != 259:                            # not STILL_ACTIVE
                return ""
            if not k32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return None
            return str((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime)
        finally:
            k32.CloseHandle(h)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return "" if fields[0] == "Z" else fields[19]
    except FileNotFoundError:
        return "" if os.path.isdir("/proc/self") else None
    except (OSError, IndexError):
        return None


def _owner_dead(d) -> bool:
    """The process that wrote this lock is certainly gone: same machine, and no process has its id, or the one that has
    it started at another time (ids are reused). Any doubt is False."""
    if not isinstance(d, dict) or d.get("host") != platform.node() or not d.get("start"):
        return False
    pid = d.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    now = _proc_start(pid)
    return now is not None and now != d["start"]


class FileLock:
    """One crawler (or hasher) at a time: an exclusive lock file holding {pid, ts, token}. Safe against crashes and races:
    the holder refreshes it through a temp file + os.replace (a reader never sees a half-written lock), only the holder
    (token match) may refresh or remove it, an unparsable lock is as fresh as its file mtime says, and a stale lock is taken
    over under a short-lived takeover guard file (judged again inside it) and re-created exclusively."""

    def __init__(self, path: Path, clock=time.time, stale_s: float = LOCK_STALE_S):
        self.path, self.clock, self.stale_s = Path(path), clock, stale_s
        self.held, self.token, self._beat = False, "", 0.0

    def _payload(self) -> str:
        return json.dumps({"pid": os.getpid(), "ts": self.clock(), "token": self.token, "host": platform.node(),
                           "start": _proc_start(os.getpid())})

    def _read(self, path: Path):
        """-> (dict | None, age_s): None = unparsable (aged by its file mtime, so a stray file does not block for ever);
        ('gone', 0) = no such file."""
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return "gone", 0.0
        except OSError:
            return None, 0.0                                   # unreadable right now: treat it as held
        try:
            d = json.loads(raw)
            return d, self.clock() - float(d["ts"])
        except (ValueError, TypeError, KeyError):
            try:
                return None, time.time() - path.stat().st_mtime
            except OSError:
                return None, 0.0

    def _create(self) -> bool:
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self._payload())
        self.held, self._beat = True, self.clock()
        return True

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.token = uuid.uuid4().hex
        guard = self.path.with_name(self.path.name + ".takeover")
        for attempt in range(6):
            if self._create():
                return True
            d, age = self._read(self.path)
            if d == "gone":
                continue
            if age <= self.stale_s and not _owner_dead(d):
                return False
            # stale: only one process at a time may judge and remove it (the takeover guard), so two never both win
            try:
                gfd = os.open(str(guard), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                with contextlib.suppress(OSError):
                    if time.time() - guard.stat().st_mtime > 30:      # a guard its owner never removed
                        guard.unlink()
                time.sleep(0.01 * (attempt + 1))
                continue
            os.close(gfd)
            try:
                d, age = self._read(self.path)                        # judged again inside the guard
                if d != "gone" and (age > self.stale_s or _owner_dead(d)):
                    with contextlib.suppress(OSError):
                        self.path.unlink()
                elif d != "gone":
                    return False
                if self._create():
                    return True
            finally:
                with contextlib.suppress(OSError):
                    guard.unlink()
        return False

    def beat(self) -> bool:
        """Refresh the lock every 30 s. False (and not held any more) when somebody else owns it now."""
        if not self.held:
            return False
        if self.clock() - self._beat < 30:
            return True
        d, _ = self._read(self.path)
        if d is None:                                          # unreadable / unparsable right now: still ours, retry next beat
            return True
        if not isinstance(d, dict) or d.get("token") != self.token:     # gone, or another token: it is not ours any more
            self.held = False
            return False
        tmp = self.path.with_name(f"{self.path.name}.{self.token}.tmp")
        try:
            tmp.write_text(self._payload(), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            return True
        self._beat = self.clock()
        return True

    def release(self) -> None:
        if self.held:
            d, _ = self._read(self.path)
            if d is None or (isinstance(d, dict) and d.get("token") == self.token):      # None: unreadable now, we never lost it
                with contextlib.suppress(OSError):
                    self.path.unlink()
            self.held = False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.release()


# ---------------------------------------------------------------- file system seam (tests inject their own)
class Ent(NamedTuple):
    name: str
    is_dir: bool
    is_file: bool
    is_link: bool
    size: int
    mtime: float


_K32 = {}


def _win_path(path: str) -> str:
    p = os.path.abspath(path)
    if len(p) < 248 or p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def open_shared(path: str):
    """A read-only binary handle that does not lock anybody out: on Windows FILE_SHARE_READ | WRITE | DELETE, so the
    office can rename, move or delete a file while the index reads it (a plain open() would block that). Elsewhere a plain
    open."""
    if os.name != "nt":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    if not _K32:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  wintypes.DWORD, ctypes.c_void_p]
        k.CreateFileW.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        _K32["k"] = k
    k = _K32["k"]
    h = k.CreateFileW(_win_path(os.fspath(path)), 0x80000000, 0x7, None, 3, 0x80, None)    # GENERIC_READ, share all, OPEN_EXISTING
    if h in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
    except OSError:
        k.CloseHandle(h)
        raise
    return os.fdopen(fd, "rb")


class RealFs:
    def scandir(self, path: str) -> list[Ent]:
        out = []
        with os.scandir(path) as it:
            for e in it:
                try:
                    link = e.is_symlink() or (hasattr(e, "is_junction") and e.is_junction())
                    if link:
                        out.append(Ent(e.name, False, False, True, 0, 0.0))
                        continue
                    isd = e.is_dir(follow_symlinks=False)
                    isf = (not isd) and e.is_file(follow_symlinks=False)
                    st = e.stat(follow_symlinks=False) if isf else None
                    out.append(Ent(e.name, isd, isf, False, st.st_size if st else 0, st.st_mtime if st else 0.0))
                except OSError:
                    continue
        return out

    def stat_mtime(self, path: str) -> float:
        return os.stat(path).st_mtime

    def isdir(self, path: str) -> bool:
        return os.path.isdir(path)

    def stat(self, path: str) -> tuple[int, float]:
        st = os.stat(path)
        return st.st_size, st.st_mtime

    def read_edges(self, path: str, size: int) -> tuple[bytes, bytes]:
        with open_shared(path) as f:
            head = f.read(EDGE)
            tail = b""
            if size > EDGE:
                f.seek(max(size - EDGE, EDGE))
                tail = f.read(EDGE)
        return head, tail

    def read_bytes(self, path: str) -> bytes:
        with open_shared(path) as f:
            return f.read()

    def chunks(self, path: str, step: int = 1 << 20):
        with open_shared(path) as f:
            while True:
                b = f.read(step)
                if not b:
                    return
                yield b


def qhash_of(size: int, head: bytes, tail: bytes) -> str:
    h = hashlib.sha256()
    h.update(str(int(size)).encode())
    h.update(b"|")
    h.update(head)
    h.update(b"|")
    h.update(tail)
    return h.hexdigest()[:32]


def safe_name(name: str) -> str:
    """vault.redact(name); when the vault cannot be loaded the result is EMPTY (never the raw name), so a card, the vault or a
    log has nothing to leak, and the crawler counts name_safe_empty."""
    try:
        from zevbot.brain import vault
        return vault.redact(name)
    except Exception:
        return ""


# ---------------------------------------------------------------- kinds and confidence from names and folders
_STATUS_TAIL = r"(?:\s*\([^)]{1,8}\))*\s*$"                        # " (scan)", " (2)", " (email)"
_CS_CODE = re.compile(r"[-–]\s*(A|B|C|D|FI|Responded)\s*[-–]\s*CS" + _STATUS_TAIL, re.I)
_CS_ANY = re.compile(r"[-–]\s*CS" + _STATUS_TAIL, re.I)
_RC = re.compile(r"(?:[-–]\s*(Open|Closed|Rejected)\s*)?[-–_]\s*RC" + _STATUS_TAIL, re.I)
_RC_LEGACY = re.compile(r"[-–]\s*(A|B|C|D)\s*[-–]\s*RC" + _STATUS_TAIL, re.I)    # "<ref>-B-RC.pdf": the old naming
_STATUS_ONLY = re.compile(r"[-–]\s*(Open|Closed|Rejected)" + _STATUS_TAIL, re.I)
_OLD_CS = re.compile(r"(?:approved(?:\s+as\s+noted)?|revise\s*(?:&|and)\s*resubmit|rejected|for\s+info(?:rmation)?|responded)"
                     r"\s*\(\s*(A|B|C|D)\s*\)", re.I)
_STATUS_WORD = re.compile(r"approved\s+as\s+noted|approved|revise\s*(?:&|and)\s*resubmit|rejected", re.I)
_WORD_CODE = {"approvedasnoted": "B", "approved": "A", "revise&resubmit": "C", "reviseandresubmit": "C", "rejected": "D"}
_WORD_ONLY = re.compile(r"revise\s*(?:&|and)\s*resubmit|approved\s+as\s+noted", re.I)
_CODEWORD = re.compile(r"[-\u2013_]\s*Code\s*([A-DX])" + _STATUS_TAIL, re.I)                   # "<ref>-CodeC.pdf"
_REV3_TAIL = re.compile(r"[_-](0\d{2})(?![0-9])")                                             # right after the ref's own number
_PARTY_CODES = tuple(P.rx_literal(c) for c in P.get_strs("refs.party_codes"))      # contractor, consultant (the reference's order)
_PARTY_REF = re.compile(r"(?<![A-Za-z0-9])(LTR|TRN)[-_](" + "|".join(reversed(_PARTY_CODES)) + r")(?:[-_](?:" + "|".join(_PARTY_CODES)
                        + r"))?[-_](\d{3,5})(?![0-9])", re.I)
_SOFT = re.compile(r"^soft[\s_-]*copy$", re.I)
_PLAIN_SUB = frozenset({"rc", "cs", "pdf", "scan", "scans"})
_DRAWING_EXT = frozenset({"dwg", "dxf", "dgn", "rvt", "ifc"})
_LETTER_FOLDER = re.compile(r"\bletters?\b|correspondence", re.I)
_TRN_FOLDER = re.compile(r"\btransmittals?\b", re.I)


def _refs_of(text: str) -> tuple:
    """(type, disc, number) tuples a text names: the project's loose reading first, the strict parser as the fallback
    (inside filereq._ref_tuples); a letter / transmittal reference reads as (LTR|TRN, from-party, number)."""
    t = TX._norm_text(text)
    out = list(FR._ref_tuples(t))
    for m in _PARTY_REF.finditer(t):
        out.append((m.group(1).upper(), m.group(2).upper(), int(m.group(3))))
    return tuple(dict.fromkeys(out))


def ref_key_of(ref: tuple) -> str:
    t, d, n = ref
    return f"{t}-{d}-{int(n):04d}"


def _word_code(text: str) -> str | None:
    m = _STATUS_WORD.search(text)
    return _WORD_CODE.get(re.sub(r"\s+", "", m.group(0).lower())) if m else None


def _rev3(stem: str, ref: tuple) -> int:
    """A revision typed with three digits straight after THE REFERENCE'S OWN number ("<ref>_000-...", "<ref>-001 ..."):
    never a number somewhere else in the name (a sheet number, a date)."""
    for m in FR._LOOSE_REF.finditer(stem):
        t = m.group(1).upper()
        if (FR._TYPE_ALIAS.get(t, t), m.group(2).upper(), int(m.group(3))) == ref and not (m.group(4) or m.group(5)):
            tail = _REV3_TAIL.match(stem, m.end())
            if tail:
                return int(tail.group(1))
    return -1


def _folder_rev(parent_parts: list[str]) -> int:
    """The Rn folder above a file: the nearest R# / Rev # folder, stepping over SOFT COPY / RC / CS sub-folders."""
    for part in reversed(parent_parts):
        p = part.strip()
        if _SOFT.match(p) or p.lower() in _PLAIN_SUB:
            continue
        m = TX._FOLDER_REV.match(p)
        return int(m.group(1)) if m else -1
    return -1


def classify(rel: str) -> dict:
    """Everything the name and the folders say about one file (rel = path below its root, '/' separators):
    ref_key, ref_type, disc, num, rev, kind, code, disc_folder, conf, basis, flags."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    name = parts[-1] if parts else ""
    parents = parts[:-1]
    stem, _, ext = name.rpartition(".")
    if not stem:
        stem, ext = name, ""
    stem_n = TX._norm_text(stem).strip()
    out = {"ref_key": None, "ref_type": None, "disc": None, "num": None, "rev": None, "kind": "other", "code": None,
           "disc_folder": None, "conf": 0.0, "basis": "name", "flags": ""}
    flags = [m.group(1).lower() for m in re.finditer(r"\((scan|email|\d{1,2})\)", stem_n, re.I)]

    # --- the reference: the name decides; else the nearest folder that names exactly one reference
    name_refs = _refs_of(stem_n)
    ref, ref_src, idx = None, "name", None
    if len(name_refs) == 1:
        ref = name_refs[0]
    elif len(name_refs) > 1:
        flags.append("multiref")
    if ref is None:
        for i in range(len(parents) - 1, -1, -1):
            fr = _refs_of(parents[i])
            if len(fr) == 1:
                ref, ref_src, idx = fr[0], "folder", i
                break
    else:
        for i in range(len(parents) - 1, -1, -1):          # the ref folder, for the discipline path
            if _refs_of(parents[i]) == (ref,):
                idx = i
                break
    if ref is not None:
        out.update(ref_key=ref_key_of(ref), ref_type=ref[0], disc=ref[1], num=int(ref[2]))
        if idx is not None and idx >= 1:
            out["disc_folder"] = "/".join(parents[1:idx]) or None

    # --- the revision: the name's own suffix on the reference, else the Rn folder; a disagreement is never guessed
    name_rev, folder_rev = -1, _folder_rev(parents[idx + 1:] if idx is not None else parents)
    if ref is not None:
        mr = TX.mail_name_ref_rev(name)
        name_rev = mr[1] if (mr and mr[0] == ref) else TX.name_rev(Path(stem_n), ref)
    if ref is not None and ref_src == "name":
        r3 = _rev3(stem_n, ref)                                # "<ref>_000-..." / "-001": a revision typed with three digits
        if name_rev < 0 and r3 >= 0:
            name_rev = r3
        if r3 >= 0 and name_rev == r3:                         # also when transmittals' own reader (old-names) found it
            flags.append("rev3")
    if name_rev >= 0 and folder_rev >= 0 and name_rev != folder_rev:
        flags.append("revconflict")
        rev = None
    else:
        rev = name_rev if name_rev >= 0 else (folder_rev if folder_rev >= 0 else None)
    out["rev"] = rev
    both_in_name = ref is not None and ref_src == "name" and name_rev >= 0

    # --- the kind
    kind, code, conf = "other", None, 0.0
    m_cs = _CS_CODE.search(stem_n)
    m_rc = _RC.search(stem_n)
    if out["ref_type"] in ("LTR", "TRN"):                       # a letter / transmittal, however its file is suffixed
        kind = "letter" if out["ref_type"] == "LTR" else "transmittal"
        conf = 0.9 if ref_src == "name" else 0.7
    elif m_cs or _CS_ANY.search(stem_n):
        kind = "cs"
        if m_cs:
            code = m_cs.group(1).upper() if m_cs.group(1).upper() != "RESPONDED" else "Responded"
        else:
            mo = _OLD_CS.search(stem_n)
            code = mo.group(1).upper() if mo else _word_code(stem_n)
        conf = 0.9 if (both_in_name and code) else 0.7
    elif _CODEWORD.search(stem_n) and ref is not None:      # "<ref>-CodeC.pdf" / "-CodeX": a consultant status code on the file
        kind, code, conf = "cs", _CODEWORD.search(stem_n).group(1).upper(), 0.7
        flags.append("codeword")
    elif _RC_LEGACY.search(stem_n):
        kind, code, conf = "rc", _RC_LEGACY.search(stem_n).group(1).upper(), 0.5   # a status letter on an RC: unclear, kept apart
        flags.append("legacy")
    elif m_rc:
        kind = "rc"
        code = m_rc.group(1).capitalize() if m_rc.group(1) else None
        conf = 0.9 if both_in_name else 0.7
    elif TX.COMMENT_NAME.search(stem_n):
        kind, conf = "comment_sheet", (0.9 if both_in_name else 0.7)
    elif _OLD_CS.search(stem_n):
        kind, code, conf = "cs", _OLD_CS.search(stem_n).group(1).upper(), 0.7
    elif ref is not None and _WORD_ONLY.search(stem_n):      # "Revise and Resubmit" / "Approved as Noted" without a letter
        kind, code, conf = "cs", _word_code(stem_n), 0.5
    elif _STATUS_ONLY.search(stem_n) and ref is not None:
        kind, code, conf = "other", _STATUS_ONLY.search(stem_n).group(1).capitalize(), 0.7
    else:
        in_soft = bool(parents) and bool(_SOFT.match(parents[-1].strip()))
        if ref is None and any(_LETTER_FOLDER.search(p) for p in parents):
            kind, conf = "letter", 0.7
        elif ref is None and any(_TRN_FOLDER.search(p) for p in parents):
            kind, conf = "transmittal", 0.7
        elif ref is not None and in_soft and rev is not None and ext.lower() == "pdf":
            kind, conf = "submitted", 0.7
        elif ref is not None and in_soft and ext.lower() == "pdf":
            kind, conf = "submitted", 0.5
        elif ext.lower() in _DRAWING_EXT:
            kind, conf = "drawing", (0.5 if ref is not None else 0.3)
        elif ref is not None:
            kind, conf = "other", 0.5
        else:
            kind, conf = "other", 0.0
    if kind in ("cs", "rc", "comment_sheet") and ref is None:
        conf = min(conf, 0.5)
    if "revconflict" in flags or "multiref" in flags:
        conf = min(conf, 0.5)
    if kind in ("letter", "transmittal") and out["ref_type"] not in ("LTR", "TRN"):
        out["basis"] = "folder"
    elif ref_src == "folder" or (kind == "submitted"):
        out["basis"] = "folder"
    out.update(kind=kind, code=code, conf=round(conf, 2), flags=",".join(dict.fromkeys(flags)))
    return out


# ---------------------------------------------------------------- the crawler
def _now_day(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _type_prio(name: str) -> int:
    low = name.lower()
    return 0 if any(w in low for words in TX.TYPE_FOLDER_WORDS.values() for w in words) else 1


class Crawler:
    """Lists the roots into the store. All database writes happen on the calling thread; only the re-stat of known
    directories fans out over `threads` workers. `fs` and `clock` are injectable."""

    def __init__(self, db: sqlite3.Connection, roots: list[dict], exts=EXTS, fs=None, clock=time.time, threads: int = 4,
                 max_hash_bytes: int = MAX_HASH_BYTES, log=lambda m: None, lock: FileLock | None = None, deny=()):
        self.db, self.fs, self.clock, self.threads = db, fs or RealFs(), clock, max(1, threads)
        self.exts, self.max_hash, self.log, self.lock, self.deny = frozenset(exts), max_hash_bytes, log, lock, tuple(deny)
        self._pool = None
        self._hours, self._any, self._root_failed, self._streak = DEFAULT_HOURS, False, False, 0
        self.c: dict = {}
        self.deadline = 0.0
        self._rootrows = self.sync_roots(roots)

    # -- roots
    def sync_roots(self, roots: list[dict]) -> list[sqlite3.Row]:
        db = self.db
        paths = []
        for r in roots:
            p = str(r["path"])
            paths.append(p)
            row = db.execute("SELECT id FROM roots WHERE path=?", (p,)).fetchone()
            if row:
                db.execute("UPDATE roots SET label=?, kind=?, active=1 WHERE id=?", (r.get("label") or Path(p).name,
                                                                                    r.get("kind", "server"), row["id"]))
            else:
                cur = db.execute("INSERT INTO roots(label, path, kind) VALUES(?,?,?)",
                                 (r.get("label") or Path(p).name, p, r.get("kind", "server")))
                db.execute("INSERT OR IGNORE INTO dirs(root_id, rel, rel_key, depth, prio) VALUES(?,?,?,?,?)",
                           (cur.lastrowid, "", "", 0, 0))
        if paths:
            db.execute("UPDATE roots SET active=0 WHERE path NOT IN (%s)" % ",".join("?" * len(paths)), paths)
        db.commit()
        return db.execute("SELECT * FROM roots WHERE active=1 ORDER BY id").fetchall()

    def _count(self, k: str, n: int = 1) -> None:
        self.c[k] = self.c.get(k, 0) + n

    def _left(self) -> bool:
        if self.lock:
            self.lock.beat()
            if not self.lock.held:                              # somebody else owns the lock now: stop
                self.c["lock_lost"] = 1
                return False
        now = self.clock()
        if not self._any and not in_hours(self._hours, now):    # the working window closed mid-run
            self.c["window_closed"] = 1
            return False
        return now < self.deadline

    def _reachable(self, root: dict) -> bool:
        """Is the root itself still answering? (A dead share on Windows answers FileNotFoundError to everything below it.)"""
        try:
            self.fs.stat_mtime(root["path"])
            return True
        except OSError:
            return False

    # -- the run
    def run(self, budget_s: float = CRAWL_BUDGET_S, hot_refs=(), max_dirs: int | None = None, hours=DEFAULT_HOURS,
            any_hour: bool = False) -> dict:
        """One round. Fail closed: it runs only inside `hours` (file_index.hours, default 07:00-19:00) unless any_hour=True
        is given explicitly. Outside them nothing is touched and nothing is reported as offline (the server is switched off
        at night); the round also stops when the window closes mid-run."""
        t0 = self.clock()
        self._hours, self._any = hours or DEFAULT_HOURS, bool(any_hour)
        if not self._any and not in_hours(self._hours, t0):
            self.c = {"outside_hours": 1}
            return dict(self.c)
        self.deadline = t0 + budget_s
        self._restat_all = True                      # every root's re-stat pass ran to the end this round
        self.c = {"roots": len(self._rootrows), "offline_roots": 0}
        self.max_dirs = max_dirs
        self._pool = ThreadPoolExecutor(self.threads) if self.threads > 1 else None
        try:
            for root in self._rootrows:
                if not self._left():
                    self.c["budget_hit"] = 1
                    self._restat_all = False
                    break
                self._run_root(dict(root), hot_refs)
        finally:
            if self._pool is not None:
                self._pool.shutdown()
                self._pool = None
        self.db.execute("INSERT OR REPLACE INTO meta(name, value) VALUES('last_crawl_at', ?)", (str(self.clock()),))
        left = self.db.execute("SELECT COUNT(*) FROM dirs d JOIN roots r ON r.id=d.root_id WHERE r.active=1 AND d.present=1 "
                               "AND d.listed_at IS NULL").fetchone()[0]
        if self._restat_all and self._rootrows and left == 0:   # every known folder was stat'ed again, none waits to be listed
            self.db.execute("INSERT OR REPLACE INTO meta(name, value) VALUES('last_restat_at', ?)", (str(t0),))
        self.db.commit()
        self.c["seconds"] = round(self.clock() - t0, 2)
        self.c["pending_dirs"] = self.db.execute(
            "SELECT COUNT(*) FROM dirs d JOIN roots r ON r.id=d.root_id WHERE r.active=1 AND d.present=1 AND "
            "d.listed_at IS NULL").fetchone()[0]
        self.log("fileindex crawl " + " ".join(f"{k}={v}" for k, v in sorted(self.c.items())))
        return dict(self.c)

    def _run_root(self, root: dict, hot_refs) -> None:
        db, rid, base = self.db, root["id"], root["path"]
        if not root_runtime_ok(base, self.deny):                # link / real-path checks: only here, inside the hours
            self._count("roots_refused")
            self._restat_all = False
            return
        try:
            self.fs.stat_mtime(base)
        except OSError:
            db.execute("UPDATE roots SET online=0 WHERE id=?", (rid,))
            db.commit()
            self._count("offline_roots")
            self._restat_all = False
            return
        was_off = not root["online"]
        db.execute("UPDATE roots SET online=1, last_ok_at=? WHERE id=?", (self.clock(), rid))
        db.commit()
        if was_off:
            self._count("back_online")
        self._root_failed = False
        self._streak = 0
        self._hot(root, hot_refs)
        if self._root_failed or not self._left():
            self._restat_all = False
        if not self._root_failed:
            self._restat(root)
        if not self._root_failed:
            self._pending(root)
        if not self._root_failed:
            self._rolling(root)
        if self._root_failed:
            db.execute("UPDATE roots SET online=0 WHERE id=?", (rid,))
            self._count("offline_roots")
        else:
            left = db.execute("SELECT COUNT(*) FROM dirs WHERE root_id=? AND present=1 AND listed_at IS NULL",
                              (rid,)).fetchone()[0]
            if left == 0:
                if not root["last_full_at"] or root["full_cursor"]:
                    db.execute("UPDATE roots SET last_full_at=?, full_cursor='' WHERE id=?", (self.clock(), rid))
                    self._count("full_pass_done")
            else:
                db.execute("UPDATE roots SET full_cursor=? WHERE id=?", (json.dumps({"pending": left}), rid))
        db.commit()

    # -- passes
    def _hot(self, root: dict, hot_refs) -> None:
        keys = set()
        for r in hot_refs or ():
            t = _ref_tuple(r)
            if t:
                keys.add(t)
        for t in keys:
            if not self._left() or self._root_failed:
                return
            rows = self.db.execute(
                "SELECT DISTINCT d.* FROM files f JOIN dirs d ON d.id=f.dir_id WHERE f.root_id=? AND f.ref_type=? AND "
                "f.disc=? AND f.num=? AND d.present=1", (root["id"], t[0], t[1], t[2])).fetchall()
            for d in rows:
                if self._left():
                    self._list_dir(root, d)
                    self._count("hot_dirs")

    def _restat(self, root: dict) -> None:
        db, rid = self.db, root["id"]
        stop = self.clock() + (self.deadline - self.clock()) * RESTAT_SHARE
        cutoff = self.clock() - RESTAT_MIN_S
        rows = db.execute("SELECT id, rel, mtime FROM dirs WHERE root_id=? AND present=1 AND listed_at IS NOT NULL AND "
                          "listed_at<? ORDER BY listed_at", (rid, cutoff)).fetchall()
        changed, parents = [], set()
        pool = self._pool

        def probe(r):
            try:
                return r, self.fs.stat_mtime(_join(root["path"], r["rel"])), None
            except OSError as e:
                return r, None, e
        for i in range(0, len(rows), 64):
            if self.clock() >= stop or not self._left():
                self._count("restat_cut")
                self._restat_all = False
                break
            batch = rows[i:i + 64]
            res = list(pool.map(probe, batch)) if pool else [probe(r) for r in batch]
            if any(isinstance(err, FileNotFoundError) for _, _, err in res) and not self._reachable(root):
                self._count("restat", len(res))
                self._count("restat_errors", len(res))
                self._root_failed = True                   # a dead share answers "not found" to everything: stop here
                self._restat_all = False
                return
            for r, mt, err in res:
                self._count("restat")
                if err is not None:
                    if isinstance(err, FileNotFoundError) and r["rel"]:
                        parents.add(_parent_rel(r["rel"]))
                    else:
                        self._count("restat_errors")
                elif mt is not None and abs(mt - (r["mtime"] if r["mtime"] is not None else -1.0)) > 1e-6:
                    changed.append(r["id"])
        for did in changed:
            if not self._left() or self._root_failed:
                self._restat_all = False
                break
            d = db.execute("SELECT * FROM dirs WHERE id=? AND present=1", (did,)).fetchone()
            if d:
                self._count("changed_dirs")
                self._list_dir(root, d)
        for prel in sorted(parents):                           # a directory vanished: only its parent may say it is gone
            if not self._left() or self._root_failed:
                self._restat_all = False
                break
            d = db.execute("SELECT * FROM dirs WHERE root_id=? AND rel_key=? AND present=1", (rid, prel.lower())).fetchone()
            if d:
                self._count("parent_relists")
                self._list_dir(root, d)

    def _pending(self, root: dict) -> None:
        db, rid, tried = self.db, root["id"], set()
        while self._left() and not self._root_failed:
            if self.max_dirs is not None and self.c.get("dirs_listed", 0) >= self.max_dirs:
                self.c["budget_hit"] = 1
                return
            rows = db.execute("SELECT * FROM dirs WHERE root_id=? AND present=1 AND listed_at IS NULL "
                              "ORDER BY prio, depth, id LIMIT ?", (rid, len(tried) + 32)).fetchall()
            rows = [r for r in rows if r["id"] not in tried]
            if not rows:
                return
            for d in rows:
                if not self._left() or self._root_failed:
                    break
                if self.max_dirs is not None and self.c.get("dirs_listed", 0) >= self.max_dirs:
                    break
                tried.add(d["id"])
                self._list_dir(root, d)
            else:
                continue
            break
        if not self._left():
            self.c["budget_hit"] = 1

    def _rolling(self, root: dict) -> None:
        """A day's quota of 1/7 of the directories, oldest listed first, whatever their mtime says, taken in small slices
        over the day's rounds (a gentle rate): a file overwritten in place never changes its directory's mtime."""
        db, rid = self.db, root["id"]
        today = _now_day(self.clock())
        kd, kn = f"rolling_day_{rid}", f"rolling_left_{rid}"
        row = db.execute("SELECT value FROM meta WHERE name=?", (kd,)).fetchone()
        n = db.execute("SELECT COUNT(*) FROM dirs WHERE root_id=? AND present=1 AND listed_at IS NOT NULL", (rid,)).fetchone()[0]
        quota = -(-n // 7)
        if not row or row["value"] != today:                       # a new day: a new quota
            left = quota
            db.execute("INSERT OR REPLACE INTO meta(name, value) VALUES(?,?)", (kd, today))
            db.commit()                                        # no write transaction stays open while the share is listed
        else:
            r2 = db.execute("SELECT value FROM meta WHERE name=?", (kn,)).fetchone()
            left = int(r2["value"]) if r2 else 0
        if left <= 0:
            db.execute("INSERT OR REPLACE INTO meta(name, value) VALUES(?,?)", (kn, "0"))
            db.commit()
            return
        take = min(left, max(1, -(-quota // ROLLING_ROUNDS)))
        rows = db.execute("SELECT * FROM dirs WHERE root_id=? AND present=1 AND listed_at IS NOT NULL AND listed_at<? "
                          "ORDER BY listed_at, id LIMIT ?", (rid, self.clock() - ROLLING_MIN_AGE_S, take)).fetchall()
        done = 0
        for d in rows:
            if not self._left():
                self._count("rolling_cut")
                break
            self._list_dir(root, d)
            done += 1
        self._count("rolling_dirs", done)
        db.execute("INSERT OR REPLACE INTO meta(name, value) VALUES(?,?)", (kn, str(left - done)))
        db.commit()

    # -- one directory
    def _list_dir(self, root: dict, d) -> None:
        db, rid, now = self.db, root["id"], self.clock()
        rel = d["rel"]
        path = _join(root["path"], rel)
        try:
            mtime = self.fs.stat_mtime(path)
            ents = self.fs.scandir(path)
        except FileNotFoundError:
            self._count("dir_missing")
            db.execute("UPDATE dirs SET err=err+1 WHERE id=?", (d["id"],))
            db.commit()                                  # never hold the write lock across the parent's listing
            if not rel or not self._reachable(root):     # the root itself is not there (or a dead share says "not found")
                self._root_failed = True
            elif d["err"] == 0:                          # only a clean listing of the parent may say it is gone
                self._relist_parent(root, rel)
            return
        except OSError:
            self._count("dir_errors")
            db.execute("UPDATE dirs SET err=err+1 WHERE id=?", (d["id"],))
            db.commit()
            self._streak += 1
            if not rel or self._streak >= OFFLINE_AFTER_ERRORS:
                self._root_failed = True
            return
        self._streak = 0
        if not rel and not ents:                         # an empty answer for the root itself is never believed
            self._count("empty_root")
            self._root_failed = True
            return
        self._count("dirs_listed")
        known_files = {r["name"].lower(): r for r in db.execute(
            "SELECT id, name, size, mtime, present, locator, flags FROM files WHERE dir_id=?", (d["id"],))}
        known_dirs = {r["rel_key"]: r for r in db.execute(
            "SELECT id, rel_key FROM dirs WHERE root_id=? AND present=1 AND depth=? AND rel_key LIKE ? ESCAPE '!'",
            (rid, d["depth"] + 1, _like_prefix(rel.lower())))}
        if not ents and (known_files or known_dirs) and d["suspect"] == 0:
            # an emptied directory is believed on the second look: a share that answers "nothing" is not a deletion
            db.execute("UPDATE dirs SET suspect=1, mtime=-1, listed_at=? WHERE id=?", (now, d["id"]))
            db.commit()
            self._count("suspect_empty")
            return
        seen_f, seen_d, new_dirs, n_files, files = set(), set(), [], 0, []
        for e in ents:
            if e.is_link:
                self._count("skipped_links")
                continue
            if _accounts(e.name):
                self._count("skipped_accounts")
                continue
            if e.is_dir:
                if FR.denied_dir(e.name) or FR._odd_part(e.name):
                    self._count("skipped_denied")
                    continue
                crel = f"{rel}/{e.name}" if rel else e.name
                seen_d.add(crel.lower())
                new_dirs.append((crel, e.name))
            elif e.is_file:
                ext = e.name.rpartition(".")[2].lower() if "." in e.name else ""
                if ext not in self.exts:
                    self._count("skipped_ext")
                    continue
                if FR.denied_name(e.name) or FR._odd_part(e.name):
                    self._count("skipped_denied")
                    continue
                seen_f.add(e.name.lower())
                n_files += 1
                files.append((e, known_files.get(e.name.lower())))
        need = [e for e, row in files if row is None or row["size"] != e.size or abs((row["mtime"] or 0) - e.mtime) >= 1e-6]
        qs = self._qhashes(root, rel, need)               # the quick hash of what is new or changed, reads overlapped
        for e, row in files:
            self._file(root, d, e, row, now, qs.get(e.name))
        for crel, cname in new_dirs:
            row = known_dirs.get(crel.lower())
            if row is None:
                old = db.execute("SELECT id, present FROM dirs WHERE root_id=? AND rel_key=?", (rid, crel.lower())).fetchone()
                if old:                                  # a directory that came back: list it again
                    db.execute("UPDATE dirs SET present=1, rel=?, listed_at=NULL, err=0, suspect=0 WHERE id=?", (crel, old["id"]))
                else:
                    prio = _type_prio(cname) if d["depth"] == 0 else d["prio"]
                    db.execute("INSERT INTO dirs(root_id, rel, rel_key, depth, prio) VALUES(?,?,?,?,?)",
                               (rid, crel, crel.lower(), d["depth"] + 1, prio))
                    self._count("new_dirs")
        for low, r in known_files.items():              # the listing was clean: what it does not show is gone
            if low not in seen_f and r["present"]:
                db.execute("UPDATE files SET present=0, gone_at=? WHERE id=?", (now, r["id"]))
                self._count("gone_files")
        for key, r in known_dirs.items():
            if key not in seen_d:
                self._gone_dir(rid, key, now)
        db.execute("UPDATE dirs SET mtime=?, listed_at=?, n_files=?, err=0, suspect=0 WHERE id=?",
                   (mtime, now, n_files, d["id"]))
        db.commit()

    def _relist_parent(self, root: dict, rel: str) -> None:
        prel = _parent_rel(rel)
        p = self.db.execute("SELECT * FROM dirs WHERE root_id=? AND rel_key=? AND present=1", (root["id"], prel.lower())).fetchone()
        if p:
            self._count("parent_relists")
            self._list_dir(root, p)

    def _gone_dir(self, rid: int, key: str, now: float) -> None:
        db, pre = self.db, key + "/"
        sel = "root_id=? AND present=1 AND (rel_key=? OR substr(rel_key,1,?)=?)"
        args = (rid, key, len(pre), pre)
        n = db.execute(f"UPDATE files SET present=0, gone_at=? WHERE present=1 AND dir_id IN (SELECT id FROM dirs WHERE {sel})",
                       (now, *args)).rowcount
        db.execute(f"UPDATE dirs SET present=0 WHERE {sel}", args)
        self._count("gone_dirs")
        self._count("gone_files", max(n, 0))

    def _file(self, root: dict, d, e: Ent, row, now: float, q: str | None = None) -> None:
        db = self.db
        rel = f"{d['rel']}/{e.name}" if d["rel"] else e.name
        if row is not None:
            same = row["size"] == e.size and abs((row["mtime"] or 0) - e.mtime) < 1e-6
            if same and row["present"]:
                db.execute("UPDATE files SET last_seen=?, flags=? WHERE id=?", (now, _unstale(row["flags"]), row["id"]))
                self._count("files_seen")
                return
            if same:                                       # came back unchanged
                db.execute("UPDATE files SET present=1, gone_at=NULL, last_seen=?, flags=? WHERE id=?",
                           (now, _unstale(row["flags"]), row["id"]))
                self._count("back_files")
                return
            state = "skipped" if e.size > self.max_hash else "pending"
            cls = classify(rel)
            ns = safe_name(e.name)
            if not ns:
                self._count("name_safe_empty")
            db.execute("UPDATE files SET size=?, mtime=?, qhash=?, sha256=NULL, hash_state=?, present=1, gone_at=NULL, "
                       "last_seen=?, name=?, name_safe=?, ref_key=?, ref_type=?, disc=?, num=?, rev=?, kind=?, code=?, "
                       "disc_folder=?, conf=?, basis=?, flags=? WHERE id=?",
                       (e.size, e.mtime, q, state, now, e.name, ns, cls["ref_key"], cls["ref_type"],
                        cls["disc"], cls["num"], cls["rev"], cls["kind"], cls["code"], cls["disc_folder"], cls["conf"],
                        cls["basis"], cls["flags"], row["id"]))
            self._count("changed_files")
            return
        cls = classify(rel)
        ns = safe_name(e.name)
        if not ns:
            self._count("name_safe_empty")
        ext = e.name.rpartition(".")[2].lower() if "." in e.name else ""
        db.execute("INSERT INTO files(source, locator, root_id, dir_id, name, name_safe, ext, size, mtime, qhash, hash_state, "
                   "ref_key, ref_type, disc, num, rev, kind, code, disc_folder, conf, basis, flags, present, first_seen, "
                   "last_seen) VALUES('server',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?) "
                   "ON CONFLICT(locator) DO UPDATE SET present=1, gone_at=NULL, last_seen=excluded.last_seen",
                   (f"{root['id']}/{rel.lower()}", root["id"], d["id"], e.name, ns, ext, e.size, e.mtime, q,
                    "skipped" if e.size > self.max_hash else "pending", cls["ref_key"], cls["ref_type"], cls["disc"],
                    cls["num"], cls["rev"], cls["kind"], cls["code"], cls["disc_folder"], cls["conf"], cls["basis"],
                    cls["flags"], now, now))
        self._count("new_files")
        if q:
            self._count("qhashed")

    def _qhashes(self, root: dict, drel: str, ents: list) -> dict:
        def one(e: Ent):
            try:
                head, tail = self.fs.read_edges(_join(root["path"], f"{drel}/{e.name}" if drel else e.name), e.size)
            except OSError:
                return None
            return qhash_of(e.size, head, tail)
        if len(ents) > 1 and self._pool is not None:
            vals = list(self._pool.map(one, ents))
        else:
            vals = [one(e) for e in ents]
        out = {}
        for e, v in zip(ents, vals):
            if v is None:
                self._count("qhash_errors")
            else:
                out[e.name] = v
        return out


def _unstale(flags) -> str:
    """The flags of a row without the `stale` mark a live look put on it (a listing has now seen the file unchanged)."""
    return ",".join(x for x in str(flags or "").split(",") if x and x != "stale")


def _join(base: str, rel: str) -> str:
    return os.path.join(base, *rel.split("/")) if rel else base


def _parent_rel(rel: str) -> str:
    return rel.rpartition("/")[0]


def _like_prefix(rel_key: str) -> str:
    esc = rel_key.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return (esc + "/" if esc else "") + "%"


def _ref_tuple(ref) -> tuple | None:
    """A reference argument -> (TYPE, DISC, number): a tuple, 'SD-MEC-0046', 'sd mec 46' or text that names one."""
    if isinstance(ref, (tuple, list)) and len(ref) == 3:
        try:
            return (str(ref[0]).upper(), str(ref[1]).upper(), int(ref[2]))
        except (TypeError, ValueError):
            return None
    s = str(ref or "").strip()
    m = re.fullmatch(r"([A-Za-z]{2,4})[-_ ]+([A-Za-z]{2,4})[-_ ]+0*(\d{1,5})", s)
    if m:
        t = m.group(1).upper()
        return (TX.FR._TYPE_ALIAS.get(t, t), m.group(2).upper(), int(m.group(3)))
    refs = _refs_of(s)
    return refs[0] if refs else None


# ---------------------------------------------------------------- the hasher
class Hasher:
    """Full sha256 of the files that matter, within a byte budget. Priority: a reference with cs / rc / submitted, then any
    other file with a reference, then everything else (all of it inside the working hours). A PDF up to PAGES_MAX_BYTES is read once: hash and
    page count together. Files over max_hash_bytes are never read."""

    def __init__(self, db: sqlite3.Connection, fs=None, clock=time.time, log=lambda m: None, lock: FileLock | None = None,
                 max_hash_bytes: int = MAX_HASH_BYTES, pages_max: int = PAGES_MAX_BYTES):
        self.db, self.fs, self.clock, self.log, self.lock = db, fs or RealFs(), clock, log, lock
        self.max_hash, self.pages_max = max_hash_bytes, pages_max

    def _open(self, hours, any_hour: bool, t0: float) -> bool:
        return any_hour or in_hours(hours or DEFAULT_HOURS, t0)

    def _reprobe(self, c: dict) -> None:
        """A root marked online=0 (one network blip) must not stall hashing until the next crawl: at the start of a run each
        such root is probed again (is it a directory, plus one stat). Back: online=1, last_ok_at set, and its files are
        hashed in this run. Still down (or the probe fails in any way): nothing changes."""
        db = self.db
        for r in db.execute("SELECT id, path FROM roots WHERE active=1 AND online=0").fetchall():
            try:
                back = bool(self.fs.isdir(r["path"])) and self.fs.stat_mtime(r["path"]) is not None
            except OSError:
                back = False
            c["probed_offline"] = c.get("probed_offline", 0) + 1
            if back:
                db.execute("UPDATE roots SET online=1, last_ok_at=? WHERE id=?", (self.clock(), r["id"]))
                c["back_online"] = c.get("back_online", 0) + 1
        db.commit()

    def run(self, budget_bytes: int = HASH_BUDGET_BYTES, budget_s: float = 300.0, retry_errors: bool = False,
            limit: int | None = None, hours=DEFAULT_HOURS, any_hour: bool = False) -> dict:
        """Fail closed like the crawler: only inside the working hours unless any_hour=True; stops when they end mid-run.
        Every file is committed on its own, so the crawler (another process) is never locked out for long."""
        t0, db = self.clock(), self.db
        if not self._open(hours, any_hour, t0):
            return {"outside_hours": 1}
        c = {"hashed": 0, "bytes": 0, "errors": 0, "missing": 0, "pages_read": 0, "dup_blobs": 0, "moved": 0, "offline": 0,
             "skipped": 0}
        self._reprobe(c)
        if retry_errors:
            db.execute("UPDATE files SET hash_state='pending', hash_err=0 WHERE hash_state='error' AND present=1")
        db.execute("UPDATE files SET hash_state='skipped' WHERE hash_state='pending' AND size>?", (self.max_hash,))
        db.commit()
        prio = ("CASE WHEN f.ref_key IS NOT NULL AND f.kind IN (%s) THEN 0 WHEN f.ref_key IS NOT NULL THEN 1 ELSE 2 END"
                % ",".join("'%s'" % k for k in KIND_PRIORITY))
        done_ids: set = set()
        fails, failed_roots = 0, set()

        def go() -> bool:
            if self.lock:
                self.lock.beat()
                if not self.lock.held:
                    c["lock_lost"] = 1
                    return False
            if not self._open(hours, any_hour, self.clock()):
                c["window_closed"] = 1
                return False
            return (c["bytes"] < budget_bytes and self.clock() - t0 < budget_s
                    and (limit is None or c["hashed"] < limit))
        while go():
            rows = db.execute(
                f"SELECT f.id, f.size, f.mtime, f.ext, f.name, f.dir_id, f.root_id, d.rel, r.path AS root_path, r.online, "
                f"{prio} AS prio FROM files f JOIN dirs d ON d.id=f.dir_id JOIN roots r ON r.id=f.root_id "
                "WHERE f.present=1 AND f.hash_state='pending' AND f.source='server' AND r.active=1 "
                "ORDER BY prio, f.mtime DESC, f.id LIMIT ?",
                (len(done_ids) + 16,)).fetchall()
            rows = [r for r in rows if r["id"] not in done_ids]
            if not rows:
                break
            for r in rows:
                if not go():
                    break
                done_ids.add(r["id"])
                if not r["online"]:
                    c["offline"] += 1
                    continue
                path = _join(r["root_path"], (r["rel"] + "/" if r["rel"] else "") + r["name"])
                res = self._one(r, path)
                if res[0] == "fail":
                    exc = res[1]
                    c["missing" if isinstance(exc, FileNotFoundError) else "errors"] += 1
                    fails += 1
                    failed_roots.add(r["root_id"])
                    if fails >= OFFLINE_AFTER_ERRORS:           # the share is failing: those rows stay pending, the root is offline
                        db.executemany("UPDATE roots SET online=0 WHERE id=?", [(x,) for x in failed_roots])
                        db.commit()
                        c["aborted_errors"] = 1
                        return self._finish(c, t0)
                    continue
                fails = 0
                failed_roots.clear()
                _, sha, size, pages, moved = res
                c["hashed"] += 1
                c["bytes"] += size
                c["moved"] += 1 if moved else 0
                c["pages_read"] += 1 if pages is not None else 0
        return self._finish(c, t0)

    def _finish(self, c: dict, t0: float) -> dict:
        self.db.commit()
        c["seconds"] = round(self.clock() - t0, 2)
        c["pending_left"] = self.db.execute(
            "SELECT COUNT(*) FROM files WHERE present=1 AND hash_state='pending'").fetchone()[0]
        self.log("fileindex hash " + " ".join(f"{k}={v}" for k, v in sorted(c.items())))
        return c

    def _one(self, r, path: str):
        """-> ("ok", sha256, size, pages|None, moved), or ("fail", exception). A vanished file (FileNotFoundError) stays
        pending (the crawler's listing decides whether it is gone); any other read error counts against the file, which
        becomes "error" only after HASH_ERR_MAX failed runs. Each file is committed on its own."""
        db = self.db
        try:
            size, mtime = self.fs.stat(path)
            pages = None
            if size <= self.pages_max:
                data = self.fs.read_bytes(path)
                sha = hashlib.sha256(data).hexdigest()
                if str(r["ext"]).lower() == "pdf":
                    pages = _page_count(data)
                head, tail = data[:EDGE], (data[max(size - EDGE, EDGE):max(size - EDGE, EDGE) + EDGE] if size > EDGE else b"")
                size = len(data)
            else:
                h = hashlib.sha256()
                for chunk in self.fs.chunks(path):
                    h.update(chunk)
                sha = h.hexdigest()
                head, tail = self.fs.read_edges(path, size)
        except OSError as e:
            if not isinstance(e, FileNotFoundError):
                db.execute("UPDATE files SET hash_err=hash_err+1, hash_state=CASE WHEN hash_err+1>=? THEN 'error' "
                           "ELSE 'pending' END WHERE id=?", (HASH_ERR_MAX, r["id"]))
                db.commit()
            return "fail", e
        moved = size != r["size"] or abs(mtime - (r["mtime"] or 0)) > 1e-6
        db.execute("INSERT OR IGNORE INTO blobs(sha256, size, pages) VALUES(?,?,?)", (sha, size, pages))
        if pages is not None:
            db.execute("UPDATE blobs SET pages=? WHERE sha256=? AND pages IS NULL", (pages, sha))
        db.execute("UPDATE files SET sha256=?, hash_state='done', hash_err=0, size=?, mtime=?, qhash=? WHERE id=?",
                   (sha, size, mtime, qhash_of(size, head, tail), r["id"]))
        v = db.execute("SELECT verdict FROM blobs WHERE sha256=?", (sha,)).fetchone()
        if v and v["verdict"]:
            db.execute("UPDATE files SET kind=?, conf=1.0, basis='classifier' WHERE id=?", (v["verdict"], r["id"]))
        db.commit()
        return "ok", sha, size, pages, moved


def _page_count(data: bytes) -> int | None:
    try:
        import pymupdf
    except ImportError:
        return None
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return int(doc.page_count)
    except Exception:
        return None


def reclassify(db: sqlite3.Connection) -> int:
    """Re-read every file's name and folders with the current rules (they grow); a classifier verdict stays. -> rows changed."""
    n = 0
    for r in db.execute("SELECT id, name FROM files WHERE source='server' AND COALESCE(name_safe,'')=''").fetchall():
        ns = safe_name(r["name"])
        if ns:
            db.execute("UPDATE files SET name_safe=? WHERE id=?", (ns, r["id"]))
    rows = db.execute("SELECT f.id, f.name, d.rel, f.kind, f.rev, f.conf, f.code, f.ref_key FROM files f "
                      "JOIN dirs d ON d.id=f.dir_id WHERE f.source='server' AND COALESCE(f.basis,'')<>'classifier'").fetchall()
    for r in rows:
        c = classify((r["rel"] + "/" if r["rel"] else "") + r["name"])
        if (c["kind"], c["rev"], c["conf"], c["code"], c["ref_key"]) != (r["kind"], r["rev"], r["conf"], r["code"], r["ref_key"]):
            db.execute("UPDATE files SET ref_key=?, ref_type=?, disc=?, num=?, rev=?, kind=?, code=?, disc_folder=?, conf=?, "
                       "basis=?, flags=? WHERE id=?", (c["ref_key"], c["ref_type"], c["disc"], c["num"], c["rev"], c["kind"],
                                                       c["code"], c["disc_folder"], c["conf"], c["basis"], c["flags"], r["id"]))
            n += 1
    db.commit()
    return n


def set_verdict(db: sqlite3.Connection, sha: str, verdict: str, basis: str = "classifier") -> int:
    """The transmittals classifier's verdict for a file's content (cover / full / full_returned ...): the kind of every
    file with that sha256, conf 1.0. -> files updated."""
    db.execute("INSERT OR IGNORE INTO blobs(sha256) VALUES(?)", (sha,))
    db.execute("UPDATE blobs SET verdict=?, verdict_basis=? WHERE sha256=?", (verdict, basis, sha))
    n = db.execute("UPDATE files SET kind=?, conf=1.0, basis='classifier' WHERE sha256=?", (verdict, sha)).rowcount
    db.commit()
    return n


# ---------------------------------------------------------------- reading: lookup, dirs_for, status
@dataclass(frozen=True)
class Hit:
    source: str
    locator: str
    kind: str
    code: str | None
    conf: float
    sha: str | None
    present: bool
    seen_at: float | None
    ref_key: str | None = None
    rev: int | None = None
    name: str = ""
    name_safe: str = ""
    path: str = ""
    root: str = ""
    disc_folder: str | None = None
    size: int | None = None
    mtime: float | None = None
    pages: int | None = None
    hash_state: str = ""
    first_seen: float | None = None
    flags: str = ""
    root_path: str = ""
    direction: str = ""
    ext: str = ""
    message_id: str = ""


_DEFAULT: dict = {"db": None}


def set_default(db_or_cfg) -> None:
    """Point lookup / dirs_for / status at a store: a path, or a config dict (resolved by settings())."""
    if isinstance(db_or_cfg, dict):
        s = settings(db_or_cfg)
        _DEFAULT["db"] = s["db"]
    else:
        _DEFAULT["db"] = Path(db_or_cfg) if db_or_cfg else None


def _db_path(db=None) -> Path | None:
    if db is not None:
        return Path(db)
    if _DEFAULT["db"] is None:
        try:
            from zevbot.config import LOCAL_CONFIG, load_config
            _DEFAULT["db"] = settings(load_config(LOCAL_CONFIG))["db"]
        except Exception:
            return None
    return _DEFAULT["db"]


@contextlib.contextmanager
def _reader(db=None):
    p = _db_path(db)
    con = None
    if p is not None and Path(p).exists():
        try:
            con = connect(p, readonly=True)
        except sqlite3.Error:
            con = None
    try:
        yield con
    finally:
        if con is not None:
            con.close()


def _hit(r) -> Hit:
    base = r["root_path"] or ""
    rel = (r["dir_rel"] + "/" if r["dir_rel"] else "") + (r["name"] or "")
    return Hit(source=r["source"], locator=r["locator"], kind=r["kind"] or "other", code=r["code"],
               conf=float(r["conf"] or 0), sha=r["sha256"], present=bool(r["present"]),
               seen_at=r["last_seen"], ref_key=r["ref_key"], rev=r["rev"], name=r["name"] or "",
               name_safe=r["name_safe"] or "", path=_join(base, rel) if base and r["source"] == "server" else "",
               root=r["root_label"] or "", disc_folder=r["disc_folder"], size=r["size"], mtime=r["mtime"],
               pages=r["pages"], hash_state=r["hash_state"] or "", first_seen=r["first_seen"], flags=r["flags"] or "",
               root_path=base, direction=r["direction"] or "", ext=(r["ext"] or "").lower(),
               message_id=r["message_id"] or "")


_HIT_SQL = ("SELECT f.*, d.rel AS dir_rel, r.path AS root_path, r.label AS root_label, b.pages AS pages "
            "FROM files f LEFT JOIN dirs d ON d.id=f.dir_id LEFT JOIN roots r ON r.id=f.root_id "
            "LEFT JOIN blobs b ON b.sha256=f.sha256 ")


def lookup(ref, rev: int | None = None, kinds=None, *, db=None, include_gone: bool = False, limit: int = 500) -> list[Hit]:
    """Every indexed file of a reference, grouped by kind, newest revision first within a kind, then higher conf, newer file;
    files of a root that is no longer configured are left out. `ref` is a tuple,
    'SD-MEC-0046' or text naming one; `kinds` a kind or a list; a gone file is returned only with include_gone."""
    t = _ref_tuple(ref)
    if t is None:
        return []
    ks = [kinds] if isinstance(kinds, str) else list(kinds or ())
    sql = _HIT_SQL + "WHERE f.ref_type=? AND f.disc=? AND f.num=? AND (r.id IS NULL OR r.active=1) "
    args: list = [t[0], t[1], t[2]]
    if rev is not None:
        sql += "AND f.rev=? "
        args.append(int(rev))
    if ks:
        sql += "AND f.kind IN (%s) " % ",".join("?" * len(ks))
        args += ks
    if not include_gone:
        sql += "AND f.present=1 "
    sql += "ORDER BY f.kind, COALESCE(f.rev,-1) DESC, f.conf DESC, f.mtime DESC LIMIT ?"
    args.append(limit)
    with _reader(db) as con:
        return [_hit(r) for r in con.execute(sql, args)] if con else []


def dirs_for(ref, *, db=None) -> list[str]:
    """The folders that hold a reference on the share, for the live scan: the reference's own folder when the path has
    one, else the folder of each file; absolute, only present ones, only from a root that is online."""
    t = _ref_tuple(ref)
    if t is None:
        return []
    out: list[str] = []
    with _reader(db) as con:
        if con is None:
            return []
        rows = con.execute("SELECT DISTINCT d.rel AS rel, r.path AS base FROM files f JOIN dirs d ON d.id=f.dir_id "
                           "JOIN roots r ON r.id=f.root_id WHERE f.ref_type=? AND f.disc=? AND f.num=? AND f.present=1 "
                           "AND d.present=1 AND r.active=1 AND r.online=1 AND f.source='server' ORDER BY d.rel",
                           t).fetchall()
    for r in rows:
        parts = r["rel"].split("/") if r["rel"] else []
        cut = len(parts)
        for i, part in enumerate(parts):
            if _refs_of(part) == (t,):
                cut = i + 1
                break
        p = _join(r["base"], "/".join(parts[:cut]))
        if p not in out:
            out.append(p)
    return out


def status(*, db=None) -> dict:
    """Counts and times only."""
    p = _db_path(db)
    if p is None or not Path(p).exists():
        return {"exists": False}
    with _reader(db) as con:
        if con is None:
            return {"exists": True, "readable": False}
        one = lambda sql, *a: con.execute(sql, a).fetchone()[0]       # noqa: E731
        roots = []
        for r in con.execute("SELECT * FROM roots ORDER BY id"):
            roots.append({"label": r["label"], "kind": r["kind"], "active": bool(r["active"]), "online": bool(r["online"]),
                          "last_ok_at": r["last_ok_at"], "last_full_at": r["last_full_at"],
                          "dirs": one("SELECT COUNT(*) FROM dirs WHERE root_id=? AND present=1", r["id"]),
                          "pending_dirs": one("SELECT COUNT(*) FROM dirs WHERE root_id=? AND present=1 AND listed_at IS NULL",
                                              r["id"]),
                          "files": one("SELECT COUNT(*) FROM files WHERE root_id=? AND present=1", r["id"])})
        kinds = {r["kind"]: r["n"] for r in con.execute(
            "SELECT kind, COUNT(*) n FROM files WHERE present=1 GROUP BY kind ORDER BY n DESC")}
        hs = {r["hash_state"]: r["n"] for r in con.execute(
            "SELECT hash_state, COUNT(*) n FROM files WHERE present=1 GROUP BY hash_state")}
        meta = {r["name"]: r["value"] for r in con.execute("SELECT name, value FROM meta")}
        return {"exists": True, "roots": roots, "dirs": sum(x["dirs"] for x in roots),
                "pending_dirs": sum(x["pending_dirs"] for x in roots), "files": one("SELECT COUNT(*) FROM files WHERE present=1"),
                "gone": one("SELECT COUNT(*) FROM files WHERE present=0"),
                "with_ref": one("SELECT COUNT(*) FROM files WHERE present=1 AND ref_key IS NOT NULL"),
                "refs": one("SELECT COUNT(DISTINCT ref_key) FROM files WHERE present=1"),
                "kinds": kinds, "hash": hs, "blobs": one("SELECT COUNT(*) FROM blobs"),
                "blobs_with_pages": one("SELECT COUNT(*) FROM blobs WHERE pages IS NOT NULL"),
                "dup_files": one("SELECT COALESCE(SUM(n-1),0) FROM (SELECT COUNT(*) n FROM files WHERE present=1 AND "
                                 "sha256 IS NOT NULL GROUP BY sha256 HAVING n>1)"),
                "last_crawl_at": float(meta["last_crawl_at"]) if meta.get("last_crawl_at") else None,
                "schema_version": int(meta.get("schema_version", 0))}


# ---------------------------------------------------------------- wire-up (B3): the index answers first, the live path is the fallback
STAT_SLOP_S = 2.0                          # a share rounds mtimes (SMB / FAT: 2 s)
VERIFY_MAX = 25                            # files re-checked at the share for one question (the ones that matter first)
WRITE_TIMEOUT_S = 3.0                      # a locked store never holds a reply: marking gives up quickly
MAIL_KINDS_RETURN = ("cs", "comment_sheet")


@dataclass
class IndexAnswer:
    """What the index said about one reference, after the files it names were looked at again.
    state: hit (the folders in `dirs` are the answer: no walk of the share) | none (the index knows nothing of it) |
    stale (a named file is gone or changed at the share: marked, the live search runs) | offline (the share cannot be
    reached to re-check) | error (the store could not be read) | disabled."""
    state: str = "none"
    dirs: list = field(default_factory=list)
    rows: int = 0
    checked: int = 0
    stale: int = 0


def _ext_of(h: "Hit") -> str:
    return h.ext or (h.name.rpartition(".")[2].lower() if "." in h.name else "")


def local_copy(h: "Hit", store_dir) -> Path | None:
    """Where the downloaded copy of a mail attachment lives (<store>/<sha[:2]>/<sha>.<ext>); None when it was never
    downloaded. Only built from the row's own hash, never from a name."""
    if h.source != "gmail" or h.hash_state != "done" or not h.sha or not store_dir or not re.fullmatch(r"[0-9a-f]{64}", h.sha):
        return None
    ext = _ext_of(h)
    if not re.fullmatch(r"[a-z0-9]{1,5}", ext):
        return None
    return Path(store_dir) / h.sha[:2] / f"{h.sha}.{ext}"


def check_hit(h: "Hit", *, stat=os.stat, store_dir=None) -> str:
    """Whether the file a row names is still there and unchanged, by a stat only: ok | gone | changed | remote (a mail
    attachment that was never downloaded: nothing to re-check) | unchecked (the stat failed in some other way)."""
    if h.source == "gmail":
        p = local_copy(h, store_dir)
        if p is None:
            return "remote"
        path, size, mtime = str(p), h.size, None
    else:
        if not h.path:
            return "unchecked"
        path, size, mtime = h.path, h.size, h.mtime
    try:
        st = stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "gone"
    except OSError:
        return "unchecked"
    if size is not None and st.st_size != size:
        return "changed"
    if mtime is not None and abs(st.st_mtime - mtime) > STAT_SLOP_S:
        return "changed"
    return "ok"


def mark_stale(db, hits, states: dict) -> int:
    """The rows a live look found gone or changed: flagged `stale`, and their folders put back in the crawler's queue (a
    re-list is what decides whether a file is gone; this never sets present=0 itself). Gives up quickly when the store is
    locked. -> rows marked."""
    todo = [h for h in hits if states.get(h.locator) in ("gone", "changed")]
    if not todo:
        return 0
    p = _db_path(db)
    if p is None or not Path(p).exists():
        return 0
    n = 0
    try:
        con = sqlite3.connect(str(p), timeout=WRITE_TIMEOUT_S)
        try:
            con.execute(f"PRAGMA busy_timeout={int(WRITE_TIMEOUT_S * 1000)}")
            for h in todo:
                row = con.execute("SELECT id, dir_id, flags FROM files WHERE locator=?", (h.locator,)).fetchone()
                if not row:
                    continue
                fl = [x for x in (row[2] or "").split(",") if x]
                if "stale" not in fl:
                    fl.append("stale")
                con.execute("UPDATE files SET flags=? WHERE id=?", (",".join(fl), row[0]))
                if row[1] is not None:
                    con.execute("UPDATE dirs SET listed_at=NULL WHERE id=?", (row[1],))
                n += 1
            con.commit()
        finally:
            con.close()
    except sqlite3.Error:
        return n
    return n


def _prio(h: "Hit") -> tuple:
    return (KIND_PRIORITY.index(h.kind) if h.kind in KIND_PRIORITY else len(KIND_PRIORITY),
            -(h.rev if h.rev is not None else -1))


def index_first(cfg: dict, ref, rev: int | None = None, *, db=None, stat=os.stat, isdir=os.path.isdir,
                log=lambda m: None) -> IndexAnswer:
    """The index asked first for one reference (`find_on_server`, the watcher): the files it lists are looked at again
    (a stat: size and mtime), and when all of them are there unchanged the folders that hold them are the answer, so the
    live walk of the share is skipped. A file that is gone or changed marks its row and returns `stale`: the existing live
    search runs. No answer, an unreachable share, a locked or broken store: also the live search. Never raises; logs counts
    only."""
    try:
        s = settings(cfg)
        path = db or s["db"]
        if not s["enabled"] or path is None:
            return IndexAnswer("disabled")
        hits = [h for h in lookup(ref, rev, db=path) if h.source == "server" and not _accounts(h.path)]   # never an Accounts path
        if not hits:
            return IndexAnswer("none")
        roots = {h.root_path for h in hits if h.root_path}
        if not roots or not all(isdir(r) for r in roots):
            log(f"fileindex wire state=offline rows={len(hits)}")
            return IndexAnswer("offline", rows=len(hits))
        states = {}
        for h in sorted(hits, key=_prio)[:VERIFY_MAX]:
            states[h.locator] = check_hit(h, stat=stat)
        bad = [k for k, v in states.items() if v in ("gone", "changed")]
        odd = [k for k, v in states.items() if v == "unchecked"]
        if bad:
            n = mark_stale(path, hits, states)
            log(f"fileindex wire state=stale rows={len(hits)} checked={len(states)} stale={len(bad)} marked={n}")
            return IndexAnswer("stale", rows=len(hits), checked=len(states), stale=len(bad))
        if odd:
            log(f"fileindex wire state=error rows={len(hits)} unchecked={len(odd)}")
            return IndexAnswer("error", rows=len(hits), checked=len(states))
        dirs = [d for d in dirs_for(ref, db=path) if not _accounts(d) and isdir(d)]
        if not dirs:
            return IndexAnswer("none", rows=len(hits), checked=len(states))
        log(f"fileindex wire state=hit rows={len(hits)} checked={len(states)} dirs={len(dirs)}")
        return IndexAnswer("hit", dirs=dirs, rows=len(hits), checked=len(states))
    except Exception as e:                                        # a locked or damaged store never breaks a reply
        log(f"fileindex wire error {type(e).__name__}")
        return IndexAnswer("error")


def pages_for(sha: str | None, size: int | None = None, *, db=None) -> int | None:
    """The page count the hasher stored for a file's sha256 (blobs.pages); None when unknown or the store cannot be read.
    With `size`, only when the blob's recorded size is the same (the file in hand is the one that was counted)."""
    if not sha:
        return None
    try:
        with _reader(db) as con:
            if con is None:
                return None
            r = con.execute("SELECT pages, size FROM blobs WHERE sha256=?", (sha,)).fetchone()
        if not r or not r[0] or (size is not None and r[1] is not None and int(r[1]) != int(size)):
            return None
        return int(r[0])
    except (sqlite3.Error, ValueError, TypeError):
        return None


def attachment_names(*, db=None) -> dict:
    """{message id: [attachment names]} of every mail attachment the index lists (for matching a mail by an attachment
    name; the names are mail text: data only)."""
    out: dict = {}
    try:
        with _reader(db) as con:
            if con is None:
                return {}
            for mid, name in con.execute("SELECT message_id, name FROM files WHERE source='gmail' AND present=1 AND "
                                         "message_id IS NOT NULL ORDER BY locator"):
                out.setdefault(mid, []).append(str(name or ""))
    except sqlite3.Error:
        return {}
    return out


def message_copies(mid: str, *, db=None, store_dir=None, stat=os.stat) -> list[dict] | None:
    """The attachments of ONE mail as the downloader stored them, when every listed attachment has a verified local copy:
    [{name, path, size, sha256, ext}] in message order; None when any is missing, not downloaded, changed, or the mail has
    none listed (the live Gmail fetch then runs unchanged). The bytes are hashed again by the caller before use."""
    if not mid or store_dir is None:
        return None
    try:
        with _reader(db) as con:
            if con is None:
                return None
            rows = con.execute(_HIT_SQL + "WHERE f.source='gmail' AND f.message_id=? ORDER BY f.locator", (mid,)).fetchall()
            m = con.execute("SELECT n_atts FROM mail_msgs WHERE message_id=?", (mid,)).fetchone()
        hits = [_hit(r) for r in rows if r["present"]]
        if not hits or m is None or m[0] is None or int(m[0]) != len(hits):      # no listing row: the set is not known complete
            return None
        out = []
        for h in hits:
            if check_hit(h, stat=stat, store_dir=store_dir) != "ok":
                return None
            out.append({"name": h.name, "path": str(local_copy(h, store_dir)), "size": h.size, "sha256": h.sha,
                        "ext": _ext_of(h)})
        return out
    except Exception:
        return None


def evidence(ref, rev: int, *, db=None) -> dict:
    """What the index holds for ONE reference and ONE exact revision, by kind: {'known': any row of the reference at all,
    'server': {kinds}, 'mail': {kinds}, 'return_mail_rows': mail attachments of kind cs / comment_sheet}. A row whose
    revision is unknown never counts for a revision."""
    out = {"known": False, "server": set(), "mail": set(), "return_mail_rows": 0, "ok": False}
    t = _ref_tuple(ref)
    if t is None:
        return out
    try:
        out["known"] = bool(lookup(t, db=db, limit=1))
        for h in lookup(t, int(rev), db=db):
            if is_stale(h):                                   # a file just found gone or changed is never named
                continue
            out["server" if h.source == "server" else "mail"].add(h.kind)
            if h.source == "gmail" and h.kind in MAIL_KINDS_RETURN:
                out["return_mail_rows"] += 1
        out["ok"] = True
    except Exception:
        pass
    return out


def is_stale(h: "Hit") -> bool:
    return "stale" in (h.flags or "").split(",")


def has_return(ev: dict, mail_return) -> bool:
    """Whether the index SHOWS a consultant return for the exact key and revision: a cs / comment-sheet file on the server,
    a mail attachment of that kind, or a return-direction mail in the mail index. Nothing else counts (a
    MASTER LOGS status is the log's word, not evidence of a file)."""
    return bool(set(ev.get("server") or ()) & set(MAIL_KINDS_RETURN) or ev.get("return_mail_rows") or mail_return)


def arrivals(ref, rev: int | None, since: float, *, db=None) -> int | None:
    """How many present server rows of this reference (its revision, or one whose revision is unknown) the crawler first
    saw after `since` (epoch): what has arrived since a watch began, with no share I/O. None when the store cannot be read."""
    t = _ref_tuple(ref)
    if t is None:
        return None
    try:
        with _reader(db) as con:
            if con is None:
                return None
            sql = ("SELECT COUNT(*) FROM files f LEFT JOIN roots r ON r.id=f.root_id WHERE f.source='server' AND "
                   "f.present=1 AND f.ref_type=? AND f.disc=? AND f.num=? AND f.first_seen>? AND (r.id IS NULL OR r.active=1) "
                   "AND (',' || COALESCE(f.flags,'') || ',') NOT LIKE '%,stale,%'")
            args: list = [t[0], t[1], t[2], float(since or 0)]
            if rev is not None:
                sql += " AND (f.rev=? OR f.rev IS NULL)"
                args.append(int(rev))
            return int(con.execute(sql, args).fetchone()[0])
    except (sqlite3.Error, ValueError, TypeError):
        return None


def is_fresh(fr: dict, now: float, max_age_s: float) -> bool:
    """Whether the server index is complete (a full pass ended), the share is online, and the last COMPLETE re-stat of every
    known folder is recent: then "nothing new in the index" is a real answer for the watcher. A crawl round that ran out of
    budget before it had stat'ed the watched folder again does not count (last_crawl_at alone proves nothing)."""
    return bool(fr.get("exists") and fr.get("full_at") and fr.get("online") and fr.get("restat_at")
                and 0 <= now - float(fr["restat_at"]) <= max_age_s)


def freshness(*, db=None) -> dict:
    """{'exists', 'full_at' (when the server was last crawled completely; None until the first full pass ends), 'ok_at'
    (the last time the share answered), 'online' (every active server root), 'crawl_at'}; counts and times only."""
    out = {"exists": False, "full_at": None, "ok_at": None, "online": True, "crawl_at": None, "restat_at": None}
    try:
        with _reader(db) as con:
            if con is None:
                return out
            roots = con.execute("SELECT online, last_ok_at, last_full_at FROM roots WHERE active=1 AND kind='server'").fetchall()
            meta = {r["name"]: r["value"] for r in con.execute("SELECT name, value FROM meta")}
        out["exists"] = bool(roots)
        if roots:
            fulls = [r["last_full_at"] for r in roots]
            out["full_at"] = None if any(f is None for f in fulls) else min(fulls)
            oks = [r["last_ok_at"] for r in roots if r["last_ok_at"]]
            out["ok_at"] = max(oks) if oks else None
            out["online"] = all(bool(r["online"]) for r in roots)
        if meta.get("last_crawl_at"):
            out["crawl_at"] = float(meta["last_crawl_at"])
        if meta.get("last_restat_at"):
            out["restat_at"] = float(meta["last_restat_at"])
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return out


# ---------------------------------------------------------------- CLI
def watched_refs(path) -> list:
    """The references somebody waits for (active / notifying watches of zevbot/watcher.py's file_watches.json): the crawler's
    hot refs. A missing or damaged file is no refs; nothing but (type, discipline, number) leaves it."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        out = []
        for v in (d.get("watches") or {}).values():
            if isinstance(v, dict) and v.get("status") in ("active", "notifying") and isinstance(v.get("ref"), (list, tuple)) \
                    and len(v["ref"]) == 3:
                t = (str(v["ref"][0]), str(v["ref"][1]), int(v["ref"][2]))
                if t not in out:
                    out.append(t)
        return out
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def _cfg(a):
    from zevbot.config import REPO, load_config
    return load_config(a.config or (REPO / "config.local.json"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.fileindex", description="complete file index (counts only)")
    ap.add_argument("mode", choices=("crawl", "hash", "status", "lookup", "reclassify"))
    ap.add_argument("ref", nargs="?", help="lookup: the reference, e.g. SD-MEC-0046")
    ap.add_argument("--config", default=None)
    ap.add_argument("--budget", type=float, default=None, help="crawl: seconds (default 600); hash: seconds (default 300)")
    ap.add_argument("--any-hour", action="store_true", help="run outside file_index.hours too (a supervised manual run)")
    ap.add_argument("--max-dirs", type=int, default=None)
    ap.add_argument("--mb", type=float, default=None, help="hash: byte budget in MB")
    ap.add_argument("--limit", type=int, default=None, help="hash: at most this many files")
    ap.add_argument("--retry-errors", action="store_true")
    ap.add_argument("--watches", default=None, help="crawl: file_watches.json; the references waited for are listed first (hot)")
    ap.add_argument("--rev", type=int, default=None)
    ap.add_argument("--kind", action="append", default=[])
    ap.add_argument("--gone", action="store_true", help="lookup: include files no longer on the share")
    ap.add_argument("--names", action="store_true", help="lookup: show the redacted name of each hit")
    a = ap.parse_args(argv)
    cfg = _cfg(a)
    s = settings(cfg)
    if s["db"] is None:
        print(json.dumps({"fileindex": {"error": "no store dir"}}))
        return 2
    if a.mode == "status":
        print(json.dumps({"fileindex": status(db=s["db"])}, default=str))
        return 0
    if a.mode == "lookup":
        if not a.ref:
            print(json.dumps({"fileindex": {"error": "lookup needs a reference"}}))
            return 2
        hits = lookup(a.ref, a.rev, a.kind or None, db=s["db"], include_gone=a.gone)
        rows = [{"kind": h.kind, "rev": h.rev, "code": h.code, "conf": h.conf, "present": h.present, "ext": h.name.rpartition(".")[2].lower(),
                 "hash": h.hash_state, "pages": h.pages, **({"name": h.name_safe} if a.names else {})} for h in hits]
        by: dict = {}
        for h in hits:
            by.setdefault(h.kind, set()).add(h.rev)
        print(json.dumps({"fileindex": {"hits": len(hits), "kinds_revs": {k: sorted(v, key=lambda x: (x is None, x)) for k, v in by.items()},
                                        "rows": rows}}, default=str))
        return 0
    if a.mode == "reclassify":
        con = connect(s["db"])
        print(json.dumps({"fileindex": {"reclassified": reclassify(con)}}))
        con.close()
        return 0
    if not s["enabled"]:
        print(json.dumps({"fileindex": {"enabled": False}}))
        return 0
    hours = s["hours"]
    if not a.any_hour and not in_hours(hours, time.time()):
        print(json.dumps({"fileindex": {"outside_hours": 1}}))          # the share is switched off at night: quiet no-op
        return 0
    s["dir"].mkdir(parents=True, exist_ok=True)
    log = lambda m: print(m, file=sys.stderr, flush=True)             # noqa: E731  (counts only)
    name = "crawler.lock" if a.mode == "crawl" else "hasher.lock"
    lock = FileLock(s["dir"] / name)
    if not lock.acquire():
        print(json.dumps({"fileindex": {"locked": True}}))
        return 0
    try:
        con = connect(s["db"])
        if a.mode == "crawl":
            if not s["roots"]:
                print(json.dumps({"fileindex": {"roots": 0, "rejected": s["rejected"]}}))
                return 0
            cr = Crawler(con, s["roots"], s["exts"], threads=s["threads"], max_hash_bytes=s["max_hash_bytes"], log=log, lock=lock,
                         deny=s["deny"])
            res = cr.run(clamp_budget(a.budget, s["crawl_budget_s"], s["max_budget_s"]), max_dirs=a.max_dirs, hours=hours,
                         hot_refs=watched_refs(a.watches) if a.watches else (),
                         any_hour=a.any_hour)
        else:
            hs = Hasher(con, max_hash_bytes=s["max_hash_bytes"], log=log, lock=lock)
            mb = min(a.mb * (1 << 20), s["hash_bytes"]) if a.mb else s["hash_bytes"]       # --mb never above the configured budget
            res = hs.run(int(mb), clamp_budget(a.budget, 300.0, s["max_budget_s"]), retry_errors=a.retry_errors,
                         limit=a.limit, hours=hours, any_hour=a.any_hour)
        con.close()
        print(json.dumps({"fileindex": res}))
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
