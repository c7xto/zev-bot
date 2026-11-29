"""The region pack: everything that depends on the country (emirate names and their misspellings, the ID number,
licence and registration card words, unit and filler words, plant words, the regional parts of the model prompts).

A region is a folder `regions/<code>/` with a `region.json` (docs/zevbot/region-pack.md). The active profile names it
with the key `region`; a profile without the key gets `ae`. Core code reads it through this module only:

    from zevbot import region as R
    R.get_strs("words.units")           # typed getters, as in zevbot/profile.py; values are read-only
    R.rx("id_number.search_rx")         # a compiled pattern (flags stay in the code that uses it)
    R.fill("... in <<country>>.")       # a prompt template: every <<name>> becomes prompts.<name>

Loaded and checked once per process. The region follows the profile, so the profile's ONE RULE applies: select the
config before any zevbot module that reads the profile or the region at import time.

A BAD PACK NEVER STOPS THE BOT. Gate pass modules read the pack at import time and the pilot imports them, so an
unreadable, incomplete or unknown pack does not raise there: active() gives an INERT pack (patterns that match nothing,
empty lists) and fault() says what is wrong. zevbot.gatepass.health then keeps the gate pass off.
"""
from __future__ import annotations

import functools
import json
import re
from pathlib import Path

from zevbot import profile as P
from zevbot.config import REPO

DEFAULT_REGION = "ae"
REGIONS_DIR = REPO / "regions"
REGION_FILE = "region.json"
_CODE_RE = re.compile(r"[a-z][a-z0-9_-]{0,15}")
_PART_RE = re.compile(r"<<([a-z_]+)>>")


class RegionError(P.ProfileError):
    """The region pack cannot be found or read."""


class Region(P.Profile):
    """One loaded region pack: the profile's read-only, dotted-path access."""

    def __repr__(self) -> str:
        return f"Region({self.name!r})"

    def _fail(self, path: str, why: str):
        raise P.ProfileKeyError(f"region {self.name!r}: {why}: {path!r}")


def load_region(code: str, regions_dir: Path | str | None = None) -> Region:
    """Load `<regions_dir>/<code>/region.json` (default: <repo>/regions). The code is a plain name, never a path."""
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        raise RegionError("region: invalid region code")
    root = Path(regions_dir or REGIONS_DIR) / code
    try:
        raw = json.loads((root / REGION_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RegionError(f"region {code!r} not found (expected {REGION_FILE} in its folder)") from None
    except (OSError, ValueError):
        raise RegionError(f"region {code!r}: {REGION_FILE} is not readable JSON") from None
    if not isinstance(raw, dict):
        raise RegionError(f"region {code!r}: {REGION_FILE} must hold a JSON object")
    return Region(code, root, raw)


# every key the code reads, with its kind: a pack is checked against this when it is loaded
_SCHEMA = {
    "rx": ("id_number.search_rx", "id_number.full_rx", "id_number.mrz_rx", "phone_rx", "cards.keywords_rx",
           "cards.identity_words_rx", "labels.plate_rx", "labels.expiry_rx", "labels.insurance_rx",
           "labels.registration_rx", "labels.policy_rx", "labels.plate_number_rx", "labels.plate_any_rx",
           "labels.not_registration_expiry_rx", "labels.vehicle_type_rx", "words.plant_rx", "tables.description_rx",
           "tables.item_rx", "tables.qty_rx", "tables.unit_rx", "tables.total_rx"),
    "strs": ("emirates.full", "words.units", "words.filler_en", "words.filler_ar"),
    "names": ("emirates.aliases", "emirates.short_to_full", "emirates.misreads", "emirates.arabic",
              "emirates.arabic_typed"),                                    # word -> word
    "str": ("prompts.country", "prompts.reg_card", "prompts.id_card", "prompts.id_number_format",
            "prompts.plate_label", "prompts.card_faces", "prompts.plate_example"),
}


def _check(region: Region) -> None:
    """Raise ProfileError (naming the key, never a value) unless every key the code reads is there and usable."""
    def pattern(path: str, text) -> None:
        try:
            re.compile(text)
        except (re.error, TypeError):
            region._fail(path, "not a regular expression")

    for path in _SCHEMA["rx"]:
        pattern(path, region.get_str(path))
    for path in _SCHEMA["strs"]:
        if not region.get_strs(path):
            region._fail(path, "empty list")
    for path in _SCHEMA["names"]:
        table = region.get_map(path)
        if not table or not all(isinstance(v, str) for v in table.values()):
            region._fail(path, "expected words")
    for path in _SCHEMA["str"]:
        region.get_str(path)
    for item in region.get_list("cards.kinds"):
        if not (isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str)):
            region._fail("cards.kinds", "expected [kind, pattern] pairs")
        pattern("cards.kinds", item[1])
    for pair in region.get_map("cards.face_phrases").values():
        if not (isinstance(pair, tuple) and len(pair) == 2
                and all(isinstance(g, tuple) and all(isinstance(x, str) for x in g) for g in pair)):
            region._fail("cards.face_phrases", "expected [titles, other phrases]")
    if not all(isinstance(v, (int, float)) for v in region.get_map("cards.fuzzy_lenient").values()):
        region._fail("cards.fuzzy_lenient", "expected numbers")


def _inert() -> Region:
    """Stands in for a bad pack so that imports succeed: nothing matches, every list is empty. Never used to read."""
    data: dict = {}

    def put(path: str, value) -> None:
        *parents, last = path.split(".")
        node = data
        for part in parents:
            node = node.setdefault(part, {})
        node[last] = value

    for kind, value in (("rx", "(?!)"), ("strs", []), ("names", {}), ("str", "")):
        for path in _SCHEMA[kind]:
            put(path, value)
    put("cards.kinds", [])
    put("cards.face_phrases", {})
    put("cards.fuzzy_lenient", {})
    return Region("unusable", REGIONS_DIR, data)


@functools.lru_cache(maxsize=None)
def _cached(code: str) -> tuple[Region, str | None]:
    """(the pack, None), or (the inert pack, what is wrong with it)."""
    try:
        region = load_region(code)
        _check(region)
        return region, None
    except P.ProfileError as e:
        return _inert(), str(e)
    except Exception as e:                                  # any other damage: the type only, never file content
        return _inert(), f"region pack: unusable ({type(e).__name__})"


def _state() -> tuple[Region, str | None]:
    code = P.get("region", DEFAULT_REGION)
    return _cached(code if isinstance(code, str) else "")


def active() -> Region:
    """The region of the active profile (profile key `region`, default `ae`)."""
    return _state()[0]


def fault() -> str | None:
    """What is wrong with the active region pack, None when it is fine."""
    return _state()[1]


def get_str(path: str) -> str:
    return active().get_str(path)


def get_strs(path: str) -> tuple[str, ...]:
    return active().get_strs(path)


def get_list(path: str) -> tuple:
    return active().get_list(path)


def get_map(path: str):
    return active().get_map(path)


def rx(path: str, flags: int = 0) -> re.Pattern:
    return re.compile(get_str(path), flags)


def fill(template: str) -> str:
    """`template` with every <<name>> replaced by the region's prompts.<name> (one pass; braces are left alone)."""
    parts = get_map("prompts")

    def one(m):
        value = parts.get(m.group(1))
        if not isinstance(value, str):
            raise RegionError(f"region {active().name!r}: missing prompt part: {m.group(1)!r}")
        return value

    return _PART_RE.sub(one, template)
