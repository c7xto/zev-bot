"""Sweep check (local, read-only; run by hand, not a test fixture): every submittal reference in the MASTER LOGS docs
table must resolve to the SAME record through the cover sheet paths that the DC status answer uses.

    python scripts/tx_sweep.py [--config config.local.json]

For each distinct reference key (type-discipline-number, submittal types only) that has a logged revision:
  * serve path:  zevbot.transmittals.log_revs (what a pick and a cover sheet request read) has a record for each
                 revision the docs table lists, and its full reference and title are the docs table's own;
  * pick:        the key survives key -> tuple -> key (what a numbered list stores and a pick reads);
  * topic list:  topic_refs finds the reference by the first words of its own title (the list the owner sees).
"before" is the lookup that filtered the docs `discipline` COLUMN (the live bug: "Softscape/Discovery" for a LAN key);
"after" is the current one. Prints counts and at most 10 sample keys; no titles, no mail text, nothing is written.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def legacy_log_revs(con, ref: tuple) -> set:
    """The revisions the OLD lookup found: it filtered on the discipline column."""
    rows = con.execute("select ref_key, rev_num from docs where ref_type=? and discipline=?", ref[:2]).fetchall()
    out = set()
    for key, rev in rows:
        parts = str(key or "").split("-")
        if len(parts) == 3 and parts[2].isdigit() and int(parts[2]) == ref[2] and rev is not None and int(rev) >= 0:
            out.add(int(rev))
    return out


def main(argv=None) -> int:
    from zevbot import transmittals as TX
    from zevbot.config import load_config, resolve_repo_path
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    cfg = load_config(a.config) if a.config else load_config()
    gi = Path(resolve_repo_path((cfg.get("paths") or {})["gmail_index"]))
    types = tuple(sorted(TX.SUBMITTAL_TYPES))
    with contextlib.closing(sqlite3.connect(f"file:{gi.as_posix()}?mode=ro", uri=True, timeout=5)) as con:
        rows = con.execute(f"select ref_key, ref, rev_num, title from docs where ref_type in ({','.join('?' * len(types))})",
                           types).fetchall()
        by_ref: dict = {}
        for key, full, rev, title in rows:
            parts = str(key or "").split("-")
            if len(parts) == 3 and parts[2].isdigit() and rev is not None and int(rev) >= 0:
                by_ref.setdefault((parts[0], parts[1], int(parts[2])), {}).setdefault(int(rev), []).append((full, title))
        out = {"refs_checked": len(by_ref), "before": {"serve_path_missing_revs": 0, "refs_affected": 0},
               "after": {"serve_path_missing_revs": 0, "refs_affected": 0, "wrong_record": 0, "pick_roundtrip": 0,
                         "topic_list_missing": 0}}
        samples = {"before": [], "after": []}
        for ref, revs in sorted(by_ref.items()):
            old = legacy_log_revs(con, ref)
            lost = sorted(set(revs) - old)
            if lost:
                out["before"]["serve_path_missing_revs"] += len(lost)
                out["before"]["refs_affected"] += 1
                if len(samples["before"]) < 10:
                    samples["before"].append(TX.key_of(ref))
            logged = TX.log_revs(cfg, ref)
            bad = False
            missing = sorted(set(revs) - set(logged))
            if missing:
                out["after"]["serve_path_missing_revs"] += len(missing)
                bad = True
            for rev, rec in logged.items():           # the SAME record: the docs table's full ref
                if rev in revs and str(rec.get("ref")) not in {str(f) for f, _t in revs[rev]}:
                    out["after"]["wrong_record"] += 1
                    bad = True
            if TX.ref_of_key(TX.key_of(ref)) != ref:
                out["after"]["pick_roundtrip"] += 1
                bad = True
            title = next((t for r in sorted(revs, reverse=True) for _f, t in revs[r] if t), "")
            from zevbot.dc.topic import content_words
            words = " ".join(content_words(str(title))[:3])      # the title's own content words, not "material submittal"
            if words:
                topic = TX.TopicAsk("en", words, ref[0], "")
                found = TX.topic_refs(cfg, topic)
                if found is None or ref not in {r for r, _t in found}:
                    out["after"]["topic_list_missing"] += 1
                    bad = True
            if bad:
                out["after"]["refs_affected"] += 1
                if len(samples["after"]) < 10:
                    samples["after"].append(TX.key_of(ref))
    out["samples"] = samples
    print(json.dumps(out))
    return 0 if not out["after"]["refs_affected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
