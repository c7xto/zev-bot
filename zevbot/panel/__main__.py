"""python -m zevbot.panel [--config PATH] [--port N] [--host 127.0.0.1]

Port: --port, else config `panel.port`, else 8095. State folder (password hash, sessions lockout,
backups, audit log): config `panel.state_dir`, default ../zevbot-state/panel; it must be outside
the repo. The host can only be 127.0.0.1.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot import names
from zevbot.config import LOCAL_CONFIG, REPO, SESSIONS, resolve_repo_path
from zevbot.panel.server import DEFAULT_PORT, HOST, NonLoopbackBind, Panel, make_server


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def panel_settings(cfg: dict) -> dict:
    p = cfg.get("panel") if isinstance(cfg.get("panel"), dict) else {}
    port = p.get("port", DEFAULT_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("panel.port must be a number between 1024 and 65535")
    state = resolve_repo_path(p.get("state_dir") or names.rel_state("panel"))
    if _inside(state, REPO):
        raise ValueError("panel.state_dir must be outside the repo")
    sessions = resolve_repo_path(p.get("sessions_dir")) if p.get("sessions_dir") else SESSIONS
    return {"port": port, "state_dir": state, "sessions_dir": sessions}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.panel")
    ap.add_argument("--config", default=str(LOCAL_CONFIG))
    ap.add_argument("--port", type=int)
    ap.add_argument("--host", default=HOST)
    a = ap.parse_args(argv)
    from zevbot import profile as _profile
    _profile.select_config(a.config)             # the profile follows the config this run loads (no-op under -m)
    cfg_path = Path(a.config)
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        st = panel_settings(raw if isinstance(raw, dict) else {})
    except (OSError, ValueError) as e:
        msg = str(e) if isinstance(e, ValueError) and "panel." in str(e) else f"cannot read {cfg_path.name}"
        print(f"panel: {msg}", file=sys.stderr)
        return 2
    port = a.port if a.port is not None else st["port"]
    log = lambda m: print(f"{datetime.now().isoformat(timespec='seconds')} {m}", flush=True)  # noqa: E731
    panel = Panel(cfg_path, st["state_dir"], REPO, st["sessions_dir"], port, log=log)
    try:
        srv = make_server(panel, a.host)
    except NonLoopbackBind as e:
        print(f"panel: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"panel: cannot listen on {HOST}:{port} ({type(e).__name__})", file=sys.stderr)
        return 2
    log(f"panel listening on http://{HOST}:{panel.port}/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
