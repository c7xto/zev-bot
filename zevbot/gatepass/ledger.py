"""Pass-number ledger with a reserved range, so zevbot and the previous system can issue numbers in parallel.

zevbot only issues numbers inside [start, start + block). start = gatepass.number_start, or, when that
is not set, the previous system's configured last number + 1 + gatepass.legacy_reserve (numbers left for it while both
run). Without either setting nothing is numbered (never invented). The ledger file lives outside Git;
every change is made under a lock file and written atomically (temp file + replace).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from zevbot.fsutil import replace_retrying

LOCK_TIMEOUT_S = 10.0
STALE_LOCK_S = 60.0


class LedgerError(RuntimeError):
    """Numbering not configured, range used up, or ledger unreadable. Never carries a value."""


def number_range(s: dict) -> tuple[int, int]:
    """(first, last) inclusive of zevbot's reserved range."""
    start = s.get("number_start")
    last = s.get("legacy_counter_last")
    if last is None:
        last = s.get("ava_counter_last")                       # legacy name of legacy_counter_last
    if start is None and last is not None:
        start = int(last) + 1 + int(s.get("legacy_reserve", s.get("ava_reserve")) or 0)   # ava_reserve: legacy name
    if start is None:
        raise LedgerError("pass numbering is not configured (gatepass.number_start or gatepass.legacy_counter_last)")
    start, block = int(start), int(s.get("number_block") or 0)
    if start < 1 or block < 1:
        raise LedgerError("gatepass.number_start and gatepass.number_block must be positive")
    return start, start + block - 1


class _Lock:
    def __init__(self, path: Path):
        self.path = path.with_name(path.name + ".lock")

    def __enter__(self):
        deadline = time.monotonic() + LOCK_TIMEOUT_S
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > STALE_LOCK_S:
                        self.path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise LedgerError("pass ledger is busy") from None
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via a temp file in the same folder, then replace. No partial file is ever visible."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        replace_retrying(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


class Ledger:
    def __init__(self, path: Path, first: int, last: int):
        self.path, self.first, self.last = Path(path), first, last

    @classmethod
    def from_settings(cls, s: dict) -> "Ledger":
        from zevbot.gatepass.settings import path
        first, last = number_range(s)
        return cls(path(s, "ledger_path"), first, last)

    def _read(self) -> dict:
        if not self.path.exists():
            return {"version": 1, "issued": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise LedgerError("pass ledger is not readable") from None
        if not isinstance(data, dict) or not isinstance(data.get("issued", []), list):
            raise LedgerError("pass ledger has an unexpected shape")
        return data

    def owns(self, number: int, requester_key: str) -> bool:
        """The number was issued to this requester (an EDIT revises it instead of taking a new one)."""
        try:
            data = self._read()
        except (LedgerError, OSError):
            return False
        return any(isinstance(x, dict) and int(x.get("number", 0)) == int(number) and x.get("requester") == requester_key
                   for x in data["issued"])

    def reserve(self, requester_key: str, pass_type: str, now: float | None = None) -> int:
        """Issue the next number of the reserved range and record who asked (keyed hash only)."""
        with _Lock(self.path):
            data = self._read()
            nxt = max(int(data.get("next") or 0), self.first)
            used = {int(x.get("number", 0)) for x in data["issued"] if isinstance(x, dict)}
            while nxt in used:
                nxt += 1
            if nxt > self.last:
                raise LedgerError("the reserved pass-number range is used up")
            data.update({"version": 1, "range": {"first": self.first, "last": self.last}, "next": nxt + 1})
            data["issued"].append({"number": nxt, "requester": requester_key, "type": pass_type,
                                   "ts": round(now if now is not None else time.time(), 3)})
            atomic_write_bytes(self.path, json.dumps(data, indent=1).encode("utf-8"))
            return nxt
