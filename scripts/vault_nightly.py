"""Nightly refresh of the knowledge vault: rebuild only what changed (incremental), then run the recall bench.

    python scripts/vault_nightly.py [--dry-run] [--config FILE] [--vault DIR] [--log FILE]

--dry-run reads every source and reports what WOULD change; it writes no note, no index and no log.
Output is counts only (never note text). Exit code 0 = built, 1 = build failed. A scheduled task for this is only
defined in scripts/vault_nightly.task.xml; nothing installs it (the owner approves that first).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zevbot import names  # noqa: E402
from zevbot.brain import paths, recall, vault  # noqa: E402


def run(cfg: dict, vault_dir: Path, dry_run: bool, log_path: Path | None = None, now=None) -> dict:
    stats = vault.build(cfg, vault_dir, dry_run=dry_run)
    out = {"at": (now or _dt.datetime.now()).isoformat(timespec="seconds"), "dry_run": dry_run,
           "written": stats["written"], "unchanged": stats["unchanged"], "removed": stats["removed"],
           "total": stats["total"], "by_type": stats["by_type"], "skipped": stats["skipped"]}
    qf = names.private_path("bench", "brain", "vault_questions.json", cfg=cfg)
    if not dry_run and qf.is_file():
        res = recall.run_bench(json.loads(qf.read_text(encoding="utf-8")), vault_dir)
        out["recall@3"] = res["recall@3"]
        out["bench_misses"] = len(res["misses"])
        vault.record_bench(vault_dir, res)
    if log_path and not dry_run:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(out) + "\n")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--config")
    ap.add_argument("--vault")
    ap.add_argument("--log")
    a = ap.parse_args(argv)
    vdir = Path(a.vault) if a.vault else vault.default_vault_dir()
    log = Path(a.log) if a.log else vdir.parent / "vault_nightly.jsonl"
    try:
        out = run(paths.find_config(a.config), vdir, a.dry_run, log)
    except Exception as e:                      # a failed night leaves the old vault in place
        print(json.dumps({"error": type(e).__name__}))
        return 1
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
