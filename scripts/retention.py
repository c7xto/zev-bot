"""The 90-day limit on driver ID photos and gate pass files (M16; zevbot/retention.py says what counts).

  python scripts/retention.py             dry run: counts and sizes per folder, nothing is changed
  python scripts/retention.py --delete    delete them; only when the config has retention.enabled true

Only counts and sizes are printed, never a file name. Nothing runs this by itself.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from zevbot import retention  # noqa: E402
from zevbot.config import merge  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="the 90-day limit on ID photos and gate pass files")
    ap.add_argument("--config", default=str(ROOT / "config.local.json"))
    ap.add_argument("--delete", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = merge(json.loads(Path(a.config).read_text(encoding="utf-8")))
        s = retention.settings(cfg)
        found = retention.Rules(cfg).scan()
    except retention.Unsafe as e:
        print(f"retention stopped, nothing changed: {e}")
        return 1
    except Exception as e:                          # the type only: a message could hold a file name
        print(f"retention failed, nothing changed: {type(e).__name__}")
        return 1
    for label in ("work", "drafts", "media"):
        files = [f for key, group in found.items() if key == label for f in group]
        note = " (received attachments: gate pass photos only, all others stay)" if label == "media" else ""
        print(f"{label}: {len(files)} files, {sum(size for _, size in files) / 1e6:.1f} MB older than {s['days']} days{note}")
    if not a.delete:
        print("dry run: nothing deleted")
        return 0
    if not s["enabled"]:
        print("retention is off (retention.enabled): nothing deleted")
        return 1
    removed, failed = retention.delete(found)
    print(f"done: {removed} deleted, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
