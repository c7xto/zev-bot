"""The active project profile: every project-specific fact (names, wording, word lists, templates) as data.

A profile is a folder `profiles/<name>/` (or any folder named by a repo-relative / absolute path) with a
`profile.json` and optional text templates beside it. A name is looked up in the repo's `profiles/` first, then in
`<private>/profiles/` (zevbot.names.private_dir: ZEVBOT_PRIVATE, config key `private_dir`, else ../zevbot-private),
where the owner's own profile lives so that it never ships. The core code reads it through this module only:

    from zevbot import profile as P
    P.get_str("bot.name_en")              # a string; a missing key or a wrong type raises, naming the profile
    P.get_strs("mail.own_domains")        # tuple of str
    P.active().text("templates/x.txt")    # a text template of the active profile

The active profile comes from the config key `profile` (a name or a path) of the config file the process
actually loads (`--config PATH`, else config.local.json) and is `demo` when the key is absent (the live bot's config names its profile), so the bot that
runs today is unchanged. ZEVBOT_DEFAULT_PROFILE changes only that "key absent" answer (a config that names a profile
still wins); the unit tests set it to `demo` (tests/__init__.py). Values are read-only: objects come back as read-only mappings, lists as tuples. A missing
key is an error (ProfileKeyError), never a silent default, so a half-written profile fails loudly at start-up.

ONE RULE: the profile is fixed per process. Core modules read it at import time (constants such as DEFAULT_HINT,
OUT_OF_SCOPE, PERSONALITY) and per call (build_prompt, identity_facts); both always see the same profile because
it cannot change once it has been read. Consequences:

  * An entry point that accepts `--config` calls `select_from_argv()` as the first thing it does when run as
    `__main__` (before importing other zevbot modules), and `select_config(path)` once it has parsed its arguments.
    select_config raises ProfileError if the profile was already read and the new config names another one.
  * use(profile) installs a profile and raises ProfileError if any profile was already read (the first read of
    active() freezes the choice). Tests that need another profile call reset() first; modules already imported
    keep the values they froze, so tests of import-time constants must reload them or run in a fresh process.

This module imports only zevbot.config and zevbot.names (no cycles) and reads the config file itself, tolerantly: a missing config
means the default profile. A `profile` key that is present but unusable (not JSON, not a non-empty string) logs
one warning (never the file content) and means the default profile.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from zevbot import names
from zevbot.config import LOCAL_CONFIG, REPO, resolve_repo_path
from zevbot.names import LEGACY_SLUG

DEFAULT_PROFILE = "demo"
PROFILES_DIR = REPO / "profiles"
PROFILE_FILE = "profile.json"
DEFAULT_ENV = "ZEVBOT_DEFAULT_PROFILE"
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MISSING = object()
log = logging.getLogger("zevbot.profile")


class ProfileError(Exception):
    """The profile cannot be found or read."""


class ProfileKeyError(ProfileError, KeyError):
    """A key the code needs is not in the profile (or is of the wrong type)."""

    def __str__(self) -> str:                      # KeyError would repr() the message
        return str(self.args[0])


def default_profile() -> str:
    """The profile used when nothing names one: ZEVBOT_DEFAULT_PROFILE when set, else DEFAULT_PROFILE."""
    return (os.environ.get(DEFAULT_ENV) or "").strip() or DEFAULT_PROFILE


def owner_profile_id(config_path: Path | str | None = None) -> str:
    """The owner's profile id for tools and tests: ZEVBOT_OWNER_PROFILE, else the `profile` key of the config, else ""."""
    v = (os.environ.get("ZEVBOT_OWNER_PROFILE") or "").strip()
    if v:
        return v
    try:
        raw = json.loads(Path(config_path or LOCAL_CONFIG).read_text(encoding="utf-8"))
        v = raw.get("profile") if isinstance(raw, dict) else ""
    except (OSError, ValueError):
        v = ""
    return v.strip() if isinstance(v, str) else ""


def _freeze(v):
    if isinstance(v, dict):
        return MappingProxyType({k: _freeze(x) for k, x in v.items()})
    if isinstance(v, list):
        return tuple(_freeze(x) for x in v)
    return v


class Profile:
    """One loaded profile: read-only, dotted-path access with typed helpers."""

    def __init__(self, name: str, root: Path, data: dict):
        self.name = name
        self.root = root
        self._data = _freeze(data)

    def __repr__(self) -> str:
        return f"Profile({self.name!r})"

    def _fail(self, path: str, why: str):
        raise ProfileKeyError(f"profile {self.name!r}: {why}: {path!r}")

    def get(self, path: str, default=_MISSING):
        """The value at a dotted path ("project.consultant_name"); `default` when given and the key is absent."""
        cur = self._data
        for part in path.split("."):
            if not isinstance(cur, Mapping) or part not in cur:
                if default is not _MISSING:
                    return default
                self._fail(path, "missing key")
            cur = cur[part]
        return cur

    def has(self, path: str) -> bool:
        marker = object()
        return self.get(path, marker) is not marker

    def _typed(self, path: str, kind, label: str):
        v = self.get(path)
        if isinstance(v, bool) and kind is not bool or not isinstance(v, kind):
            self._fail(path, f"expected {label}")
        return v

    def get_str(self, path: str) -> str:
        return self._typed(path, str, "a string")

    def get_int(self, path: str) -> int:
        return self._typed(path, int, "an integer")

    def get_float(self, path: str) -> float:
        v = self.get(path)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            self._fail(path, "expected a number")
        return float(v)

    def get_bool(self, path: str) -> bool:
        return self._typed(path, bool, "a boolean")

    def get_map(self, path: str) -> Mapping:
        return self._typed(path, Mapping, "an object")

    def get_list(self, path: str) -> tuple:
        return self._typed(path, tuple, "a list")

    def get_strs(self, path: str) -> tuple[str, ...]:
        v = self.get_list(path)
        if not all(isinstance(x, str) for x in v):
            self._fail(path, "expected a list of strings")
        return v

    def text(self, rel: str) -> str:
        """A text template stored in the profile folder (UTF-8); the path stays inside the folder."""
        p = (self.root / rel).resolve()
        root = self.root.resolve()
        if root != p and root not in p.parents:
            raise ProfileError(f"profile {self.name!r}: template path leaves the profile folder: {rel!r}")
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            raise ProfileError(f"profile {self.name!r}: template not found: {rel!r}") from None


def _private_profiles() -> Path:
    """<private>/profiles, following the config file this process loads."""
    try:
        raw = json.loads(Path(_config_path or LOCAL_CONFIG).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return names.private_dir(raw if isinstance(raw, dict) else {}, repo=REPO) / "profiles"


def find_profile_dir(name: str) -> Path | None:
    """The folder of the named profile (repo profiles/ first, then the private folder), or None when neither has it."""
    for base in (PROFILES_DIR, _private_profiles()):
        if (base / name / PROFILE_FILE).is_file():
            return base / name
    return None


def _folder_for(ref: str, profiles_dir: Path | None) -> tuple[str, Path]:
    if _NAME_RE.fullmatch(ref):
        if profiles_dir is not None:
            return ref, profiles_dir / ref
        return ref, find_profile_dir(ref) or PROFILES_DIR / ref
    if not ref or "\x00" in ref:
        raise ProfileError("profile: empty or invalid profile reference")
    p = resolve_repo_path(ref)
    return p.name, p


def load_profile(ref: str | None = None, profiles_dir: Path | str | None = None) -> Profile:
    """Load a profile from a name (under profiles_dir; default <repo>/profiles, then <private>/profiles) or a folder path
    (repo-relative or absolute)."""
    ref = (ref or default_profile()).strip()
    name, root = _folder_for(ref, Path(profiles_dir) if profiles_dir else None)
    f = root / PROFILE_FILE
    try:
        raw = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProfileError(f"profile {name!r} not found (expected {PROFILE_FILE} in its folder)") from None
    except (OSError, ValueError):
        raise ProfileError(f"profile {name!r}: {PROFILE_FILE} is not readable JSON") from None
    if not isinstance(raw, dict):
        raise ProfileError(f"profile {name!r}: {PROFILE_FILE} must hold a JSON object")
    return Profile(name, root, raw)


def configured_name(config_path: Path | str | None = None) -> str:
    """The `profile` key of the config file (default: the one select_config chose, else config.local.json).

    A missing file or key means the default profile. A file that is not JSON, or a `profile` key that is not a
    non-empty string, also means the default profile but logs a warning (no file content, no values).
    """
    p = Path(config_path or _config_path or LOCAL_CONFIG)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default_profile()
    except (OSError, ValueError):
        log.warning("profile: config %s is not readable JSON; using the default profile %r", p.name, default_profile())
        return default_profile()
    if not isinstance(raw, dict) or "profile" not in raw:
        return default_profile()
    v = raw["profile"]
    if isinstance(v, str) and v.strip():
        return v.strip()
    log.warning("profile: the `profile` key in %s is not a non-empty string; using the default profile %r",
                p.name, default_profile())
    return default_profile()


_lock = threading.Lock()
_active: Profile | None = None
_active_ref: str | None = None          # the reference _active was loaded from (None: installed with use())
_config_path: Path | None = None        # the config file this process loads (select_config), None = config.local.json
_config_inherit = False                 # True: the path came from --config / the parent's env, so children are told it


def active() -> Profile:
    """The active profile, loaded on first use and then fixed for the process."""
    global _active, _active_ref
    if _active is None:
        with _lock:
            if _active is None:
                ref = configured_name()
                _active = load_profile(ref)
                _active_ref = ref
    return _active


def select_config(config_path: Path | str | None, *, inherit: bool = True) -> None:
    """Make the profile follow the config file this process loads (None: config.local.json).

    Raises ProfileError if a profile was already read and this config names a different one.
    inherit=False records the file for THIS process only (zevbot.brain.paths.find_config looks a config up when no
    --config was given): child processes are then not told a path, so the MCP config stays byte-identical.
    """
    global _config_path, _config_inherit
    with _lock:
        new = Path(config_path) if config_path else None
        if _active is not None and _active_ref is not None:
            want = configured_name(new or LOCAL_CONFIG)
            if want != _active_ref:
                raise ProfileError(f"profile {_active_ref!r} is already in use; this config names {want!r}. "
                                   "Select the config before any other zevbot module is imported")
        same = new is not None and new == _config_path
        _config_path = new
        _config_inherit = new is not None and (inherit or (same and _config_inherit))


def select_from_argv(argv: list[str] | None = None) -> None:
    """select_config() from a `--config PATH` / `--config=PATH` found in argv (default sys.argv); no flag: unchanged."""
    args = list(sys.argv[1:] if argv is None else argv)
    for i, a in enumerate(args):
        if a == "--config" and i + 1 < len(args):
            select_config(args[i + 1])
            return
        if a.startswith("--config="):
            select_config(a.split("=", 1)[1])
            return


CONFIG_ENV = "ZEVBOT_CONFIG"        # a child process (the MCP lookup server) is told the parent's --config through this
LEGACY_CONFIG_ENV = CONFIG_ENV     # no older name in a public build (kept so the callers stay the same)


def config_path() -> Path | None:
    """The config file this process was told to load (select_config / --config), None = config.local.json."""
    return _config_path


def child_env() -> dict:
    """Environment entries that make a child process select the same profile: {ZEVBOT_CONFIG: path} when this process
    runs with a --config (or was told one by its parent), else {} (the child then reads config.local.json exactly as
    before). The path is resolved to an absolute one here, so it means the same thing in a child with another cwd."""
    if _config_path is None or not _config_inherit:
        return {}
    return {CONFIG_ENV: str(_config_path.resolve())}


def select_from_env(env=None) -> None:
    """select_config() from ZEVBOT_CONFIG, set by a parent through child_env; unset or empty: unchanged."""
    e = os.environ if env is None else env
    v = (e.get(CONFIG_ENV) or e.get(LEGACY_CONFIG_ENV) or "").strip()
    if v:
        select_config(v)


def use(profile: Profile) -> None:
    """Install a profile (tools, tests). Raises ProfileError if a profile was already read: the profile is fixed
    per process (see the module docstring); tests call reset() first."""
    global _active, _active_ref
    with _lock:
        if _active is profile:
            return
        if _active is not None:
            raise ProfileError("a profile was already read in this process; it cannot be replaced "
                               "(call use() before importing other zevbot modules)")
        _active, _active_ref = profile, None


def reset() -> None:
    """Forget the active profile and the selected config (tests only; modules already imported keep their values)."""
    global _active, _active_ref, _config_path, _config_inherit
    with _lock:
        _active = _active_ref = _config_path = None
        _config_inherit = False


def get(path: str, default=_MISSING):
    return active().get(path, default)


def get_str(path: str) -> str:
    return active().get_str(path)


def get_strs(path: str) -> tuple[str, ...]:
    return active().get_strs(path)


def notice_name() -> str:
    """bot.name_en as the owner notices spell it in running text. The original product name has always been written
    in lower case there, so a profile that keeps it reads as before; any other name is used as written."""
    name = get_str("bot.name_en")
    return name.lower() if name.lower() == LEGACY_SLUG else name


def get_map(path: str) -> Mapping:
    return active().get_map(path)


def get_int(path: str) -> int:
    return active().get_int(path)


def get_float(path: str) -> float:
    return active().get_float(path)


def rx_literal(word: str) -> str:
    """`word` as literal text inside a regex pattern that is NOT re.VERBOSE and not inside a character class: re.escape
    without the escapes of '-' and ' ' (they are plain there), so a pattern built from a profile word reads exactly as
    the hand-written literal it replaced ('aa-bb', 'two words')."""
    return re.escape(word).replace("\\-", "-").replace("\\ ", " ")


def get_list(path: str) -> tuple:
    return active().get_list(path)
