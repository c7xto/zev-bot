"""File index bench (Zev Bot): counts and rates only, no names, no paths.

    python -m bench.fileindex_bench                       # a synthetic tree in a temp folder
    python -m bench.fileindex_bench --dirs 400 --files 6000
    python -m bench.fileindex_bench --root DIR --budget 60  # crawl a real folder into a temp store and report rates

WARNING: never point --root at the project share (or any office server). The bench lists every directory and reads the first
and last 64 KB of every file, and hashes files; use it on a local copy or a scratch folder only. The synthetic mode touches
nothing outside its own temp folder. The bench ignores file_index.hours (it is not the index).

Reports: crawl dirs/s and files/s (listing + name rules + quick hash), classification files/s on its own, the incremental
re-stat rate, the hasher MB/s and files/s, the index-first lookup rate (B3: rows + a stat of the files named, per reference,
and how many answered "hit" / "stale" / "none"), and the kinds distribution. Nothing is written outside the temp folder.
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import tempfile
import time
from pathlib import Path

from zevbot import fileindex as FI


def build(root: Path, dirs: int, files: int, seed: int = 7) -> None:
    rnd = random.Random(seed)
    types = ["02- Shop Drawings", "03- Material Submission", "05- Technical Submittal", "08- RFIs"]
    codes = {"02- Shop Drawings": "SD", "03- Material Submission": "MAT", "05- Technical Submittal": "TEC", "08- RFIs": "RFI"}
    made = 0
    for i in range(dirs):
        t = types[i % len(types)]
        ref = f"HVP-PLAZA-{codes[t]}-MEC-NGB-KES-{i + 1:04d}"
        n = max(1, files // dirs)
        for rev in range(max(1, n // 4)):
            base = root / t / "MEP" / "Mechanical" / ref / f"R{rev}" / "SOFT COPY"
            base.mkdir(parents=True, exist_ok=True)
            for suffix in ("", " - RC", " - C - CS", " - FI - CS"):
                if made >= files:
                    return
                (base / f"{ref}_{rev:02d}{suffix}.pdf").write_bytes(b"%PDF-1.4 " + rnd.randbytes(rnd.randint(2000, 60000)))
                made += 1


def timed(fn):
    t0 = time.perf_counter()
    out = fn()
    return out, max(time.perf_counter() - t0, 1e-6)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dirs", type=int, default=120)
    ap.add_argument("--files", type=int, default=2400)
    ap.add_argument("--root", default=None, help="crawl this existing folder instead of a synthetic tree")
    ap.add_argument("--budget", type=float, default=120.0)
    ap.add_argument("--hash-mb", type=float, default=64.0)
    a = ap.parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="fi_bench_"))
    out: dict = {}
    try:
        root = Path(a.root) if a.root else tmp / "share"
        if not a.root:
            root.mkdir()
            build(root, a.dirs, a.files)
        db = FI.connect(tmp / "fileindex" / "files.sqlite")
        cr = FI.Crawler(db, [{"path": str(root), "kind": "server", "label": "bench"}], threads=4)
        c, dt = timed(lambda: cr.run(a.budget, any_hour=True))
        out["crawl"] = {"dirs": c.get("dirs_listed", 0), "files": c.get("new_files", 0), "seconds": round(dt, 2),
                        "dirs_per_s": round(c.get("dirs_listed", 0) / dt, 1), "files_per_s": round(c.get("new_files", 0) / dt, 1),
                        "pending_dirs": c.get("pending_dirs"), "skipped": {k: v for k, v in c.items() if k.startswith("skipped")}}
        names = [r[0] for r in db.execute("SELECT name FROM files LIMIT 5000")]
        _, dt = timed(lambda: [FI.classify(n) for n in names])
        out["classify"] = {"names": len(names), "names_per_s": round(len(names) / dt)}
        db.execute("UPDATE dirs SET listed_at=listed_at-?", (FI.RESTAT_MIN_S + 10,))
        db.commit()
        c2, dt = timed(lambda: cr.run(a.budget, any_hour=True))
        out["incremental"] = {"restat": c2.get("restat", 0), "changed": c2.get("changed_dirs", 0),
                              "restat_per_s": round(c2.get("restat", 0) / dt, 1)}
        h, dt = timed(lambda: FI.Hasher(db).run(int(a.hash_mb * (1 << 20)), a.budget, any_hour=True))
        out["hash"] = {"files": h["hashed"], "mb": round(h["bytes"] / (1 << 20), 1), "pages_read": h["pages_read"],
                       "errors": h["errors"], "mb_per_s": round(h["bytes"] / (1 << 20) / dt, 1),
                       "files_per_s": round(h["hashed"] / dt, 1), "pending_left": h["pending_left"]}
        # B3: the index asked first, as a lookup does (rows read + a stat of the files they name); counts and rates only
        cfg = {"paths": {"gmail_index": str(tmp / "g.sqlite")}, "transmittals": {"server_roots": [str(root)]},
               "file_index": {"dir": str(tmp / "fileindex")}}
        refs = [(r[0], r[1], r[2]) for r in db.execute(
            "SELECT DISTINCT ref_type, disc, num FROM files WHERE ref_key IS NOT NULL AND present=1 LIMIT 300")]
        answers, dt = timed(lambda: [FI.index_first(cfg, t) for t in refs])
        states: dict = {}
        for a_ in answers:
            states[a_.state] = states.get(a_.state, 0) + 1
        out["index_first"] = {"refs": len(refs), "states": states, "refs_per_s": round(len(refs) / dt, 1),
                              "checked_files": sum(a_.checked for a_ in answers)}
        st = FI.status(db=tmp / "fileindex" / "files.sqlite")
        out["index"] = {"dirs": st["dirs"], "files": st["files"], "refs": st["refs"], "kinds": st["kinds"], "hash": st["hash"],
                        "blobs": st["blobs"], "dup_files": st["dup_files"]}
        db.close()
        print(json.dumps({"fileindex_bench": out}, indent=1))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
