"""Driver registry loader: drivers.json + history_passes.json (real files live outside Git).

Read-only: the engine never writes the registry. Schema errors name the file, the record position and
the field, never a value (records hold personal data). Nothing in this module prints or logs.

drivers.json: {driver_key: {name, aliases, plate, vehicle_type, contact, family, passes, first_pass,
last_pass, last_lines, plates_seen, flags, has_cards, faces_stored, faces_missing, cards_lowres, expiry,
name_on_cards, vehicle_owner}}. history_passes.json: [{file, plate, vtype, driver, contact, material,
reason, coord, date, imgs, mtime}]. Cards: <cards_dir>/<driver_key>/<face>.(jpg|jpeg|png).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

FACES = ("dl_front", "eid_front", "vl_front", "dl_back", "eid_back", "vl_back")
CARD_EXTS = (".jpg", ".jpeg", ".png")
MAX_BYTES = 5 * 1024 * 1024        # the healthy file is about 50 KB; the legacy bot once saw it grow to hundreds of MB
PERSONAL_FIELDS = ("contact", "name_on_cards", "vehicle_owner")   # never printed, never in tool results

_STR, _LIST, _INT, _BOOL, _DICT = "a string", "a list", "an integer", "true or false", "an object"
DRIVER_SCHEMA = {
    "name": _STR, "aliases": _LIST, "plate": _STR, "vehicle_type": _STR, "contact": _STR, "family": _STR,
    "passes": _INT, "first_pass": _STR, "last_pass": _STR, "last_lines": _LIST, "plates_seen": _LIST,
    "flags": _LIST, "has_cards": _STR, "faces_stored": _LIST, "faces_missing": _LIST, "cards_lowres": _BOOL,
    "expiry": _DICT, "name_on_cards": _STR, "vehicle_owner": _STR,
}
DRIVER_REQUIRED = ("name",)
HISTORY_SCHEMA = {
    "file": _STR, "plate": _STR, "vtype": _STR, "driver": _STR, "contact": _STR, "material": _STR,
    "reason": _STR, "coord": _STR, "date": _STR, "imgs": _INT, "mtime": "a number",
}


class RegistryError(ValueError):
    """Unreadable or invalid registry file. The message never contains a value from the file."""


def _type_ok(v, kind: str) -> bool:
    if v is None:
        return True                                 # an empty field is allowed; required ones are checked apart
    if kind == _STR:
        return isinstance(v, str)
    if kind == _LIST:
        return isinstance(v, list)
    if kind == _INT:
        return isinstance(v, int) and not isinstance(v, bool)
    if kind == _BOOL:
        return isinstance(v, bool)
    if kind == _DICT:
        return isinstance(v, dict)
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _read_json(p: Path, what: str):
    try:
        if p.stat().st_size > MAX_BYTES:
            raise RegistryError(f"{what}: file is over 5 MB, refused")
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise RegistryError(f"{what}: file not found") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RegistryError(f"{what}: not valid UTF-8 JSON") from None
    except OSError as e:
        raise RegistryError(f"{what}: not readable ({type(e).__name__})") from None


def validate_drivers(data) -> list[str]:
    errs = []
    if not isinstance(data, dict):
        return ["drivers.json: must be an object keyed by driver key"]
    for i, (k, rec) in enumerate(data.items(), 1):
        where = f"drivers.json: record {i}"
        if not isinstance(k, str) or not k.strip():
            errs.append(f"{where}: key must be a non-empty string")
        if not isinstance(rec, dict):
            errs.append(f"{where}: must be an object")
            continue
        for f in DRIVER_REQUIRED:
            if not isinstance(rec.get(f), str) or not rec.get(f).strip():
                errs.append(f"{where}: '{f}' is required ({_STR})")
        for f, kind in DRIVER_SCHEMA.items():
            if f in rec and not _type_ok(rec[f], kind):
                errs.append(f"{where}: '{f}' must be {kind}")
        for f in ("aliases", "flags", "faces_stored", "faces_missing", "last_lines"):
            if isinstance(rec.get(f), list) and not all(isinstance(x, str) for x in rec[f]):
                errs.append(f"{where}: '{f}' must be a list of strings")
        for x in rec.get("plates_seen") or []:
            if not (isinstance(x, str) or (isinstance(x, dict) and isinstance(x.get("plate", ""), str))):
                errs.append(f"{where}: 'plates_seen' entries must be strings or objects with a 'plate'")
                break
        exp = rec.get("expiry")
        if isinstance(exp, dict) and not all(isinstance(v, (str, type(None))) for v in exp.values()):
            errs.append(f"{where}: 'expiry' values must be date strings")
    return errs


def validate_history(data) -> list[str]:
    if not isinstance(data, list):
        return ["history_passes.json: must be a list"]
    errs = []
    for i, row in enumerate(data, 1):
        where = f"history_passes.json: row {i}"
        if not isinstance(row, dict):
            errs.append(f"{where}: must be an object")
            continue
        for f, kind in HISTORY_SCHEMA.items():
            if f in row and not _type_ok(row[f], kind):
                errs.append(f"{where}: '{f}' must be {kind}")
    return errs


def norm_name(s) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z ]", " ", str(s or "").upper())).strip()


def iso_date(v) -> str:
    """'2026-10-01' / '01/10/2026' -> '2026-10-01'; '' when not a date."""
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return ""


@dataclass
class Registry:
    """In-memory index over the two files. Personal fields stay inside the records."""
    drivers: dict
    history: list
    cards_dir: Path | None = None
    by_name: dict = field(default_factory=dict)       # normalised name / alias / key -> set(keys)
    history_last: dict = field(default_factory=dict)  # normalised driver name -> latest ISO date

    def __post_init__(self):
        for k, rec in self.drivers.items():
            for n in [k, rec.get("name", "")] + list(rec.get("aliases") or []):
                nn = norm_name(n)
                if nn:
                    self.by_name.setdefault(nn, set()).add(k)
        for row in self.history:
            d, n = iso_date(row.get("date")), norm_name(row.get("driver"))
            if d and n and d > self.history_last.get(n, ""):
                self.history_last[n] = d

    def __len__(self):
        return len(self.drivers)

    def __repr__(self):                              # never dump records
        return f"Registry(drivers={len(self.drivers)}, history={len(self.history)})"

    def get(self, key: str) -> dict | None:
        return self.drivers.get(key)

    def last_pass(self, key: str) -> str:
        """Latest pass date (ISO) from the record, else from history; '' when unknown."""
        rec = self.drivers.get(key) or {}
        return max(iso_date(rec.get("last_pass")), self.history_last.get(norm_name(rec.get("name")), ""))

    def plates(self, key: str) -> list[tuple[str, str]]:
        """(plate, last seen ISO) for the current plate and every plate seen before."""
        rec = self.drivers.get(key) or {}
        out = [(rec.get("plate") or "", iso_date(rec.get("last_pass")))] if rec.get("plate") else []
        for x in rec.get("plates_seen") or []:
            p, when = (x, "") if isinstance(x, str) else (x.get("plate") or "", iso_date(x.get("last_seen")))
            if p and p not in [q for q, _ in out]:
                out.append((p, when))
        return out

    def card_dir(self, key: str) -> Path | None:
        if not self.cards_dir:
            return None
        base = self.cards_dir.resolve()
        d = (base / key).resolve()
        try:
            d.relative_to(base)
        except ValueError:
            return None                              # a key that escapes the cards folder is ignored
        return d if d != base and d.is_dir() else None

    def card_paths(self, key: str) -> dict:
        """face -> Path for every card face file present."""
        d, out = self.card_dir(key), {}
        if d is None:
            return out
        for face in FACES:
            for ext in CARD_EXTS:
                p = d / (face + ext)
                if p.is_file():
                    out[face] = p
                    break
        return out


def load(registry_dir: Path, cards_dir: Path | None = None) -> Registry:
    """Load and validate both files. history_passes.json is optional; drivers.json is required."""
    registry_dir = Path(registry_dir)
    drivers = _read_json(registry_dir / "drivers.json", "drivers.json")
    errs = validate_drivers(drivers)
    hp = registry_dir / "history_passes.json"
    history = _read_json(hp, "history_passes.json") if hp.exists() else []
    errs += validate_history(history)
    if errs:
        more = f" (+{len(errs) - 5} more)" if len(errs) > 5 else ""
        raise RegistryError("; ".join(errs[:5]) + more)
    return Registry(drivers=drivers, history=history, cards_dir=Path(cards_dir) if cards_dir else None)


def load_from_settings(s: dict) -> Registry:
    from zevbot.gatepass.settings import path
    cards = path(s, "cards_dir") if s.get("cards_dir") else None
    return load(path(s, "registry_dir"), cards)
