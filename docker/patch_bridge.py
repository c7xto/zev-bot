"""Patch the pinned WhatsApp bridge source for the Docker build (Linux twin of the patch step in
scripts/build_bridge_patched.ps1, which stays the single source of truth).

    python3 docker/patch_bridge.py SRC_DIR WORK_DIR [--version]

Copies the bridge's .go / .mod / .sum files and the Zev Bot patch files into WORK_DIR, then applies the source patch table
READ FROM scripts/build_bridge_patched.ps1: every target must occur exactly once or the build stops (exit 5). With
--version only the pinned whatsmeow version is printed. Standard library only. The patch id (zevbot-bridge-patch-v3)
is checked in the built binary by the Dockerfile.
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PS1 = REPO / "scripts" / "build_bridge_patched.ps1"
PATCH_DIR = REPO / "scripts" / "bridge_patch"
REQUIRED = ("zevbot_logged_out.go", "zevbot_logged_out_test.go", "zevbot_media.go", "zevbot_media_test.go",
            "zevbot_stream.go", "zevbot_stream_test.go",
            "zevbot_auth.go", "zevbot_auth_test.go")
_ROW = re.compile(r"^\s*'([^']*)'\s*=\s*'([^']*)'\s*$")
_VERSION = re.compile(r'\$WhatsmeowVersion\s*=\s*"(v\d+\.\d+\.\d+(?:-[0-9]{14}-[0-9a-f]{12})?)"')


def read_ps1(text: str) -> tuple[str, dict[str, str]]:
    """(whatsmeow version, ordered patch table) from the PowerShell build script."""
    m = _VERSION.search(text)
    if not m:
        raise SystemExit("no pinned whatsmeow version found in build_bridge_patched.ps1")
    start = text.index("$patches = [ordered]@{")
    end = text.index("\n}", start)
    table: dict[str, str] = {}
    for line in text[start:end].splitlines()[1:]:
        r = _ROW.match(line)
        if r:
            table[r.group(1)] = r.group(2)
    if len(table) < 5:
        raise SystemExit(f"patch table looks wrong ({len(table)} rows)")
    return m.group(1), table


def apply_patches(code: str, table: dict[str, str]) -> str:
    for k, v in table.items():
        n = code.count(k)
        if n != 1:
            raise SystemExit(f"REFUSED: patch target found {n} times (expected 1): {k}")      # same exit as the .ps1
        code = code.replace(k, v)
    return code


def main(argv: list[str]) -> int:
    version, table = read_ps1(PS1.read_text(encoding="utf-8"))
    if "--version" in argv:
        print(version)
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    src, work = Path(argv[0]), Path(argv[1])
    if not (src / "go.mod").is_file():
        print("REFUSED: pinned bridge source not found; run: git submodule update --init --recursive")
        return 2
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for f in src.iterdir():
        if f.is_file() and f.suffix in (".go", ".mod", ".sum"):
            shutil.copy2(f, work)
    for d in (PATCH_DIR, PATCH_DIR / "whatsmeow"):
        for f in sorted(d.glob("*.go")) if d.is_dir() else []:
            shutil.copy2(f, work)
    for f in REQUIRED:
        if not (work / f).is_file():
            print(f"REFUSED: Zev Bot patch file missing: {f}")
            return 5
    main_go = work / "main.go"
    main_go.write_text(apply_patches(main_go.read_text(encoding="utf-8"), table), encoding="utf-8", newline="")
    print(f"patched main.go: {len(table)} changes; whatsmeow {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
