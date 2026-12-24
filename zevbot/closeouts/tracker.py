"""The closeout tracker: SOR / NCR items in a local JSON file (outside Git), add / close / list, and the SOR -> NCR turn.

The file holds site references and short texts typed by the HSE officer: it lives in the pilot's state folder (or
`closeouts.store_path`, which must be outside the repo), never in Git. Writes are atomic (temp file + replace) under a lock,
and a file that cannot be read is moved aside, never overwritten.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from zevbot.closeouts import rules as R
from zevbot.config import REPO, resolve_repo_path

VERSION = 1
MAX_TEXT = 200
MAX_REF = 60
FILE_NAME = "closeouts.json"
_REF_OK = re.compile(r"^[A-Za-z0-9][\w./-]*$")


_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def norm_ref(ref: str) -> str:
    """The reference as stored and compared: Arabic digits as ASCII, upper case, no spaces or trailing punctuation."""
    return re.sub(r"\s+", "", str(ref or "").translate(_DIGITS)).strip(".,;:!?)(").upper()[:MAX_REF]


def settings(cfg: dict) -> dict:
    raw = cfg.get("closeouts") if isinstance(cfg.get("closeouts"), dict) else {}
    jids = raw.get("reminder_jids") if isinstance(raw.get("reminder_jids"), list) else []
    try:
        hh, mm = str(raw.get("reminder_time", "09:00")).split(":")
        at = _dt.time(int(hh), int(mm))
    except (ValueError, TypeError):
        at = _dt.time(9, 0)
    try:
        every = max(1, int(raw.get("reminder_every_days", 3)))
    except (ValueError, TypeError):
        every = 3
    try:
        items = max(1, min(40, int(raw.get("max_items", 12))))
    except (ValueError, TypeError):
        items = 12
    return {"reminders_enabled": raw.get("reminders_enabled") is True,        # default OFF
            "reminder_jids": [j for j in jids if isinstance(j, str) and j],  # default none: nothing is ever sent
            "reminder_time": at, "reminder_every_days": every, "max_items": items,
            "language": "ar" if raw.get("language") == "ar" else "en",
            "min_cap_headroom": 5, "store_path": raw.get("store_path"),
            "max_late_hours": max(1.0, float(raw["max_late_hours"])) if isinstance(raw.get("max_late_hours"), (int, float)) else 12.0}


def store_path(cfg: dict, state_dir: Path | None) -> Path:
    p = settings(cfg).get("store_path")
    if p:
        path = Path(resolve_repo_path(str(p)))
        if REPO in path.resolve().parents:
            raise ValueError("closeouts.store_path must be outside the repository")
        return path
    base = Path(state_dir) if state_dir else Path(tempfile.gettempdir())
    return base / FILE_NAME


class Store:
    """JSON file {"version", "items": {ref: item}, "reminder": {...}}; every call reads the file and every write replaces it
    atomically. One process writes it (the pilot's threads share this lock); there is no file lock for a second process."""

    def __init__(self, path: Path, log=None):
        self.path = Path(path)
        self.log = log or (lambda m: None)
        self.lock = threading.RLock()

    def load(self) -> dict:
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
                    raise ValueError("bad shape")
                data.setdefault("reminder", {})
                return data
            except FileNotFoundError:
                return {"version": VERSION, "items": {}, "reminder": {}}
            except ValueError:         # bad JSON or shape. An OSError (a sharing violation, antivirus) is NOT corruption: it raises
                try:    # keep the unreadable file for a human; start empty without overwriting it
                    aside = self.path.with_name(f"{self.path.name}.unreadable-{int(time.time())}")
                    os.replace(self.path, aside)
                    self.log("closeouts: the state file was unreadable, moved aside")
                except OSError:
                    pass
                return {"version": VERSION, "items": {}, "reminder": {}}

    def save(self, data: dict) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise


class Tracker:
    """add / close / open_items over a Store. `clock()` is epoch seconds."""

    def __init__(self, store: Store, clock=time.time):
        self.store = store
        self.clock = clock

    # ---- the SOR -> NCR turn happens here, whenever the items are read
    def _settled(self) -> dict:
        with self.store.lock:             # read-settle-write is one step: a tick on another thread cannot interleave
            data = self.store.load()
            now = self.clock()
            if any([R.settle(it, now) for it in data["items"].values() if isinstance(it, dict)]):
                self.store.save(data)
            return data

    def add(self, kind: str, ref: str, text: str = "", by: str = "", at: float | None = None) -> tuple[str, dict | None]:
        """('added' | 'exists' | 'bad_ref', item). A reference that was closed may be added again (a new occurrence). `at`: when the
        message was sent (epoch), so one received while the bot was down starts its clock then; never later than now."""
        ref = norm_ref(ref)
        if kind not in ("SOR", "NCR") or not _REF_OK.match(ref):
            return "bad_ref", None
        with self.store.lock:
            data = self._settled()
            cur = data["items"].get(ref)
            if isinstance(cur, dict) and cur.get("closed_at") is None:
                return "exists", cur
            now_ts = self.clock()
            now = R.to_dubai(min(at, now_ts) if isinstance(at, (int, float)) and at > 0 else now_ts)
            item = {"ref": ref, "kind": kind, "text": re.sub(r"\s+", " ", text or "").strip()[:MAX_TEXT],
                    "opened_at": now.isoformat(), "due_at": R.due_at(kind, now).isoformat(), "converted_at": None,
                    "closed_at": None, "by": by[:40]}
            data["items"][ref] = item
            self.store.save(data)
            return "added", item

    def close(self, ref: str) -> tuple[str, dict | None]:
        """('closed' | 'already_closed' | 'unknown', item)."""
        ref = norm_ref(ref)
        with self.store.lock:
            data = self._settled()
            cur = data["items"].get(ref)
            if not isinstance(cur, dict):
                return "unknown", None
            if cur.get("closed_at") is not None:
                return "already_closed", cur
            cur["closed_at"] = R.to_dubai(self.clock()).isoformat()
            self.store.save(data)
            return "closed", cur

    def open_items(self) -> list[dict]:
        """Open items, the most overdue / soonest due first."""
        data = self._settled()
        out = [it for it in data["items"].values() if isinstance(it, dict) and it.get("closed_at") is None]
        return sorted(out, key=lambda it: (it["due_at"], it["ref"]))

    def get(self, ref: str) -> dict | None:
        it = self._settled()["items"].get(norm_ref(ref))
        return it if isinstance(it, dict) else None
