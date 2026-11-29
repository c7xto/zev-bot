"""The message catalogue: the texts the bot shows, per profile, in English and Arabic (docs/zevbot/messages.md).

    from zevbot.messages import msg, words
    msg("closeout.closed", "ar", ref="HSE-1")       # the text, its {named} fields filled in
    words("noise.words.day")                        # a list of command words, both languages together

Built-in defaults ship in zevbot/messages_default.json. A profile may override any key in `messages.json`, beside its
profile.json (so the private profile folder works the same way); a profile without the file behaves as the defaults.

An entry is {"en": ..., "ar": ...}: a template string, or a list of words. Lookup for a language: profile, then
default; then the same two for English. So an entry with English only is answered in English.

A mistake (unknown key, missing field, bad template, unreadable file) raises MessageError when
ZEVBOT_STRICT_MESSAGES=1 (the unit tests set it, tests/__init__.py). Otherwise it is logged and the built-in text is
used, so the running bot never fails over wording. Log lines name keys and fields, never field values or texts.
"""
from __future__ import annotations

import json
import logging
import os
import re
import string
import threading
from pathlib import Path

from zevbot import profile as P

DEFAULT_FILE = Path(__file__).with_name("messages_default.json")
PROFILE_FILE = "messages.json"
STRICT_ENV = "ZEVBOT_STRICT_MESSAGES"
LANGS = ("en", "ar")
log = logging.getLogger("zevbot.messages")


class MessageError(Exception):
    """The catalogue or a call to it is wrong (raised only in strict mode)."""


def _strict() -> bool:
    return os.environ.get(STRICT_ENV) == "1"


def _complain(why: str) -> None:
    if _strict():
        raise MessageError(why)
    log.warning("messages: %s", why)


_lock = threading.Lock()
_defaults: dict | None = None
_overrides: dict[Path, dict] = {}        # profile folder -> its checked messages.json


def defaults() -> dict:
    global _defaults
    if _defaults is None:
        _defaults = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))
    return _defaults


def _is_words(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x.strip() for x in v)


def _compiles(patterns: list[str]) -> bool:
    """Every pattern of a `*.rx.*` list is a regex that can stand beside the others (no leading global flag)."""
    try:
        for p in patterns:
            re.compile(f"x|{p}")
    except re.error:
        return False
    return True


def _fields_of(template: str) -> set[str]:
    """The {named} fields of a template. Only plain names: no positions, attributes, indexes or nested fields."""
    out = set()
    for _text, name, spec, _conv in string.Formatter().parse(template):
        if name is None:
            continue
        if not name.isidentifier() or "{" in (spec or ""):
            raise ValueError("only {name} fields are allowed")
        out.add(name)
    return out


def check(raw) -> tuple[dict, list[str]]:
    """(usable entries, problems) of one profile's messages.json content, against the built-in defaults."""
    good, bad = {}, []
    if not isinstance(raw, dict):
        return good, [f"{PROFILE_FILE} must hold a JSON object"]
    base = defaults()
    for key, entry in raw.items():
        if key.startswith("_"):                       # "_comment" and the like
            continue
        if key not in base:
            bad.append(f"unknown key {key!r}")
            continue
        if not isinstance(entry, dict) or not entry or set(entry) - set(LANGS):
            bad.append(f"{key!r}: expected an object with 'en' and / or 'ar'")
            continue
        wants_words = isinstance(base[key]["en"], list)
        known = set() if wants_words else set().union(*(_fields_of(t) for t in base[key].values()))
        for lang, value in entry.items():
            if wants_words:
                ok = _is_words(value) and (".rx." not in key or _compiles(value))
            else:
                try:
                    ok = isinstance(value, str) and _fields_of(value) <= known
                except ValueError:
                    ok = False
            if ok:
                good.setdefault(key, {})[lang] = value
            else:
                bad.append(f"{key!r} ({lang}): " + ("expected a list of words" if wants_words else
                                                    "not a template with this key's {fields}"))
    return good, bad


def overrides() -> dict:
    """The active profile's own entries ({} when it has no messages.json)."""
    root = P.active().root
    with _lock:
        if root not in _overrides:
            f = root / PROFILE_FILE
            try:
                good, bad = check(json.loads(f.read_text(encoding="utf-8-sig")))
            except FileNotFoundError:
                good, bad = {}, []
            except (OSError, ValueError):
                good, bad = {}, [f"{PROFILE_FILE} is not readable JSON"]
            for why in bad:
                _complain(why)
            _overrides[root] = good
        return _overrides[root]


def reset() -> None:
    """Forget what was read (tests)."""
    global _defaults
    with _lock:
        _defaults = None
        _overrides.clear()


def _candidates(key: str, lang: str):
    """The values for key, best first."""
    own, base = overrides().get(key, {}), defaults().get(key, {})
    for lg in dict.fromkeys((lang, "en")):
        for entry in (own, base):
            if lg in entry:
                yield entry[lg]


def msg(key: str, lang: str = "en", /, **fields) -> str:
    """The text of `key` in `lang` with its {named} fields filled in. Unused fields are fine (a wording may leave one
    out)."""
    template = None
    for template in _candidates(key, lang):
        if isinstance(template, str):
            try:
                return template.format(**fields)
            except KeyError as e:
                _complain(f"{key!r}: no value for field {e.args[0]!r}")
            except (ValueError, TypeError, IndexError, AttributeError):
                _complain(f"{key!r}: the template cannot be formatted")
        else:
            template = None
    if template is None:
        _complain(f"unknown key {key!r}")
        return key
    return template                      # even the built-in text needs a field the code did not give: show it as it is


def words(key: str, lang: str | None = None) -> tuple[str, ...]:
    """A list of command words. lang None: every language's words together (what a user may type)."""
    if lang is not None:
        found = next((v for v in _candidates(key, lang) if isinstance(v, list)), None)
        if found is None:
            _complain(f"unknown word list {key!r}")
        return tuple(found or ())
    own, base = overrides().get(key, {}), defaults().get(key, {})
    out = [w for lg in LANGS for w in own.get(lg, base.get(lg, ())) if isinstance(w, str)]
    if not out:
        _complain(f"unknown word list {key!r}")
    return tuple(dict.fromkeys(out))
