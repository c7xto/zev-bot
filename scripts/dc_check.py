"""Local-only Document Control check against the REAL configured files (read-only).

    python scripts/dc_check.py                 # counts only: rows indexed, refs, Gmail index age
    python scripts/dc_check.py paver "SD-..." # plus the formatted WhatsApp display for each query

Reads paths.master_logs and paths.gmail_index from config.local.json through zevbot/config.py and never
prints the paths or any other config value. The workbook is byte-copied to a temp file, parsed and the
copy deleted; the Gmail index is opened read-only. Nothing is sent, nothing calls Claude or the network.
Output can contain company data: keep it on this machine, never paste it into the repo or a log.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from zevbot.config import load_config  # noqa: E402
from zevbot.dc.service import ADMIN, DCService  # noqa: E402
from zevbot.dc.topic import TopicMemory  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("queries", nargs="*", help="questions or references to look up")
    ap.add_argument("--config", default=None, help="config file (default config.local.json)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    svc = DCService(load_config(a.config), memory=TopicMemory())  # follow-ups stay in this run only
    t0 = time.perf_counter()
    try:
        rows = svc.master.rows()
    except Exception as e:  # no path or data in the message
        print(f"MASTER LOGS: not readable ({type(e).__name__})")
        rows = []
    parse_s = time.perf_counter() - t0
    if rows:
        print(f"MASTER LOGS: {len(rows)} rows indexed, {len({r['ref_key'] for r in rows})} refs, "
              f"{len({r['sheet'] for r in rows})} sheets, "
              f"{'loaded from the local index cache' if svc.master.cache_hits else 'parsed'} in {parse_s:.1f} s")
    g = svc.gmail.info()
    if not g["available"]:
        print(f"Gmail index: not available ({g['reason']}) -> MASTER LOGS only")
    else:
        try:
            n = svc.gmail.count()
        except Exception:
            n = -1
        print(f"Gmail index: {n} messages, last sync {g['age_hours']:.0f} h ago -> "
              f"{'used' if g['fresh'] else 'stale (over ' + str(int(svc.gmail.max_age_hours)) + ' h), MASTER LOGS only'}")
    for q in a.queries:
        res = svc.lookup(q, ADMIN, sender="dc_check")
        print(f"\n--- {q!r} -> {res['status']} ({len(res['display'])} chars)")
        print(res["display"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
