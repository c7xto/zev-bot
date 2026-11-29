"""Read-only triage of <out>/results.*.jsonl: groups findings by (code, family) with unmasked examples (local use only;
a committed findings file carries masked ones only).

    PYTHONPATH=. python -X utf8 -m bench.qa.report [--out bench/qa/out] [--code wrong_kind] [-n 4] [--style]
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


def load(out: Path) -> list[dict]:
    rs = []
    for f in sorted(out.glob("results.*.jsonl")):
        rs += [json.loads(l) for l in f.read_text(encoding="utf8").splitlines() if l.strip()]
    from bench.qa.detect import posthoc
    for r in rs:
        extra = posthoc(r)
        if extra:
            r["findings"] = list(r["findings"]) + extra
            r["pass"] = False
    return rs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="bench/qa/out")
    ap.add_argument("--code", default="")
    ap.add_argument("--family", default="")
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--style", action="store_true")
    ap.add_argument("--full", action="store_true", help="print the bot's messages too")
    a = ap.parse_args(argv)
    rs = load(Path(a.out))
    if a.style:
        from bench.qa.run import restyle
        c, ex = Counter(), {}
        for fam, rule, det, example in restyle(rs):
            c[(fam, rule)] += 1
            ex.setdefault((fam, rule), (det, example))
        for (fam, rule), n in c.most_common():
            print(f"{n:6} {fam:12} {rule:22} {ex[(fam, rule)][0][:70]!r}")
        return 0
    by = defaultdict(list)
    for r in rs:
        if a.family and r["family"] != a.family:
            continue
        for f in r["findings"]:
            by[(f["sev"], f["code"], r["family"])].append((r, f))
    order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "HARNESS": 4}
    for (sev, code, fam), items in sorted(by.items(), key=lambda x: (order.get(x[0][0], 9), -len(x[1]))):
        if a.code and code != a.code:
            continue
        print(f"\n== {sev} {code} [{fam}] x{len(items)}")
        for r, f in items[: a.n]:
            t = r["turns"][f["turn"]] if r["turns"] else {}
            print(f"  {r['id']} role={r['role']} turn{f['turn']}: {t.get('text')!r} -> {t.get('outcome')} (exp {t.get('expect')})")
            print(f"      {f['detail']}")
            if a.full:
                for x in t.get("texts", []):
                    print("      T| " + x.replace("\n", "\n      T| "))
                for x in t.get("files", []):
                    print("      F| " + x)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
