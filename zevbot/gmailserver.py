"""Which MCP server name the Gmail connector has in `claude -p` tool names (mcp__<server>__search_threads).

The configured name (gmail_server, default claude_ai_Gmail) is what `claude mcp list` shows ("claude.ai Gmail") with
every character outside [A-Za-z0-9_-] turned into "_". When the connector is renamed, every fetch path would call tools
that do not exist and see nothing (a silent zero, 19-24 Nov 2026), so:

  * server_from_init(stdout)   the Gmail server the child itself reports (its `init` event lists every tool);
  * from_mcp_list(text)        the same from `claude mcp list`;
  * resolve(configured, seen)  the configured name when the child sees it, else the one Gmail server it does see;
  * remember / effective       a tiny cache file: the fetch script writes what it found, every other fetch path reads
                               it (a file read, never a subprocess), so the three of them follow one rename.

Pure functions, no subprocess here, nothing about mail content.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

from zevbot import names

_TOOL = re.compile(r"^mcp__(?P<server>[A-Za-z0-9_-]+?)__(?P<tool>search_threads|get_thread)$")
_TOOL_ANY = re.compile(r"^mcp__(?P<server>[A-Za-z0-9_-]+?)__[A-Za-z_]+$")
CACHE_TTL_S = 7 * 24 * 3600


def normalize(display_name: str) -> str:
    """'claude.ai Gmail' -> 'claude_ai_Gmail' (how Claude Code builds the tool prefix)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(display_name or "").strip())


def _init_event(stdout: str) -> dict | None:
    for line in str(stdout or "").split(chr(10)):
        try:
            ev = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(ev, dict) and ev.get("type") == "system" and ev.get("subtype") == "init":
            return ev
    return None


def servers_from_init(stdout: str) -> list[str]:
    """Every server prefix that offers BOTH search_threads and get_thread in the child's init tool list, in order."""
    ev = _init_event(stdout)
    tools = ev.get("tools") if isinstance(ev, dict) and isinstance(ev.get("tools"), list) else []
    have: dict[str, set] = {}
    for t in tools:
        m = _TOOL.match(str(t))
        if m:
            have.setdefault(m["server"], set()).add(m["tool"])
    return [s for s, v in have.items() if v == {"search_threads", "get_thread"}]


def server_from_init(stdout: str, configured: str = "") -> str | None:
    """The Gmail server the child sees: the configured one when it is there, else the single other one, else None
    (none, or several and none is the configured one: never a guess)."""
    seen = servers_from_init(stdout)
    if configured and configured in seen:
        return configured
    return seen[0] if len(seen) == 1 else None


def from_mcp_list(text: str) -> list[str]:
    """Connected Gmail servers of `claude mcp list` output, as tool prefixes. A line is '<name>: <url> - <status>'."""
    out = []
    for line in str(text or "").splitlines():
        name, sep, rest = line.partition(": ")
        if not sep or " - " not in rest or "gmail" not in name.lower():
            continue
        status = rest.rsplit(" - ", 1)[1].lower()
        if "connected" in status and not any(w in status for w in ("not connected", "disconnected", "failed")):
            out.append(normalize(name))
    return out


def resolve(configured: str, seen: list[str]) -> tuple[str, str]:
    """(server to use, how): 'configured' (the child sees it), 'detected' (it sees exactly one other Gmail server),
    'unknown' (it sees none / several: keep the configured name, the caller reports a clear error)."""
    if configured in seen:
        return configured, "configured"
    if len(seen) == 1:
        return seen[0], "detected"
    return configured, "unknown"


# ---------------------------------------------------------------- the child's tool set
# every Gmail tool that writes, sends, labels, deletes or downloads (the same list zevbot/codes.py denies)
GMAIL_WRITE_TOOLS = ("send_message", "forward", "reply", "create_draft", "update_draft", "delete_draft", "create_label",
                     "update_label", "delete_label", "label_message", "label_thread", "unlabel_message",
                     "unlabel_thread", "update_message_labels", "trash_message", "trash_thread", "untrash_message",
                     "untrash_thread", "mark_message_spam", "mark_thread_spam", "unmark_message_spam",
                     "unmark_thread_spam", "apply_sensitive_message_label", "apply_sensitive_thread_label",
                     "download_gmail_attachment")


def tool_args(allowed: list[str], deny_writes: bool = True) -> list[str]:
    """`claude -p` arguments for a Gmail child. ToolSearch is its ONLY built-in tool (it reads tool schemas, no files,
    no shell): the claude.ai connectors are still connecting when the child starts, so their tools are not in the
    model's list and it wrote the call as plain text unless it could load them first (24 Nov 2026, every fetch since
    19 Nov returned nothing). Only `allowed` (Gmail read tools) may run besides it."""
    args = ["--tools", "ToolSearch", "--allowedTools", *allowed, "ToolSearch"]
    if not deny_writes:                              # the caller (zevbot/codes.py) sets its own mode and deny list
        return args
    servers = {m["server"] for m in (_TOOL_ANY.match(str(t)) for t in allowed) if m}
    deny = [f"mcp__{s}__{t}" for s in sorted(servers) for t in GMAIL_WRITE_TOOLS if f"mcp__{s}__{t}" not in allowed]
    # dontAsk: a tool that is not allowed is refused, never asked about; the Gmail write tools are denied outright
    return args + ["--permission-mode", "dontAsk"] + (["--disallowedTools", *deny] if deny else [])


def load_step(allowed: list[str]) -> str:
    """The prompt line that makes the child load the tools before it uses them."""
    return ("Before anything else: the Gmail tools may still be connecting, so call ToolSearch with query "
            f"\"select:{','.join(allowed)}\" to load them (call it again if they are not found yet). "
            "Never write a tool call or its result as text.\n")


# ---------------------------------------------------------------- the cache (read by every fetch path)
def cache_path() -> Path:
    env = names.getenv("ZEVBOT_GMAIL_SERVER_CACHE")
    return Path(env) if env else Path(tempfile.gettempdir()) / "zevbot_gmail_server.json"


def remember(configured: str, actual: str, path: Path | None = None, now: float | None = None) -> bool:
    """Write {configured: actual}; actual == configured clears the entry. True when the file was written."""
    p = Path(path) if path else cache_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    if actual and actual != configured:
        data[configured] = {"server": actual, "at": now if now is not None else time.time()}
    else:
        data.pop(configured, None)
    try:                                             # atomic: a reader never sees half a file
        tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except OSError:
        return False


def effective(configured: str, path: Path | None = None, now: float | None = None) -> str:
    """The server name to use: what the fetch script last found for this configured name (not older than a week),
    else the configured name itself. A file read; any problem reads as 'configured'."""
    p = Path(path) if path else cache_path()
    try:
        row = (json.loads(p.read_text(encoding="utf-8")) or {}).get(configured)
        if isinstance(row, dict) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(row.get("server") or "")) \
                and (now if now is not None else time.time()) - float(row.get("at") or 0) < CACHE_TTL_S:
            return str(row["server"])
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return configured
