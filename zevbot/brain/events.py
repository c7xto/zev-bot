"""Append-only, capped event log of local-AI calls: metadata ONLY, never prompt or message text.

One JSON object per line in <brain dir>/local_calls.jsonl:
    {"ts": 1763900000.123, "site": "router|material|warmup", "outcome": "...", "ms": 412, "fallback": false}
site: where the call came from. outcome: answered | timed_out | bad_json | cooldown | ready | unreachable.
fallback: true when the caller had to use Claude (or its own rules) instead of the local answer.
The file is trimmed to the newest MAX_LINES lines once it grows past MAX_LINES + SLACK. Never raises.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from zevbot import names

FILE = "local_calls.jsonl"
MAX_LINES = 2000
SLACK = 200
SITES = ("router", "material", "warmup")
OUTCOMES = ("answered", "timed_out", "bad_json", "cooldown", "ready", "unreachable")
_lock = threading.Lock()
_counts: dict[str, int] = {}                    # path -> approximate line count (this process)


def record(path, site: str, outcome: str, ms: float, fallback: bool, now: float | None = None) -> None:
    if not path or site not in SITES or outcome not in OUTCOMES:
        return
    p = Path(path)
    line = json.dumps({"ts": round(now if now is not None else time.time(), 3), "site": site, "outcome": outcome,
                       "ms": max(0, int(ms)), "fallback": bool(fallback)}, separators=(",", ":")) + "\n"
    try:
        with _lock:
            p.parent.mkdir(parents=True, exist_ok=True)
            key = str(p)
            if key not in _counts:
                try:
                    with p.open("rb") as f:
                        _counts[key] = sum(1 for _ in f)
                except OSError:
                    _counts[key] = 0
            with p.open("a", encoding="utf-8") as f:
                f.write(line)
            _counts[key] += 1
            if _counts[key] > MAX_LINES + SLACK:
                _trim(p)
                _counts[key] = MAX_LINES
    except OSError:
        pass


def _trim(p: Path) -> None:
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-MAX_LINES:]
    tmp = p.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def clean(d) -> dict | None:
    """One event from a parsed line: only the five known fields with the right types; anything else is dropped."""
    try:
        if (d["site"] in SITES and d["outcome"] in OUTCOMES and isinstance(d["fallback"], bool)
                and isinstance(d["ms"], (int, float)) and isinstance(d["ts"], (int, float))
                and not isinstance(d["ms"], bool)):
            return {"ts": float(d["ts"]), "site": d["site"], "outcome": d["outcome"], "ms": int(d["ms"]),
                    "fallback": d["fallback"]}
    except (KeyError, TypeError):
        pass
    return None


def read(path, limit: int = MAX_LINES) -> list[dict]:
    """Newest `limit` valid events, oldest first. A missing or damaged file gives []."""
    try:
        with Path(path).open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 400 * limit))      # a line is ~90 bytes; read only the tail
            raw = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in raw[-limit:]:
        try:
            e = clean(json.loads(ln))
        except ValueError:
            continue
        if e:
            out.append(e)
    return out


def path_for(cfg: dict | None, repo) -> Path | None:
    """Where THIS run writes the call log: next to the panel's state folder when the config names one (panel.state_dir),
    else the default ../zevbot-state/brain, but only from a real checkout (a git worktree, where tests and QA runs
    happen, writes nothing, so it can never touch the live log)."""
    repo = Path(repo)
    panel = (cfg or {}).get("panel") if isinstance((cfg or {}).get("panel"), dict) else {}
    st = panel.get("state_dir")
    if st:
        p = Path(st)
        return (p if p.is_absolute() else repo / p).resolve().parent / "brain" / FILE
    if (repo / ".git").is_dir():
        return names.pick(repo.parent, "state") / "brain" / FILE
    return None
