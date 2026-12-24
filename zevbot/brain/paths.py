"""Where the brain files live (outside Git) and how to find the real config from a worktree."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from zevbot import names

REPO = Path(__file__).resolve().parents[2]


def find_config(path: str | None = None) -> dict:
    """The config dict from --config, this checkout's config.local.json, or the main checkout's (git worktrees).

    SIDE EFFECT: when a config file is found, the process-wide config path is set to it (zevbot.profile.select_config, via
    _follow_profile), so the active project profile follows that file for the rest of the process. The profile is
    fixed per process: if another profile was already read, that one stays and a warning is logged (never raised).
    Only an explicit `path` is passed on to child processes (profile.child_env); a looked-up config is not (guarded by
    tests/test_profile_slice4.py).
    """
    cands = [Path(path)] if path else [REPO / "config.local.json"]
    if not path:
        try:
            common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=REPO, capture_output=True,
                                    text=True, timeout=10).stdout.strip()
            if common:
                cands.append((REPO / common).resolve().parent / "config.local.json")
        except (OSError, subprocess.SubprocessError):
            pass
    for c in cands:
        try:
            cfg = json.loads(c.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        _follow_profile(c, explicit=bool(path))
        return cfg
    return {}


def _follow_profile(config_file: Path, explicit: bool = False) -> None:
    """The profile follows the config file that was actually loaded (a worktree reads the main checkout's one).
    A profile already read in this process wins (zevbot/profile.py): that is logged, never raised, in a tool.
    Only an explicit --config is handed on to child processes; a config merely looked up here is not (inherit=False),
    so a tool that calls find_config() without --config builds the same MCP config as before."""
    from zevbot import profile
    try:
        profile.select_config(config_file, inherit=explicit)
    except profile.ProfileError as e:
        profile.log.warning("%s", e)


def main_checkout() -> Path:
    """The main checkout (the first worktree), also when this code runs from a linked worktree."""
    try:
        common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=REPO, capture_output=True,
                                text=True, timeout=10).stdout.strip()
        if common:
            return (REPO / common).resolve().parent
    except (OSError, subprocess.SubprocessError):
        pass
    return REPO


def state_root() -> Path:
    """The state folder (zevbot-state) next to the main checkout (found from a worktree too)."""
    main = main_checkout()
    cand = names.pick(main.parent, "state")
    if cand.is_dir():
        return cand
    for p in (REPO, *REPO.parents):
        cand = names.pick(p.parent, "state")
        if cand.is_dir() and ".claude" not in cand.parts:
            return cand
    return cand


def brain_dir(create: bool = False) -> Path:
    d = state_root() / "brain"
    if create and d.parent.is_dir():       # never create the state folder itself
        d.mkdir(exist_ok=True)
    return d


def resolve(p: str | Path | None, cfg_base: Path | None = None) -> Path | None:
    """A config path as an absolute path; a relative one is read next to the real state folder, not the worktree."""
    if not p:
        return None
    q = Path(p)
    if q.is_absolute():
        return q
    for base in (REPO, *( [cfg_base] if cfg_base else [] )):
        cand = (base / q).resolve()
        if cand.exists():
            return cand
    return (REPO / q).resolve()
