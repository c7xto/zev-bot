"""Local-only Phase 2 submittal check against the REAL configured files (read-only).

    python scripts/submittals_check.py                # counts only: pending buckets and note kinds
    python scripts/submittals_check.py --days 30      # pending over 30 days
    python scripts/submittals_check.py --show [--all] # plus the WhatsApp displays (company data: keep local)

Reads paths.master_logs and paths.gmail_index through zevbot/config.py and never prints paths or config values.
Nothing is written: no MASTER LOGS write, no Gmail index write, no discrepancy-store write. Nothing is sent.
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
from zevbot.dc.submittals import SubmittalTracker  # noqa: E402
from zevbot.dc.topic import TopicMemory  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=14, help="pending over N days (0 = all pending)")
    ap.add_argument("--show", action="store_true", help="print the WhatsApp displays (company data)")
    ap.add_argument("--all", action="store_true", help="include the low-severity notes")
    ap.add_argument("--config", default=None, help="config file (default config.local.json)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    tr = SubmittalTracker(DCService(load_config(a.config), memory=TopicMemory()))
    t0 = time.perf_counter()
    p = tr.pending(ADMIN, a.days)
    t1 = time.perf_counter()
    d = tr.discrepancies(ADMIN, "all" if a.all else "high")
    t2 = time.perf_counter()
    print(f"pending over {a.days} days: {p['status']} in {t1 - t0:.1f} s; counts {p.get('counts', {})}")
    print(f"discrepancies: {d['status']} in {t2 - t1:.1f} s; counts {d.get('counts', {})}")
    if a.show:
        print("\n" + p["display"] + "\n\n" + d["display"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
