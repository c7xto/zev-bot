"""Time Document Control lookups on the real data (counts and milliseconds only, never answer text).

    python scripts/dc_timing.py [--config config.local.json] [--repeat 5]

Times: a cold process-start lookup (index cache read from disk), warm lookups for a topic question
("is paver submitted?"), an MIR ref and a WIR ref, and the raw Gmail ref query.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def main(argv=None) -> int:
    from zevbot.dc.gmail import GmailIndex
    from zevbot.dc.service import DCService
    from zevbot.dc.topic import TopicMemory
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--repeat", type=int, default=5)
    a = ap.parse_args(argv)
    if a.config:
        cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    else:
        from bench.run import find_config
        cfg = find_config()
    paths = dict(cfg.get("paths") or {})
    tmp = Path(tempfile.mkdtemp(prefix="dc_timing_"))
    paths["dc_discrepancies"] = str(tmp / "disc.sqlite")

    def svc():
        return DCService({"paths": paths, "dc": cfg.get("dc") or {}}, memory=TopicMemory(), tmp_dir=str(tmp),
                         state_dir=tmp / "state")

    out = {}
    t0 = time.perf_counter()
    s = svc()
    s.lookup("is quillcell submitted?", "admin", "t")
    out["cold_first_lookup_ms"] = round((time.perf_counter() - t0) * 1000, 1)   # parses the workbook (no cache)
    t0 = time.perf_counter()
    s2 = svc()
    s2.lookup("is quillcell submitted?", "admin", "t2")
    out["new_process_cached_ms"] = round((time.perf_counter() - t0) * 1000, 1)  # what the lookup server does
    rows = s.master.rows()
    mir = next((r["ref_key"] for r in rows if r["ref_type"] == "MIR" and r["is_latest"]), None)
    wir = next((r["ref_key"] for r in rows if r["ref_type"] == "WIR" and r["is_latest"]), None)
    for name, q in (("topic_quillcell", "is quillcell submitted?"), ("mir_ref", f"status of {mir}"),
                    ("wir_ref", f"status of {wir}")):
        ts = []
        for i in range(a.repeat):
            t0 = time.perf_counter()
            s.lookup(q, "admin", f"r{i}")
            ts.append((time.perf_counter() - t0) * 1000)
        out[name + "_ms_median"] = round(statistics.median(ts), 1)
    g = GmailIndex(paths.get("gmail_index"))
    ts = []
    for _ in range(a.repeat):
        t0 = time.perf_counter()
        g.events(wir)
        ts.append((time.perf_counter() - t0) * 1000)
    out["gmail_ref_query_ms_median"] = round(statistics.median(ts), 1)
    out["gmail_rows"] = g.count()
    out["masterlogs_rows"] = len(rows)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
