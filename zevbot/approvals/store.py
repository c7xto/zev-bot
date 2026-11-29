"""Approval state: one JSON file (lock + temp file + atomic replace), an own seen-message store, and an
append-only JSON-lines log per pass. Lives in approvals.store_dir (outside Git). Never holds image data
or signature paths.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from pathlib import Path

from zevbot.fsutil import replace_retrying

SEEN_KEEP_S = 14 * 24 * 3600


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        replace_retrying(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


class StoreBusy(RuntimeError):
    pass


class Store:
    def __init__(self, base, clock=time.time):
        self.base = Path(base)
        self.base.mkdir(parents=True, exist_ok=True)
        self.db_path = self.base / "passes.json"
        self.seen_path = self.base / "seen_ids.json"
        self.lock_path = self.base / "approvals.lock"
        self.log_dir = self.base / "log"
        self.clock = clock

    @contextlib.contextmanager
    def _lock(self):
        t0 = time.monotonic()
        while True:
            try:
                os.close(os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                with contextlib.suppress(FileNotFoundError):
                    if time.time() - os.path.getmtime(self.lock_path) > 60:   # stale lock from a crash
                        os.remove(self.lock_path)
                        continue
                if time.monotonic() - t0 > 15:
                    raise StoreBusy("approvals store is locked") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.lock_path)

    @staticmethod
    def _read_json(path: Path, empty):
        if not path.exists():
            return empty
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    @contextlib.contextmanager
    def tx(self):
        """with store.tx() as db: db['passes'][...]; db['seen'][...]  -> both saved atomically on clean exit."""
        with self._lock():
            db = self._read_json(self.db_path, {"version": 1, "passes": {}})
            db["seen"] = self._read_json(self.seen_path, {})
            yield db
            seen = db.pop("seen")
            cut = self.clock() - SEEN_KEEP_S
            seen = {k: v for k, v in seen.items() if v.get("at", 0) >= cut}
            atomic_write(self.seen_path, json.dumps(seen).encode("utf-8"))
            atomic_write(self.db_path, json.dumps(db, ensure_ascii=False, indent=1).encode("utf-8"))

    def read(self) -> dict:
        with self._lock():
            return self._read_json(self.db_path, {"version": 1, "passes": {}})

    def get(self, n) -> dict | None:
        return self.read()["passes"].get(str(n))

    # ---- append-only per-pass log ----------------------------------------------------------------------------
    def log(self, n, actor: str, event: str, detail: str = "", at: float | None = None) -> None:
        rec = {"at": round(at if at is not None else self.clock(), 3), "pass": str(n), "actor": actor,
               "event": event, "detail": str(detail)[:300]}
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / f"{n}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def events(self, n) -> list[dict]:
        p = self.log_dir / f"{n}.jsonl"
        if not p.exists():
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]


def seen_key(chat: str, message_id: str) -> str:
    """Keyed by a hash, so the seen store holds no phone numbers."""
    return hashlib.sha256(f"{chat}|{message_id}".encode("utf-8")).hexdigest()[:32]
