"""Gate pass config: the top-level "gatepass" key of config.local.json, merged with safe defaults.

Every data path (registry, cards, drafts, work folder, ledger) lives OUTSIDE Git. Values are never printed.
"""
from __future__ import annotations

from pathlib import Path

from zevbot import profile as P
from zevbot.config import resolve_repo_path

DEFAULTS = {
    "registry_dir": "",            # holds drivers.json and history_passes.json (outside Git)
    "cards_dir": "",               # <cards_dir>/<driver key>/<face>.jpg|png (outside Git)
    "out_dir": "",                 # drafts: <out_dir>/<requester key>/<draft id>.pdf (outside Git)
    "work_dir": "",                # job attachments: <work_dir>/<requester key>/<photo id> (outside Git)
    "ledger_path": "",             # pass-number ledger JSON (outside Git)
    "number_start": None,          # first number of zevbot's reserved range
    "number_block": 10000,         # size of the reserved range
    "legacy_counter_last": None,   # the previous system's last issued number; used when number_start is not set
    "legacy_reserve": 1000,        # numbers left free above that counter so both can run in parallel
    "number_prefix": "GP-",
    "expired_policy": "warn",      # warn | block (expired driving licence or vehicle registration)
    "expiry_soon_days": 30,
    "ocr_min_confidence": 0.55,
    "card_plate_min_confidence": 0.85,   # plate read from a vehicle registration card: stricter than a truck photo
    "plate_clear_confidence": 0.75,      # a truck-photo plate read at least this well is valid even when the registry lacks it
    "card_new_plate_confidence": 0.6,    # the plate line of a registration card counts (with the truck photos) at this
    "id_name_confidence": 0.8,           # the name line of a driver ID card
    "default_reason": "FINISH AGREEMENT",
    "contractor_name": "",
    "scope_of_works": "",
    "coordinator_name": "",
    "consultant_name": "",
    "applied_by": "",
    "brand_left_text": P.get_str("gatepass.brand_left_text"),
    "brand_right_text": P.get_str("gatepass.brand_right_text"),
    "logo_left": "",               # optional logo image paths (outside Git); text is used when empty
    "logo_right": "",
    "max_photo_mb": 25,
    "status_limit": 10,
}

PATH_KEYS = ("registry_dir", "cards_dir", "out_dir", "work_dir", "ledger_path", "logo_left", "logo_right")


class ConfigError(ValueError):
    """A missing or invalid gatepass setting. The message names the key, never a value."""


def settings(cfg: dict | None) -> dict:
    raw = (cfg or {}).get("gatepass") or {}
    if not isinstance(raw, dict):
        raise ConfigError("config: gatepass must be an object")
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if not str(k).startswith("_")}}
    if "ava_reserve" in raw and "legacy_reserve" not in raw:       # legacy name of legacy_reserve
        s["legacy_reserve"] = raw["ava_reserve"]
    if s["expired_policy"] not in ("warn", "block"):
        raise ConfigError("config: gatepass.expired_policy must be 'warn' or 'block'")
    return s


def path(s: dict, key: str) -> Path:
    v = s.get(key)
    if not v:
        raise ConfigError(f"config: gatepass.{key} is not set")
    return resolve_repo_path(v)
