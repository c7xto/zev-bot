"""Offline check for the "mislabelled resubmission" bug class against the REAL configured files (read-only).

    python scripts/dc_rev_slip_scan.py

A ref is affected when an email submission carries a rev label above MASTER LOGS' latest revision, that rev has no
return of its own, and a return (in MASTER LOGS or a return mail of a logged revision) is dated AFTER the submission.
Before the fix such a ref was answered as an open, unlogged revision ("not returned yet", "MASTER LOGS does not have
this revision"). The script prints COUNTS ONLY (no refs, titles or subjects): how many refs are affected, and how many
still show an open email-only revision above MASTER LOGS after the merge (must be 0).

The workbook is parsed through a byte copy, the Gmail index is opened read-only, and the discrepancy log, index cache
and topic memory go to a temporary folder (the live state is never written). Nothing is sent.
"""
from __future__ import annotations

import copy
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from zevbot.config import load_config  # noqa: E402
from zevbot.dc.service import DCService, _date, _email_date  # noqa: E402
from zevbot.dc.topic import TopicMemory  # noqa: E402


def affected(rows: list[dict], events: list[dict]) -> bool:
    """The bug condition, written independently of zevbot.dc.service.relabel_map."""
    logged = {max(int(r["rev_num"]), 0) for r in rows}
    if not logged:
        return False
    top = max(logged)
    returns = [d for r in rows if (d := _date(r.get("returned") or ""))]
    returns += [p[1] for e in events if e["direction"] == "return" and e["rev_num"] in logged and (p := _email_date(e))]
    for n in {e["rev_num"] for e in events if e["rev_num"] > top}:
        mine = [e for e in events if e["rev_num"] == n]
        if any(e["direction"] != "submission" for e in mine):
            continue
        subs = [p[1] for e in mine if (p := _email_date(e))]
        if subs and any(d > min(subs) for d in returns):
            return True
    return False


def still_open(recs: list[dict], top: int) -> bool:
    """After the merge: an email-only revision above MASTER LOGS shown as submitted and not returned, while a later
    return exists for the ref."""
    last_return = max((_date(r["returned"]) for r in recs if _date(r.get("returned") or "")), default=None)
    for r in recs:
        if r["has_log"] or r["rev_num"] <= top or r["returned"] or not r["ev"]["sub"]:
            continue
        if last_return and last_return > _date(r["ev"]["sub"]["date"]):
            return True
    return False


def main() -> int:
    cfg = copy.deepcopy(load_config(None))
    with tempfile.TemporaryDirectory(prefix="dc-scan-") as tmp:
        cfg.setdefault("paths", {})["dc_discrepancies"] = str(Path(tmp) / "discrepancies.sqlite")
        svc = DCService(cfg, memory=TopicMemory(), tmp_dir=tmp, state_dir=Path(tmp) / "state")
        q, ctx = svc._start("scan", "admin", "dc_lookup")
        if not q:
            print("MASTER LOGS not readable")
            return 1
        if not ctx["gmail"].get("fresh"):
            print("Gmail index is stale or missing: email events are not used, nothing to check")
            return 1
        keys = sorted({r["ref_key"] for r in ctx["rows"]})
        hit = left = 0
        for k in keys:
            rows = [r for r in ctx["rows"] if r["ref_key"] == k]
            if affected(rows, svc._email_events(k, ctx)):
                hit += 1
            if still_open(svc._merge(k, ctx), max(max(int(r["rev_num"]), 0) for r in rows)):
                left += 1
        print(f"refs checked: {len(keys)}")
        print(f"refs with a mislabelled resubmission answered by a later return: {hit}")
        print(f"refs still answered as an open email-only revision after the fix: {left}")
        return 0 if left == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
