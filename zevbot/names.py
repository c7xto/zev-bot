"""Deployment names: the product is Zev Bot, and the folders / tasks / env vars carry the `zevbot` name.

Every place that needs a folder or an environment variable asks this module:

  * a folder: `<parent>/zevbot-<kind>` (state, secure, data). Nothing here creates, renames or deletes anything.
  * an environment variable: `getenv(name, *fallbacks)`, the first one that is set.

The PRIVATE folder (`zevbot-private`, next to the checkout) holds what never ships: your profile, your real
calibration cases, bench reports and the lessons log. `private_dir()` finds it, `private_path()` picks a file there.

This module imports nothing from `zevbot` (no cycles); it works from its own location.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

PRODUCT = "Zev Bot"
SLUG = "zevbot"
LEGACY_SLUG = ""            # a public install has no older product name

# folder kinds: state (runtime state, outside Git), secure (signatures), data (big file store, usually on E:)
KINDS = ("state", "secure", "data")


def dir_name(kind: str) -> str:
    return f"{SLUG}-{kind}"


def pick(parent: Path | str, kind: str) -> Path:
    """`<parent>/zevbot-<kind>`: the folder of that kind next to the checkout (it may not exist yet)."""
    return Path(parent) / dir_name(kind)


def pick_name(parent: Path | str, kind: str) -> str:
    return pick(parent, kind).name


def _code_parent() -> Path:
    return Path(__file__).resolve().parents[2]          # the folder next to the checkout (this file: <repo>/zevbot/names.py)


def state_dir(parent: Path | str | None = None) -> Path:
    return pick(parent or _code_parent(), "state")


def rel_state(*sub: str, parent: Path | str | None = None) -> str:
    """A repo-relative path string `../<state folder>/<sub...>` (forward slashes, as the config files write them)."""
    return "/".join(["..", pick_name(parent or _code_parent(), "state"), *sub])


def drive_data_dir(drive: str = "E:\\") -> str:
    """`E:\\zevbot-data` as a string."""
    return str(pick(drive, "data")).replace("/", "\\")


PRIVATE_ENV = "ZEVBOT_PRIVATE"
PRIVATE_KEY = "private_dir"          # the config key
PRIVATE_NAME = f"{SLUG}-private"     # new with the rename, so there is no old name to fall back to


def _repo() -> Path:
    return Path(__file__).resolve().parents[1]


def private_dir(cfg: dict | None = None, *, env=None, repo: Path | str | None = None) -> Path:
    """The private folder: ZEVBOT_PRIVATE, else the config key `private_dir` (of `cfg`, or of <repo>/config.local.json
    when no cfg is given), else `zevbot-private` next to the checkout. A relative value is taken from the checkout."""
    repo = Path(repo) if repo else _repo()
    v = getenv(PRIVATE_ENV, env=env)
    if not v:
        if cfg is None:
            try:
                cfg = json.loads((repo / "config.local.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cfg = None
        v = cfg.get(PRIVATE_KEY) if isinstance(cfg, dict) else None
    if not (isinstance(v, str) and v.strip()):
        return repo.parent / PRIVATE_NAME
    p = Path(v.strip())
    return p if p.is_absolute() else (repo / p).resolve()


def private_path(*parts: str, cfg: dict | None = None, env=None, repo: Path | str | None = None) -> Path:
    """`<private>/<parts>` when it exists; else `<repo>/<parts>` while that still exists (a checkout from before the
    files moved out); else the private one (a new file is created there). Nothing here creates or moves anything."""
    repo = Path(repo) if repo else _repo()
    new = private_dir(cfg, env=env, repo=repo).joinpath(*parts)
    old = repo.joinpath(*parts)
    return new if new.exists() or not old.exists() else old


def getenv(name: str, *legacy: str, default: str | None = None, env=None) -> str | None:
    """The environment variable `name`; when it is unset (or empty), the first of the `legacy` names that is set."""
    e = os.environ if env is None else env
    for n in (name, *legacy):
        v = e.get(n)
        if v:
            return v
    return default
