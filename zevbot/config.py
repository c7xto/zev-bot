"""Pilot configuration loader and id masking.

The real config lives in config.local.json (gitignored). Values from it must never be printed or
logged: use mask_id() for any id that reaches a log line.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from zevbot import names

REPO = Path(__file__).resolve().parents[1]
LOCAL_CONFIG = REPO / "config.local.json"
SESSIONS = REPO / ".sessions"
OUT = REPO / "out"
DM_SUFFIX = "@s.whatsapp.net"

DEFAULTS = {
    "bot_account_jid": "",
    "owner_jid": "",
    "allowed_senders": [],
    "allowed_recipients": [],
    "SEND_ENABLED": False,
    "DRY_RUN": True,
    "bridge": {"host": "127.0.0.1", "port": 8080},
    "bridge_data_dir": "bridge_data",       # relative to the repo root
    "max_message_age_s": 600,               # inbound and outbound expiry
    "rate_limit": {"max": 20, "window_s": 60,       # all recipients; a burst over it is held, not dropped
                   "per_recipient_max": 10, "per_recipient_window_s": 60},
    "daily_cap": 100,                       # rolling 24 h
    "held_max_age_s": 1800,                 # a held reply (pacing / rate limit, also over a restart) expires after
    "cap_notice": {"enabled": True},        # one owner line per 24 h when the cap blocks (one slot kept for it)
    "send_pacing_s": [1.0, 3.0],            # live: random gap between two sends to the same chat (held, not dropped)
    "max_reply_chars": 1000,
    "max_inbound_chars": 2000,
    "claude_timeout_s": 90,
    "linked_recheck_s": 300,
    "history_turns": 6,
    "roles": {},                            # trusted: jid -> role
    "default_role": "viewer",
    "unavailable_note": True,               # fixed text when Claude cannot answer
    "text_only_note": True,                 # fixed text for media messages
    # brain.vault.claude (off): Claude may search the knowledge vault (zevbot/brain/claude_vault.py, vault_search)
    # brain.persona.enabled (off): owner / admin answers follow the profile's Document Controller persona (zevbot/brain/persona.py)
    "brain": {"vault": {"claude": False}, "persona": {"enabled": False}},
    # the file index (zevbot/fileindex.py): downloaded mail attachments live on the big drive, never on C:. Set it in
    # config.local.json too (explicit beats a default); mail_attachments (OFF by default, like every module) lets the
    # autosync round list / download recent mail attachments after a good mail fetch.
    "file_index": {"store_dir": names.drive_data_dir("E:\\") + "\\files", "mail_attachments": False},
}


def merge(raw: dict) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    for k, v in (raw or {}).items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k] = {**cfg[k], **v}
        else:
            cfg[k] = v
    for key in ("allowed_senders", "allowed_recipients"):
        if not isinstance(cfg[key], list) or not all(isinstance(x, str) for x in cfg[key]):
            raise ValueError(f"config: {key} must be a list of JID strings")
    return cfg


def load_config(path: Path | str | None = None) -> dict:
    """Load and merge with defaults. Raises without echoing any value from the file."""
    p = Path(path) if path else LOCAL_CONFIG
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError(f"config not found: {p.name} (copy config.example.json)") from None
    except json.JSONDecodeError:
        raise ValueError(f"config {p.name} is not valid JSON") from None
    return merge(raw)


def mask_id(value) -> str:
    """'***' + at most the last 4 digits. Never returns more of an id than that."""
    digits = re.sub(r"\D", "", str(value or "").split("@", 1)[0].split(":", 1)[0])
    return "***" + digits[-4:] if digits else "***"


def is_dm_jid(jid) -> bool:
    """A plain phone-number user JID: digits@s.whatsapp.net, no device part."""
    s = str(jid or "")
    return s.endswith(DM_SUFFIX) and s[: -len(DM_SUFFIX)].isdigit()


def normalize_account_jid(jid) -> str | None:
    """'<user>[:<device>][.<agent>]@s.whatsapp.net' -> '<user>@s.whatsapp.net'; None if not a phone JID."""
    user, _, server = str(jid or "").partition("@")
    if server != "s.whatsapp.net":
        return None
    user = user.split(":", 1)[0].split(".", 1)[0]
    return user + DM_SUFFIX if user.isdigit() else None


def resolve_repo_path(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else REPO / p
