"""Per-contact reply modes, set from the panel (config key `reply_modes`: jid -> mode).

    normal         the bot replies as today (the default; a contact with no entry)
    silent         the bot logs and stores the message but never replies; the owner answers personally
    commands_only  the bot replies only to explicit commands (/gp, /sync, approval and sign orders, code asks,
                   and answers to its own open cards); everything else is silent

The pilot asks `mode(jid)` before any reply is composed. The config file is re-read when it changes on disk, so a
panel change applies at once, without a restart. A damaged file keeps the last good modes. Never raises.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

NORMAL, SILENT, COMMANDS_ONLY = "normal", "silent", "commands_only"
MODES = (NORMAL, SILENT, COMMANDS_ONLY)


def parse(cfg) -> dict[str, str]:
    """{jid: mode} for the contacts that are not normal; unknown values are ignored (= normal)."""
    v = cfg.get("reply_modes") if isinstance(cfg, dict) else None
    if not isinstance(v, dict):
        return {}
    return {j: m for j, m in v.items() if isinstance(j, str) and not j.startswith("_") and m in (SILENT, COMMANDS_ONLY)}


COMMAND_WINDOW_S = 600.0      # a commands-only contact's own command keeps replies to it open this long


class ReplyModes:
    def __init__(self, cfg: dict | None = None, path: Path | str | None = None, clock=time.time,
                 held_path: Path | str | None = None):
        self.modes = parse(cfg)
        self.path = Path(path) if path else None
        self.held_path = Path(held_path) if held_path else None
        self.clock = clock
        self._mtime = None
        self._last_command: dict[str, float] = {}
        self.held: dict[str, dict] = {}            # masked label -> {"count", "last_ts"}: what was held back, no text

    def note_command(self, jid) -> None:
        if isinstance(jid, str):
            self._last_command[jid] = self.clock()

    def command_recent(self, jid, window: float = COMMAND_WINDOW_S) -> bool:
        t = self._last_command.get(jid)
        return t is not None and self.clock() - t <= window

    def note_held(self, label: str) -> None:
        """Count one message that was held back for this masked contact (never the text). Persisted for the panel."""
        h = self.held.setdefault(label, {"count": 0, "last_ts": 0})
        h["count"] += 1
        h["last_ts"] = int(self.clock())
        if self.held_path is not None:
            try:
                tmp = self.held_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.held), encoding="utf-8")
                tmp.replace(self.held_path)
            except OSError:
                pass

    def _refresh(self) -> None:
        if self.path is None:
            return
        try:
            m = self.path.stat().st_mtime_ns
            if m == self._mtime:
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._mtime = m
        self.modes = parse(data)

    def mode(self, jid) -> str:
        self._refresh()
        return self.modes.get(jid, NORMAL) if isinstance(jid, str) else NORMAL
