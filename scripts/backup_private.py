"""Copy the private folders (zevbot-private, zevbot-state) to a folder on another drive (M31).

  python scripts/backup_private.py --target G:\\ --init      first run: make and mark G:\\zevbot-backup, then copy
  python scripts/backup_private.py --target G:\\             copy what changed
  python scripts/backup_private.py --target G:\\ --verify    check the whole copy against the manifest
  add --dry-run to print the counts only

The target is --target, else backup.target in the config; with neither, nothing happens. Only <target>\\zevbot-backup
is used, and only when it carries this script's marker. A plain copy (no password), checked by hash; SQLite databases
go through sqlite3's backup call, so the bot can stay on. Skipped: caches, temp files, logs, links and every folder
whose name contains "Accounts". Only counts and sizes are printed, never a file name.
Beside the folders, ONE file is copied: the bot's settings (--config, when it is named config.local.json), to
repo-config\\. Nothing else from the repo, so no session or login file.
The copy FOLLOWS THE SOURCE: what is deleted there (the later 90-day driver-ID / gate-pass clean-up included) is
removed from the copy on the next run; more than 10% in one run needs --allow-delete. The source is only read.
The 90-day limit (zevbot/retention.py): with retention.usb true the copy leaves out what is past it, also while this PC
still holds it. Removals that are by that limit do not count towards the 10%.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from zevbot import onecopy, retention  # noqa: E402
from zevbot.config import merge  # noqa: E402

FOLDER, MARKER, MANIFEST, TMP = "zevbot-backup", ".zevbot-backup-marker", "manifest.json", ".zbtmp"
MAX_FILE = 4 * 1024 ** 3 - 1          # FAT32
MARGIN = 50 * 1024 ** 2
WORK = "zevbot-backup-work-"           # snapshot folders in %TEMP%
SETTINGS, SETTINGS_FILE = "repo-config", "config.local.json"    # the one file copied from outside the sources
SKIP_DIRS = {"__pycache__", "logs", "tmp", "temp", "test-tmp", "node_modules"}
SKIP_FILE = re.compile(r"(\.log(\.\d+)?|\.tmp|\.temp|\.pyc|\.part|\.zbtmp|-wal|-shm|-journal)$|^~\$", re.I)


class Stop(Exception):
    """A clear reason to stop; the message never holds a source file name."""


def long_path(p: Path) -> str:
    s = os.path.abspath(p)
    return "\\\\?\\" + s if os.name == "nt" and not s.startswith("\\\\") else s


def skip_dir(name: str) -> bool:
    n = name.lower()
    return "accounts" in n or "cache" in n or n in SKIP_DIRS


def is_link(entry) -> bool:          # symlinks and Windows junctions
    st = entry.stat(follow_symlinks=False)
    return entry.is_symlink() or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def walk(source: Path):
    """(relative posix path, absolute path, stat) of every file to copy. An unreadable folder stops the run: a
    partial listing must never look like deleted files."""
    todo = [(long_path(source), "")]
    while todo:
        folder, rel = todo.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError as e:
            raise Stop(f"a source folder could not be read ({type(e).__name__}); nothing changed") from None
        for e in entries:
            try:
                if e.is_dir():
                    if not skip_dir(e.name) and not is_link(e):
                        todo.append((e.path, f"{rel}{e.name}/"))
                elif not SKIP_FILE.search(e.name) and not is_link(e):
                    yield rel + e.name, e.path, e.stat()
            except FileNotFoundError:
                continue             # deleted while listing


def listed(sources: list[Path], settings_file: Path | None):
    """(source name, source or None, relative path, absolute path, stat) of every file to copy."""
    for source in sources:
        for rel, path, st in walk(source):
            yield source.name, source, rel, path, st
    if settings_file is not None and settings_file.is_file():
        yield SETTINGS, None, settings_file.name, long_path(settings_file), settings_file.stat()


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def is_sqlite(path: str) -> bool:
    with open(path, "rb") as f:
        return f.read(16) == b"SQLite format 3\x00"


def snapshot(path: str, to: str) -> None:
    """A consistent copy of a live database."""
    uri = Path(path.removeprefix("\\\\?\\")).as_uri() + "?mode=ro"
    src = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        dst = sqlite3.connect(to)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def put(src: str, dest: Path, digest: str) -> None:
    """Write under a temporary name, hash what landed, then rename over the old copy."""
    os.makedirs(long_path(dest.parent), exist_ok=True)
    tmp = long_path(dest) + TMP
    try:
        with open(src, "rb") as a, open(tmp, "wb") as b:
            shutil.copyfileobj(a, b, 1 << 20)
            b.flush()
            os.fsync(b.fileno())
        if sha256(tmp) != digest:
            raise OSError("hash mismatch")
        os.replace(tmp, long_path(dest))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path: Path, data: dict) -> None:
    tmp = long_path(path) + TMP
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, long_path(path))


def marked_folder(target: Path, init: bool) -> Path:
    if not target.is_dir():
        raise Stop(f"the target {target} is not there (drive not plugged in?); nothing changed")
    folder = target / FOLDER
    if (folder / MARKER).is_file():
        return folder
    if not init:
        raise Stop(f"{folder} is not a marked backup folder (another drive?); nothing changed. First time: add --init")
    if folder.exists() and any(folder.iterdir()):
        raise Stop(f"{folder} already holds other things; not marking it")
    folder.mkdir(exist_ok=True)
    (folder / MARKER).write_text("zevbot backup folder (scripts/backup_private.py)\n", encoding="ascii")
    return folder


def load_manifest(folder: Path) -> dict:
    path = folder / MANIFEST
    if not path.exists():
        return {}
    try:
        return dict(json.loads(path.read_text(encoding="utf-8"))["files"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("the manifest in the backup folder cannot be read; nothing changed") from None


def verify(folder: Path, dry_run: bool) -> int:
    files = load_manifest(folder)
    missing, different = [], []
    for rel, rec in files.items():
        try:
            if sha256(long_path(folder / rel)) != rec["sha256"]:
                different.append(rel)
        except OSError:
            missing.append(rel)
    print(f"verify: {len(files)} files in the manifest, {len(missing)} missing, {len(different)} different")
    if (missing or different) and not dry_run:        # forgotten here, so the next run copies them again
        good = {k: v for k, v in files.items() if k not in set(missing + different)}
        write_json(folder / MANIFEST, {"version": 1, "written": time.time(), "files": good})
        print("the next backup run copies those again")
    return 1 if missing or different or not files else 0


def take_snapshot(path: str, work: str) -> str:
    """One database at a time, and only with room for it on the work drive."""
    need = os.path.getsize(path) + (os.path.getsize(path + "-wal") if os.path.exists(path + "-wal") else 0)
    free = shutil.disk_usage(work).free
    if need + MARGIN > free:
        raise Stop(f"not enough space on the work drive (TEMP): {(need + MARGIN) / 1e6:.0f} MB needed, "
                   f"{free / 1e6:.0f} MB free")
    snap = os.path.join(work, "snapshot.db")
    snapshot(path, snap)
    return snap


def drop_snapshot(work: str) -> None:
    for tail in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(os.path.join(work, "snapshot.db" + tail))
        except FileNotFoundError:
            pass


def clear_leftovers(folder: Path) -> None:
    """What an earlier crash left: snapshot folders on the work drive and half-written files in the copy."""
    for d in Path(tempfile.gettempdir()).glob(WORK + "*"):
        shutil.rmtree(d, ignore_errors=True)
    for where, _, files in os.walk(long_path(folder)):
        for name in files:
            if name.endswith(TMP):
                os.unlink(os.path.join(where, name))


def backup(folder: Path, sources: list[Path], dry_run: bool, allow_delete: bool, work: str, past=None,
           leave_out: bool = False, settings_file: Path | None = None) -> int:
    """past(path, mtime): the file is past the 90-day limit (None: no limit is on); leave_out: not copied either."""
    old = load_manifest(folder)
    new = dict(old)
    plan, seen, failed, total, too_big = [], set(), 0, 0, 0
    for name, source, rel, path, st in listed(sources, settings_file):
        if leave_out and source and past(path, st.st_mtime):
            continue                          # not "seen": an older copy of it is removed below
        key = f"{name}/{rel}"
        seen.add(key)
        total += st.st_size
        rec = old.get(key)
        try:
            have = rec is not None and os.path.getsize(long_path(folder / key)) == rec["size"]
        except OSError:
            have = False
        try:
            db = is_sqlite(path)
            if db:                                    # always compared by content: a live db's times say little
                try:
                    snap = take_snapshot(path, work)
                    digest, size = sha256(snap), os.path.getsize(snap)
                finally:
                    drop_snapshot(work)
                if have and digest == rec["sha256"]:
                    continue
            else:
                if have and (rec.get("src_size"), rec.get("src_mtime_ns")) == (st.st_size, st.st_mtime_ns):
                    continue
                digest, size = sha256(path), st.st_size
            if size > MAX_FILE:
                too_big += 1
                continue
        except (OSError, sqlite3.Error):
            failed += 1
            continue
        entry = {"sha256": digest, "size": size, "src_size": st.st_size, "src_mtime_ns": st.st_mtime_ns}
        if have and digest == rec["sha256"]:
            new[key] = entry                          # only the time changed
            continue
        plan.append((key, path, db, entry))
    low = {k.lower() for k in seen}          # Windows and FAT32 ignore case: a case-only rename is the same file
    renamed = [k for k in old if k not in seen and k.lower() in low]
    gone, over = [], ""

    def expected(source, k) -> bool:
        return past(source / k.split("/", 1)[1], old[k].get("src_mtime_ns", time.time_ns()) / 1e9, old[k].get("sha256", ""))
    if past:
        for source in sources:                    # first: a removed work file names the content of its attachment
            for k in old:
                if k.startswith(source.name + "/") and k.lower() not in low:
                    expected(source, k)
    for source in sources:                       # never the settings file: without it, its old copy simply stays
        mine = [k for k in old if k.startswith(source.name + "/")]
        lost = [k for k in mine if k.lower() not in low]
        gone += lost
        if past:                                  # the limit's own removals are expected, however many
            lost = [k for k in lost if not expected(source, k)]
        if len(lost) > len(mine) * 0.10:
            over = f"{len(lost)} of {len(mine)} files"
    size_mb = sum(e["size"] for *_, e in plan) / 1e6
    print(f"source: {len(seen)} files, {total / 1e6:.1f} MB; to copy: {len(plan)} ({size_mb:.1f} MB); "
          f"to remove from the copy: {len(gone)}")
    if over and not allow_delete:
        raise Stop(f"{over} of one source are gone (more than 10%); nothing changed. "
                   "If that is right, run again with --allow-delete")
    grow = sum(max(0, e["size"] - old.get(k, {}).get("size", 0)) for k, *_, e in plan)
    need = grow + max((e["size"] for *_, e in plan), default=0) + (MARGIN if plan else 0)
    free = shutil.disk_usage(folder).free
    if need > free:
        raise Stop(f"not enough space on the target: {need / 1e6:.0f} MB needed, {free / 1e6:.0f} MB free; "
                   "nothing changed")
    if dry_run:
        print("dry run: nothing written")
        return 0
    copied = removed = 0
    try:
        for key in renamed:
            del new[key]                     # the file stays: it is the new name's file
        for key, path, db, entry in plan:
            try:
                if db:
                    try:
                        src = take_snapshot(path, work)
                        entry = {**entry, "sha256": sha256(src), "size": os.path.getsize(src)}
                        put(src, folder / key, entry["sha256"])
                    finally:
                        drop_snapshot(work)
                else:
                    put(path, folder / key, entry["sha256"])
                new[key] = entry
                copied += 1
            except (OSError, sqlite3.Error):
                failed += 1
            if not os.path.isdir(folder):
                raise Stop("the target disappeared during the run")
        for key in gone:
            try:
                os.unlink(long_path(folder / key))
            except FileNotFoundError:
                pass
            except OSError:
                failed += 1
                continue
            del new[key]
            removed += 1
    finally:
        if os.path.isdir(folder):
            write_json(folder / MANIFEST, {"version": 1, "written": time.time(), "files": new})
    print(f"done: {copied} copied, {removed} removed, {failed} failed, {too_big} over 4 GB (not copied); "
          f"copy holds {len(new)} files")
    return 1 if failed or too_big else 0


def record(status_file: str, error: str) -> None:
    """The watchdog reads this: the last good run, and why the last one failed."""
    if not status_file:
        return
    path = Path(status_file)
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.update(last_try=time.time(), error=error)
    if not error:
        d["last_ok"] = d["last_try"]
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, d)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="copy the private folders to another drive")
    ap.add_argument("--target", default="")
    ap.add_argument("--config", default=str(ROOT / "config.local.json"))
    ap.add_argument("--source", action="append", default=[], help="folder to copy (repeatable; default: config)")
    ap.add_argument("--init", action="store_true", help="mark the backup folder on a new target")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-delete", action="store_true")
    ap.add_argument("--status-file", default="")
    a = ap.parse_args(argv)
    writes = not (a.verify or a.dry_run)
    try:
        try:
            cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
        except FileNotFoundError:
            cfg = {}
        except (OSError, ValueError):
            raise Stop("the config cannot be read") from None
        b = cfg.get("backup") if isinstance(cfg.get("backup"), dict) else {}
        target = a.target or str(b.get("target") or "")
        if not target:
            print("backup is off: no --target and no backup.target in the config")
            return 0
        private = os.getenv("ZEVBOT_PRIVATE") or cfg.get("private_dir") or "../zevbot-private"
        sources = [(ROOT / str(s)).resolve()
                   for s in (a.source or b.get("sources") or [private, "../zevbot-state"])]
        where = (Path(target) / FOLDER).resolve()         # every check before anything is created
        if any("accounts" in part.lower() for s in sources for part in s.parts):
            raise Stop("a source is inside an Accounts folder; nothing changed")
        if len({s.name.lower() for s in sources}) != len(sources) or any(
                where.is_relative_to(s) or s.is_relative_to(where) for s in sources):
            raise Stop("sources must have different names and must not overlap the backup folder")
        live = Path(a.config).resolve()              # the bot's live settings; never anything else beside it
        if live.name != SETTINGS_FILE or any("accounts" in part.lower() for part in live.parts):
            live = None
        past, keep_days = None, retention.settings(cfg)
        if keep_days["enabled"] or keep_days["usb"]:
            try:
                rules = retention.Rules(merge(cfg))
            except retention.Unsafe as e:
                raise Stop(f"the 90-day limit is on but {e}; nothing changed") from None
            past = lambda p, mtime, sha="": rules.label(p, mtime, sha) is not None          # noqa: E731
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
            if a.dry_run and a.init and not (Path(target) / FOLDER / MARKER).is_file():
                folder = Path(scratch) / FOLDER           # a first dry run: compare against an empty copy
                folder.mkdir()
            else:
                folder = marked_folder(Path(target), a.init and writes)
            lock = None
            if not a.dry_run:
                lock = onecopy.take(folder / ".lock")
                if lock is None:
                    print("another backup is running")
                    return 1
            try:
                if a.verify:
                    return verify(folder, a.dry_run)
                if not all(s.is_dir() for s in sources):
                    raise Stop("a source folder is missing; nothing changed")
                if writes:
                    clear_leftovers(folder)
                with tempfile.TemporaryDirectory(prefix=WORK, ignore_cleanup_errors=True) as work:
                    rc = backup(folder, sources, a.dry_run, a.allow_delete, work, past, keep_days["usb"], live)
            finally:
                if lock is not None:
                    lock.close()
        if writes:
            record(a.status_file, "" if rc == 0 else "some files were not copied")
        return rc
    except Stop as e:
        print(f"backup stopped: {e}")
        error = str(e)
    except Exception as e:                                # the type only: a message could hold a file name
        print(f"backup failed: {type(e).__name__}")
        error = type(e).__name__
    if writes:
        record(a.status_file, error)
    return 1


if __name__ == "__main__":
    sys.exit(main())
