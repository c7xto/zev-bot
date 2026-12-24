"""M31: scripts/backup_private.py on temp folders with synthetic files."""
import contextlib
import importlib.util
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("backup_private", ROOT / "scripts" / "backup_private.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.src, self.drive = d / "zz-private", d / "drive"
        self.drive.mkdir()
        (self.drive / "other.txt").write_text("not ours")
        for i in range(20):
            self.put(f"a/file{i:02d}.txt", f"text {i}")
        for skipped in ("Accounts 2026/x.txt", "old accounts/y.txt", "__pycache__/z.pyc", "a/run.log",
                        "a/half.tmp", ".cache/c.bin", "logs/l.txt"):
            self.put(skipped, "no")
        self.db = sqlite3.connect(self.src / "live.db", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE t (v TEXT)")
        self.db.execute("INSERT INTO t VALUES ('one')")
        self.cfg = d / "config.json"
        self.cfg.write_text("{}")
        self.status = d / "status.json"
        self.out_dir = self.drive / "zevbot-backup"

    def put(self, rel, text):
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_backup(self, *args, target=True):
        out = io.StringIO()
        argv = ["--config", str(self.cfg), "--source", str(self.src), "--status-file", str(self.status), *args]
        if target:
            argv += ["--target", str(self.drive)]
        with contextlib.redirect_stdout(out):
            rc = B.main(argv)
        return rc, out.getvalue()

    def copied(self):
        return sorted(p.relative_to(self.out_dir).as_posix() for p in (self.out_dir / "zz-private").rglob("*")
                      if p.is_file())

    def full(self, where):
        """disk_usage says 10 bytes are free for any path under `where`."""
        real = shutil.disk_usage

        def usage(path):
            u = real(path)
            return u._replace(free=10) if Path(path).resolve().is_relative_to(Path(where).resolve()) else u
        return mock.patch.object(B.shutil, "disk_usage", usage)

    def work_dir(self):
        d = Path(self.tmp.name) / "work"
        d.mkdir(exist_ok=True)
        p = mock.patch.object(B.tempfile, "tempdir", str(d))
        p.start()
        self.addCleanup(p.stop)
        return d

    def add_db(self, name, value):
        c = sqlite3.connect(self.src / name)
        c.execute("CREATE TABLE t (v TEXT)")
        c.execute("INSERT INTO t VALUES (?)", (value,))
        c.commit()
        c.close()

    def test_the_live_settings_file_is_copied_and_only_that_one(self):
        repo = Path(self.tmp.name) / "repo"
        (repo / ".sessions").mkdir(parents=True)
        (repo / ".sessions" / "login.db").write_text("never")
        (repo / "other.json").write_text("never")
        self.cfg = repo / "config.local.json"
        self.cfg.write_text("{}")
        rc, out = self.run_backup("--init")
        self.assertEqual(rc, 0, out)
        kept = self.out_dir / "repo-config"
        self.assertEqual([p.name for p in kept.rglob("*")], ["config.local.json"])
        self.assertEqual(self.run_backup("--verify")[0], 0)
        self.cfg.write_text('{"a": 1}')
        self.assertEqual(self.run_backup()[0], 0)
        self.assertEqual((kept / "config.local.json").read_text(), '{"a": 1}')
        self.cfg.unlink()                                  # no config: the files still copy, the old copy stays
        self.put("a/new.txt", "after")
        rc, out = self.run_backup()
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.out_dir / "zz-private" / "a" / "new.txt").is_file())
        self.assertTrue((kept / "config.local.json").is_file())
        self.assertEqual(self.run_backup("--verify")[0], 0)

    def test_a_case_only_rename_stays_in_the_copy(self):
        self.run_backup("--init")
        (self.src / "a").rename(self.src / "a-tmp")
        (self.src / "a-tmp").rename(self.src / "A")
        rc, out = self.run_backup()
        self.assertEqual(rc, 0, out)
        self.assertIn("to remove from the copy: 0", out)
        self.assertEqual(len(self.copied()), 21)
        self.assertEqual(self.run_backup("--verify")[0], 0)
        self.assertIn("21 files", self.run_backup("--verify")[1])

    def test_init_inside_a_source_marks_nothing(self):
        self.drive = self.src / "a"
        rc, out = self.run_backup("--init")
        self.assertEqual(rc, 1, out)
        self.assertIn("overlap", out)
        self.assertFalse((self.src / "a" / "zevbot-backup").exists())

    def test_verify_finding_damage_is_repaired_by_the_next_run(self):
        self.run_backup("--init")
        f = self.out_dir / "zz-private" / "a" / "file01.txt"
        f.write_text("demaged")
        (self.out_dir / "zz-private" / "a" / "file02.txt").write_text("text X")       # same size as before
        self.assertEqual(self.run_backup("--verify")[0], 1)
        self.assertEqual(self.run_backup()[0], 0)
        self.assertEqual((f.read_text(), (f.parent / "file02.txt").read_text()), ("text 1", "text 2"))
        self.assertEqual(self.run_backup("--verify")[0], 0)

    def test_the_delete_limit_is_per_source(self):
        other = Path(self.tmp.name) / "zz-state"
        other.mkdir()
        for i in range(4):
            (other / f"s{i}.txt").write_text("x")
        self.run_backup("--init", "--source", str(other))
        (other / "s0.txt").unlink()                              # 25% of this one, 4% of everything
        rc, out = self.run_backup("--source", str(other))
        self.assertEqual(rc, 1, out)
        self.assertIn("more than 10%", out)
        self.assertTrue((self.out_dir / "zz-state" / "s0.txt").exists())

    def test_one_database_snapshot_at_a_time_and_leftovers_cleared(self):
        work = self.work_dir()
        old = work / "zevbot-backup-work-crashed"
        old.mkdir()
        (old / "1.db").write_text("left by a crash")
        for i in range(3):
            self.add_db(f"d{i}.db", "v")
        self.out_dir.mkdir()
        (self.out_dir / B.MARKER).write_text("x")
        (self.out_dir / "zz-private").mkdir()
        (self.out_dir / "zz-private" / "half.txt.zbtmp").write_text("half")
        most, real = [], B.snapshot

        def snap(path, to):
            most.append(len(list(work.rglob("*.db"))))
            real(path, to)
        with mock.patch.object(B, "snapshot", snap):
            rc, out = self.run_backup()
        self.assertEqual(rc, 0, out)
        self.assertEqual(set(most), {0})
        self.assertEqual(list(work.iterdir()), [])
        self.assertFalse((self.out_dir / "zz-private" / "half.txt.zbtmp").exists())
        self.assertEqual(self.run_backup("--verify")[0], 0)

    def test_no_room_on_the_work_drive_stops_before_a_snapshot(self):
        work = self.work_dir()
        self.run_backup("--init")
        self.put("a/file02.txt", "a newer and longer text")
        with self.full(work):
            rc, out = self.run_backup()
        self.assertEqual(rc, 1, out)
        self.assertIn("work drive", out)
        self.assertEqual((self.out_dir / "zz-private" / "a" / "file02.txt").read_text(), "text 2")

    def test_a_source_under_an_accounts_folder_is_refused(self):
        src = Path(self.tmp.name) / "Accounts 2026" / "zz-private"
        src.mkdir(parents=True)
        (src / "a.txt").write_text("no")
        self.src = src
        rc, out = self.run_backup("--init")
        self.assertEqual(rc, 1, out)
        self.assertIn("Accounts", out)
        self.assertFalse((self.out_dir / "zz-private").exists())

    def test_no_target_does_nothing(self):
        rc, out = self.run_backup(target=False)
        self.assertEqual((rc, self.out_dir.exists()), (0, False), out)

    def test_copy_skips_verifies_and_prints_no_names(self):
        rc, out = self.run_backup("--init")
        self.assertEqual(rc, 0, out)
        got = self.copied()
        self.assertEqual(len(got), 21, got)
        self.assertIn("zz-private/live.db", got)
        with contextlib.closing(sqlite3.connect(self.out_dir / "zz-private" / "live.db")) as c:
            self.assertEqual(c.execute("SELECT v FROM t").fetchall(), [("one",)])   # rows still in the WAL too
        self.assertNotIn("file0", out)
        self.assertNotIn("live.db", out)
        self.assertEqual((self.drive / "other.txt").read_text(), "not ours")
        self.assertIn("last_ok", json.loads(self.status.read_text()))
        rc, out = self.run_backup("--verify")
        self.assertEqual(rc, 0, out)
        (self.out_dir / "zz-private" / "a" / "file01.txt").write_text("damaged")
        rc, out = self.run_backup("--verify")
        self.assertEqual(rc, 1, out)
        self.assertIn("1 different", out)

    def test_only_changed_files_are_written(self):
        self.run_backup("--init")
        rc, out = self.run_backup()
        self.assertIn("to copy: 0 ", out)
        self.put("a/file03.txt", "changed and longer")
        self.db.execute("INSERT INTO t VALUES ('two')")
        rc, out = self.run_backup()
        self.assertEqual(rc, 0, out)
        self.assertIn("to copy: 2 ", out)
        self.assertEqual(self.run_backup("--verify")[0], 0)

    def test_deletions_follow_up_to_ten_percent(self):
        self.run_backup("--init")
        (self.out_dir / "mine.txt").write_text("put here by hand")
        (self.src / "a" / "file00.txt").unlink()
        rc, out = self.run_backup()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("zz-private/a/file00.txt", self.copied())
        for i in range(1, 8):
            (self.src / "a" / f"file{i:02d}.txt").unlink()
        rc, out = self.run_backup()
        self.assertEqual(rc, 1, out)
        self.assertIn("more than 10%", out)
        self.assertEqual(len(self.copied()), 20)
        self.assertIn("10%", json.loads(self.status.read_text())["error"])
        rc, out = self.run_backup("--allow-delete")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.copied()), 13)
        self.assertEqual((self.out_dir / "mine.txt").read_text(), "put here by hand")

    def test_unmarked_missing_full_and_source_gone_leave_the_copy(self):
        rc, out = self.run_backup()                                  # never marked
        self.assertEqual((rc, self.out_dir.exists()), (1, False), out)
        self.run_backup("--init")
        self.put("a/file02.txt", "a newer and longer text")
        old = (self.out_dir / "zz-private" / "a" / "file02.txt").read_text()
        with self.full(self.drive):
            rc, out = self.run_backup()
        self.assertEqual(rc, 1, out)
        self.assertIn("not enough space", out)
        (self.out_dir / B.MARKER).unlink()
        self.assertEqual(self.run_backup()[0], 1)
        self.assertEqual((self.out_dir / "zz-private" / "a" / "file02.txt").read_text(), old)
        self.drive = self.drive / "unplugged"
        rc, out = self.run_backup()
        self.assertEqual(rc, 1, out)
        self.assertIn("not there", out)

    def test_missing_source_never_deletes(self):
        self.run_backup("--init")
        self.db.close()
        shutil.rmtree(self.src)
        rc, out = self.run_backup("--allow-delete")
        self.assertEqual(rc, 1, out)
        self.assertEqual(len(self.copied()), 21)

    def test_dry_run_writes_nothing(self):
        rc, out = self.run_backup("--dry-run", "--init")
        self.assertEqual(rc, 0, out)
        self.assertIn("to copy: 21 ", out)
        self.assertFalse(self.out_dir.exists())
        self.assertFalse(self.status.exists())


if __name__ == "__main__":
    unittest.main()
