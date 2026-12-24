"""zevbot.fileindex: crawl (resume, incremental, rolling, gone semantics, skips, offline), kinds / conf from names, hashing
and dedupe, daytime-only hours, lookup / dirs_for / status. Temporary trees with SYNTHETIC names only; the clock and the
file system are injected."""
from __future__ import annotations

import json
import subprocess
import time

import datetime as dt
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from zevbot import fileindex as FI
from zevbot import filereq as FR

SD46 = "HVP-PLAZA-SD-MEC-NGB-KES-0046"
SD55 = "HVP-PLAZA-SD-LAN-NGB-KES-0055"
T0 = dt.datetime(2026, 11, 24, 10, 0).timestamp()          # a Tuesday, 10:00 local: inside the default hours


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def tick(self, s: float) -> None:
        self.t += s


class TickFs(FI.RealFs):
    """Every listing costs `cost` seconds of the injected clock (so a budget runs out), and can misbehave."""

    def __init__(self, clock: Clock, cost: float = 0.0):
        self.clock, self.cost = clock, cost
        self.offline = False
        self.offline_exc: type = OSError                    # what a dead share raises (on Windows: FileNotFoundError)
        self.calls = 0                                      # every checked call, whoever makes it
        self.drop_after: int | None = None                  # after this many calls the share is dead for everything
        self.on_read = None                                 # hook called before a file read (concurrency tests)
        self.fail_dirs: dict[str, type] = {}                # path suffix -> exception class for scandir / stat
        self.empty_dirs: set[str] = set()                   # path suffix -> a "clean" empty listing
        self.extra: dict[str, list] = {}                    # path suffix -> extra entries in the listing
        self.listed: list[str] = []

    def _check(self, path: str) -> None:
        self.calls += 1
        if self.offline or (self.drop_after is not None and self.calls > self.drop_after):
            raise (FileNotFoundError if self.drop_after is not None else self.offline_exc)("share offline")
        for suf, exc in self.fail_dirs.items():
            if path.replace("\\", "/").endswith(suf):
                raise exc("fail")

    def stat_mtime(self, path):
        self._check(path)
        return super().stat_mtime(path)

    def isdir(self, path):
        self._check(path)
        return super().isdir(path)

    def scandir(self, path):
        self._check(path)
        self.clock.tick(self.cost)
        norm = path.replace("\\", "/")
        self.listed.append(norm)
        if any(norm.endswith(s) for s in self.empty_dirs):
            return []
        out = super().scandir(path)
        for suf, ents in self.extra.items():
            if norm.endswith(suf):
                out = out + ents
        return out

    def read_edges(self, path, size):
        self._check(path)
        return super().read_edges(path, size)

    def read_bytes(self, path):
        self._check(path)
        if self.on_read:
            self.on_read(path)
        return super().read_bytes(path)


def put(root: Path, rel: str, data: bytes = b"%PDF-1.4 synthetic") -> Path:
    p = root.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def touch_dir(path: Path, delta: float = 10.0) -> None:
    m = path.stat().st_mtime + delta
    os.utime(path, (m, m))


def pdf_pages(n: int) -> bytes:
    doc = pymupdf.open()
    for _ in range(n):
        doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def build_tree(root: Path) -> None:
    sd = "02- Shop Drawings/MEP/Mechanical/" + SD46
    put(root, f"{sd}/R0/SOFT COPY/{SD46}_00.pdf", b"%PDF submitted r0")
    put(root, f"{sd}/R0/SOFT COPY/{SD46}_00 - RC.pdf", b"%PDF received r0")
    put(root, f"{sd}/R1/SOFT COPY/{SD46}_01.pdf", b"%PDF submitted r1")
    put(root, f"{sd}/R1/SOFT COPY/{SD46}_01 - C - CS.pdf", b"%PDF commented r1")
    put(root, f"02- Shop Drawings/Landscape/{SD55}/R1/_01 -Revise & Resubmit (C)-Pump Room - CS.pdf", b"%PDF old name")
    put(root, "03- Material Submission/Civil/HVP-PLAZA-MAT-CIV-NGB-KES-0012/R0/SOFT COPY/HVP-PLAZA-MAT-CIV-NGB-KES-0012_00.pdf",
        b"%PDF mat")
    put(root, "01- Correspondence/Letter/Incoming/From KESTREL/HVP-PLAZA-LTR-KES-NGB-0190/SOFT COPY/Letter - RC.pdf", b"%PDF ltr")
    put(root, "05- Technical Submittal/General/notes.pdf", b"%PDF loose")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fi_test_"))
        self.root = self.tmp / "share"
        self.root.mkdir()
        self.dbp = self.tmp / "state" / "fileindex" / "files.sqlite"
        self.clock = Clock()
        self.fs = TickFs(self.clock)
        self.db = FI.connect(self.dbp)
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    def crawler(self, **kw) -> FI.Crawler:
        return FI.Crawler(self.db, [{"path": str(self.root), "kind": "server", "label": "share"}], fs=self.fs,
                          clock=self.clock, threads=kw.pop("threads", 1), **kw)

    def crawl(self, cr=None, budget=600.0, **kw) -> dict:
        return (cr or self.crawler()).run(budget, **kw)

    def n(self, sql: str, *a) -> int:
        return self.db.execute(sql, a).fetchone()[0]


class NameRules(unittest.TestCase):
    def kc(self, rel: str) -> tuple:
        c = FI.classify(rel)
        return c["kind"], c["code"], c["rev"], c["conf"], c["ref_key"]

    def test_submitted_in_soft_copy(self):
        self.assertEqual(self.kc(f"02- Shop Drawings/MEP/Mechanical/{SD46}/R0/SOFT COPY/{SD46}_00.pdf"),
                         ("submitted", None, 0, 0.7, "SD-MEC-0046"))

    def test_rc(self):
        self.assertEqual(self.kc(f"x/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf"), ("rc", None, 0, 0.9, "SD-MEC-0046"))

    def test_cs_with_code(self):
        self.assertEqual(self.kc(f"x/{SD46}/R1/SOFT COPY/{SD46}_01 - C - CS.pdf"), ("cs", "C", 1, 0.9, "SD-MEC-0046"))

    def test_cs_for_information_and_scan_flag(self):
        c = FI.classify(f"x/{SD46}/R2/SOFT COPY/{SD46}_02 - FI - CS (scan).pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"], c["conf"], c["flags"]), ("cs", "FI", 2, 0.9, "scan"))

    def test_old_revise_and_resubmit_naming(self):
        c = FI.classify(f"02- Shop Drawings/Landscape/{SD55}/R1/_01 -Revise & Resubmit (C)-Pump Room - CS.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"], c["ref_key"], c["conf"], c["basis"]),
                         ("cs", "C", 1, "SD-LAN-0055", 0.7, "folder"))

    def test_old_naming_with_a_three_digit_revision(self):
        c = FI.classify(f"02- Shop Drawings/MEP/Mechanical/{SD46}/{SD46}_000-Revise & Resubmit (C)- ZONE 01 LAYOUT - CS.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"], c["flags"]), ("cs", "C", 0, "rev3"))
        c = FI.classify(f"x/{SD46}/{SD46}_001-Approved as Noted (B)- LAYOUT - CS.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"]), ("cs", "B", 1))

    def test_legacy_status_letter_before_rc(self):
        c = FI.classify(f"x/{SD46}/{SD46}-B-RC.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"], c["conf"], c["flags"]), ("rc", "B", None, 0.5, "legacy"))
        c = FI.classify(f"x/{SD46}/{SD46}-RC.pdf")
        self.assertEqual((c["kind"], c["code"], c["flags"]), ("rc", None, ""))
        self.assertEqual(FI.classify(f"x/{SD46}/{SD46}_RC.pdf")["kind"], "rc")

    def test_kestrel_emailed_cs_without_code(self):
        c = FI.classify(f"x/{SD46}/R0/{SD46}_00 Zone 03 - PUMP ROOM DETAILS - CS.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"]), ("cs", None, 0))
        self.assertLess(c["conf"], 0.9)

    def test_comment_sheet_name(self):
        c = FI.classify(f"x/{SD46}/R0/{SD46}_00 Comment Sheet.pdf")
        self.assertEqual((c["kind"], c["rev"]), ("comment_sheet", 0))

    def test_ncr_open_rc_and_letter(self):
        c = FI.classify("x/HVP-PLAZA-NCR-MEC-KES-NGB-0020/R0/HVP-PLAZA-NCR-MEC-KES-NGB-0020_00 - Open - RC.pdf")
        self.assertEqual((c["kind"], c["code"], c["ref_key"]), ("rc", "Open", "NCR-MEC-0020"))
        c = FI.classify("01- Correspondence/Letter/Incoming/HVP-PLAZA-LTR-KES-NGB-0190/SOFT COPY/Letter - RC.pdf")
        self.assertEqual((c["kind"], c["ref_key"]), ("letter", "LTR-KES-0190"))

    def test_name_and_folder_revision_disagree_is_not_guessed(self):
        c = FI.classify(f"x/{SD46}/R2/{SD46}_01 - RC.pdf")
        self.assertIsNone(c["rev"])
        self.assertIn("revconflict", c["flags"])
        self.assertLessEqual(c["conf"], 0.5)

    def test_ref_only_and_nothing(self):
        c = FI.classify(f"x/{SD46}/misc/notes.pdf")
        self.assertEqual((c["kind"], c["conf"], c["ref_key"]), ("other", 0.5, "SD-MEC-0046"))
        c = FI.classify("x/y/random.pdf")
        self.assertEqual((c["kind"], c["conf"], c["ref_key"]), ("other", 0.0, None))

    def test_hyphen_rev_and_short_number(self):
        c = FI.classify(f"x/{SD46}/{SD46}-00 - RC.pdf")                 # the "-0046-00" spelling the strict parser misreads
        self.assertEqual((c["ref_key"], c["rev"], c["kind"]), ("SD-MEC-0046", 0, "rc"))

    def test_discipline_folder(self):
        c = FI.classify(f"02- Shop Drawings/MEP/Mechanical/{SD46}/R0/SOFT COPY/{SD46}_00.pdf")
        self.assertEqual(c["disc_folder"], "MEP/Mechanical")


class Crawl(Base):
    def test_first_crawl_indexes_and_sets_full(self):
        build_tree(self.root)
        c = self.crawl()
        self.assertEqual(c["pending_dirs"], 0)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 8)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE qhash IS NOT NULL"), 8)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='pending'"), 8)
        self.assertIsNotNone(self.db.execute("SELECT last_full_at FROM roots").fetchone()[0])
        self.assertEqual(self.db.execute("SELECT kind FROM files WHERE name=?", (f"{SD46}_01 - C - CS.pdf",)).fetchone()[0], "cs")

    def test_threaded_crawl_gives_the_same_index(self):
        build_tree(self.root)
        self.crawl(self.crawler(threads=4))
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 8)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE qhash IS NOT NULL"), 8)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        c = self.crawl(self.crawler(threads=4))
        self.assertGreater(c["restat"], 5)
        self.assertEqual(c.get("changed_dirs", 0), 0)

    def test_resume_after_dir_budget(self):
        build_tree(self.root)
        total = None
        c1 = self.crawl(max_dirs=4)
        self.assertGreater(c1["pending_dirs"], 0)
        self.assertIsNone(self.db.execute("SELECT last_full_at FROM roots").fetchone()[0])
        listed, runs = c1["dirs_listed"], 1
        while True:
            c = self.crawl(max_dirs=4)
            runs += 1
            listed += c["dirs_listed"]
            if c["pending_dirs"] == 0:
                break
            self.assertLess(runs, 20)
        total = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        self.assertEqual(total, 8)
        self.assertEqual(listed, self.n("SELECT COUNT(*) FROM dirs WHERE present=1"))     # nothing listed twice, nothing missed
        self.assertIsNotNone(self.db.execute("SELECT last_full_at FROM roots").fetchone()[0])

    def test_resume_after_time_budget(self):
        build_tree(self.root)
        self.fs.cost = 1.0                                   # every listing costs a second of the injected clock
        c = self.crawl(budget=3.0)
        self.assertEqual(c.get("budget_hit"), 1)
        self.assertGreater(c["pending_dirs"], 0)
        self.assertLessEqual(c["dirs_listed"], 4)
        self.fs.cost = 0.0
        c2 = self.crawl()
        self.assertEqual(c2["pending_dirs"], 0)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 8)

    def test_type_folders_are_listed_first(self):
        put(self.root, "zzz other/a.pdf")
        put(self.root, "02- Shop Drawings/b.pdf")
        self.crawl(max_dirs=2)                               # the root, then the first by priority
        got = {r[0] for r in self.db.execute("SELECT rel FROM dirs WHERE listed_at IS NOT NULL")}
        self.assertIn("02- Shop Drawings", got)
        self.assertNotIn("zzz other", got)

    def test_dir_mtime_incremental(self):
        build_tree(self.root)
        self.crawl()
        d = self.root / "03- Material Submission/Civil"
        put(self.root, "03- Material Submission/Civil/HVP-PLAZA-MAT-CIV-NGB-KES-0013/R0/SOFT COPY/HVP-PLAZA-MAT-CIV-NGB-KES-0013_00.pdf")
        touch_dir(self.root / "03- Material Submission/Civil/HVP-PLAZA-MAT-CIV-NGB-KES-0013/R0/SOFT COPY")
        touch_dir(d)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        c = self.crawl()
        self.assertGreater(c["restat"], 5)
        self.assertGreaterEqual(c["changed_dirs"], 1)
        self.assertLess(c["dirs_listed"], 8)                  # only the changed directory and the new ones, not the whole share
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 9)

    def test_restat_skips_recently_listed(self):
        build_tree(self.root)
        self.crawl()
        c = self.crawl()                                     # same minute: nothing to re-stat
        self.assertEqual(c.get("restat", 0), 0)

    def test_in_place_edit_is_caught_by_the_rolling_pass(self):
        build_tree(self.root)
        self.crawl()
        target = self.root / f"02- Shop Drawings/MEP/Mechanical/{SD46}/R0/SOFT COPY/{SD46}_00.pdf"
        parent = target.parent
        m = parent.stat().st_mtime
        target.write_bytes(b"%PDF submitted r0 EDITED IN PLACE and longer")
        os.utime(parent, (m, m))                             # an in-place overwrite does not move the directory's mtime
        n_dirs = self.n("SELECT COUNT(*) FROM dirs WHERE present=1")
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        c = self.crawl()
        self.assertEqual(c.get("changed_dirs", 0), 0)        # the directory re-stat sees nothing
        self.assertEqual(self.db.execute("SELECT size FROM files WHERE name=?", (target.name,)).fetchone()[0], len(b"%PDF submitted r0"))
        seen = c.get("rolling_dirs", 0)
        self.assertLessEqual(seen, -(-n_dirs // 7))          # a gentle slice, never the whole share
        for _ in range(n_dirs + 1):
            self.clock.tick(86400)
            c = self.crawl()
            self.assertLessEqual(c.get("rolling_dirs", 0), -(-n_dirs // 7))
            if self.db.execute("SELECT size FROM files WHERE name=?", (target.name,)).fetchone()[0] != len(b"%PDF submitted r0"):
                break
        row = self.db.execute("SELECT size, hash_state, sha256 FROM files WHERE name=?", (target.name,)).fetchone()
        self.assertEqual(row["size"], target.stat().st_size)
        self.assertEqual(row["hash_state"], "pending")
        self.assertIsNone(row["sha256"])

    def test_rolling_quota_is_once_a_day(self):
        build_tree(self.root)
        self.crawl()
        n_dirs = self.n("SELECT COUNT(*) FROM dirs WHERE present=1")
        quota = -(-n_dirs // 7)
        total = 0
        self.clock.tick(86400)                               # the next day: the first day's crawl is not re-listed at once
        for _ in range(5):                                   # five rounds the same day: the quota is used up, not exceeded
            self.clock.tick(60)
            total += self.crawl().get("rolling_dirs", 0)
        self.assertEqual(total, quota)

    def test_hot_refs_are_relisted_without_a_changed_mtime(self):
        build_tree(self.root)
        self.crawl()
        c = self.crawl(hot_refs=["SD-MEC-0046"])
        self.assertGreaterEqual(c["hot_dirs"], 2)

    # ---- gone semantics
    def test_gone_only_after_a_parent_listing(self):
        build_tree(self.root)
        self.crawl()
        leaf = self.root / "03- Material Submission/Civil"
        shutil.rmtree(leaf / "HVP-PLAZA-MAT-CIV-NGB-KES-0012")
        touch_dir(leaf)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        before = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        c = self.crawl()
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), before - 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=0 AND gone_at IS NOT NULL"), 1)
        self.assertGreaterEqual(c["gone_dirs"], 1)

    def test_vanished_dir_alone_marks_nothing_until_its_parent_says_so(self):
        build_tree(self.root)
        self.crawl()
        victim = "03- Material Submission/Civil/HVP-PLAZA-MAT-CIV-NGB-KES-0012"
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.fs.fail_dirs[victim] = FileNotFoundError      # stat says missing, but the parent still lists it (a flaky share)
        before = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        c = self.crawl()
        self.assertGreaterEqual(c["parent_relists"], 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), before)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE gone_at IS NOT NULL"), 0)

    def test_unreadable_dir_does_not_remove_its_files(self):
        build_tree(self.root)
        self.crawl()
        self.fs.fail_dirs["03- Material Submission/Civil"] = PermissionError
        for d in ("03- Material Submission/Civil",):
            touch_dir(self.root / d)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        before = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        c = self.crawl()
        self.assertGreaterEqual(c.get("dir_errors", 0) + c.get("restat_errors", 0), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), before)

    def test_file_removed_is_gone_after_its_dir_is_relisted(self):
        build_tree(self.root)
        self.crawl()
        p = self.root / f"02- Shop Drawings/MEP/Mechanical/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf"
        p.unlink()
        touch_dir(p.parent)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.crawl()
        self.assertEqual(self.n("SELECT present FROM files WHERE name=?", p.name), 0)
        p.write_bytes(b"%PDF received r0")                   # and it comes back
        touch_dir(p.parent)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.crawl()
        self.assertEqual(self.n("SELECT present FROM files WHERE name=?", p.name), 1)

    def test_an_empty_answer_is_believed_on_the_second_look_only(self):
        build_tree(self.root)
        self.crawl()
        rel = "03- Material Submission/Civil/HVP-PLAZA-MAT-CIV-NGB-KES-0012/R0/SOFT COPY"
        self.fs.empty_dirs.add(rel)
        touch_dir(self.root / rel)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        c = self.crawl()
        self.assertEqual(c.get("suspect_empty"), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 8)
        touch_dir(self.root / rel)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.crawl()
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 7)

    # ---- skips
    def test_accounts_denied_and_links_are_never_entered(self):
        put(self.root, "02- Shop Drawings/ok.pdf")
        put(self.root, "Accounts Data/secret.pdf")
        put(self.root, "02- Shop Drawings/Old Accounts 2025/x.pdf")
        put(self.root, "02- Shop Drawings/Accounts Q3.pdf")
        put(self.root, ".git/x.pdf")
        put(self.root, "config/x.pdf")
        put(self.root, "02- Shop Drawings/signatures/s.pdf")
        put(self.root, "02- Shop Drawings/readme.txt")
        put(self.root, "02- Shop Drawings/data.json")
        outside = self.tmp / "outside"
        put(outside, "leaked.pdf")
        link_real = False
        try:
            os.symlink(outside, self.root / "02- Shop Drawings" / "linked", target_is_directory=True)
            link_real = True
        except (OSError, NotImplementedError):
            pass
        self.fs.extra["02- Shop Drawings"] = [FI.Ent("fake-link", False, False, True, 0, 0.0)]
        c = self.crawl()
        names = {r[0] for r in self.db.execute("SELECT name FROM files")}
        self.assertEqual(names, {"ok.pdf"})
        rels = [r[0].lower() for r in self.db.execute("SELECT rel FROM dirs")]
        self.assertFalse(any("accounts" in r or ".git" in r or "config" in r or "signatures" in r or "linked" in r for r in rels))
        self.assertGreaterEqual(c["skipped_accounts"], 3)
        self.assertGreaterEqual(c["skipped_denied"], 3)
        self.assertGreaterEqual(c["skipped_links"], 1 + (1 if link_real else 0))
        self.assertFalse(any("accounts" in p.lower() or "outside" in p for p in self.fs.listed))

    def test_roots_with_accounts_or_denied_parts_are_refused(self):
        self.assertFalse(FI.root_ok(str(self.tmp / "Accounts Data" / "x")))
        self.assertFalse(FI.root_ok(str(self.tmp / "config" / "x")))
        self.assertFalse(FI.root_ok("relative/path"))
        self.assertTrue(FI.root_ok(str(self.root)))

    # ---- offline
    def test_offline_root_changes_nothing_and_comes_back(self):
        build_tree(self.root)
        self.crawl()
        before = self.db.execute("SELECT COUNT(*), SUM(present) FROM files").fetchone()
        self.fs.offline = True
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        c = self.crawl()
        self.assertEqual(c["offline_roots"], 1)
        self.assertEqual(self.db.execute("SELECT online FROM roots").fetchone()[0], 0)
        self.assertEqual(tuple(self.db.execute("SELECT COUNT(*), SUM(present) FROM files").fetchone()), tuple(before))
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE gone_at IS NOT NULL"), 0)
        self.fs.offline = False
        c = self.crawl()
        self.assertEqual(c["offline_roots"], 0)
        self.assertEqual(self.db.execute("SELECT online FROM roots").fetchone()[0], 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), 8)

    def test_share_dropping_mid_crawl_marks_the_root_offline_not_the_files_gone(self):
        build_tree(self.root)
        self.crawl()
        before = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        for d in ("02- Shop Drawings", "03- Material Submission", "01- Correspondence", "05- Technical Submittal"):
            touch_dir(self.root / d)
        for suf in ("02- Shop Drawings", "03- Material Submission", "01- Correspondence", "05- Technical Submittal"):
            self.fs.fail_dirs[suf] = OSError
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.crawl()
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), before)

    def test_lookups_say_when_the_root_is_offline(self):
        build_tree(self.root)
        self.crawl()
        self.fs.offline = True
        self.crawl()
        st = FI.status(db=self.dbp)
        self.assertFalse(st["roots"][0]["online"])
        self.assertEqual(FI.dirs_for("SD-MEC-0046", db=self.dbp), [])        # no live path to offer on an offline root
        self.assertTrue(FI.lookup("SD-MEC-0046", db=self.dbp))               # but the index still answers


class Hours(Base):
    def test_parse_and_window(self):
        self.assertEqual(FI.parse_hours("07:00-19:00"), (420, 1140))
        self.assertEqual(FI.parse_hours(["7:30", "18:00"]), (450, 1080))
        self.assertIsNone(FI.parse_hours("nonsense"))
        self.assertIsNone(FI.parse_hours("19:00-19:00"))
        at = lambda h, m=0: dt.datetime(2026, 11, 24, h, m).timestamp()      # noqa: E731
        self.assertTrue(FI.in_hours("07:00-19:00", at(7)))
        self.assertTrue(FI.in_hours("07:00-19:00", at(18, 59)))
        self.assertFalse(FI.in_hours("07:00-19:00", at(19)))
        self.assertFalse(FI.in_hours("07:00-19:00", at(2)))
        self.assertTrue(FI.in_hours("22:00-06:00", at(23)))
        self.assertTrue(FI.in_hours(None, at(12)))                           # unset: the default window

    def test_at_night_the_crawler_and_hasher_do_nothing_quietly(self):
        build_tree(self.root)
        self.clock.t = dt.datetime(2026, 11, 24, 2, 0).timestamp()
        msgs = []
        cr = self.crawler(log=msgs.append)
        c = cr.run(600, hours="07:00-19:00")
        self.assertEqual(c, {"outside_hours": 1})
        self.assertEqual(self.n("SELECT COUNT(*) FROM files"), 0)
        self.assertEqual(self.n("SELECT COUNT(*) FROM roots WHERE online=0"), 0)
        self.assertEqual(msgs, [])
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run(hours="07:00-19:00")
        self.assertEqual(h, {"outside_hours": 1})
        self.clock.t = T0                                                    # the morning: it runs
        self.assertGreater(cr.run(600, hours="07:00-19:00")["dirs_listed"], 0)

    def test_an_unreachable_share_at_night_is_not_offline_spam(self):
        build_tree(self.root)
        self.crawl()
        self.fs.offline = True
        self.clock.t = dt.datetime(2026, 11, 25, 1, 0).timestamp()
        c = self.crawler().run(600, hours="07:00-19:00")
        self.assertEqual(c, {"outside_hours": 1})
        self.assertEqual(self.db.execute("SELECT online FROM roots").fetchone()[0], 1)


class Hashing(Base):
    def hasher(self, **kw) -> FI.Hasher:
        return FI.Hasher(self.db, fs=self.fs, clock=self.clock, **kw)

    def test_qhash_sha_and_dedupe(self):
        same = b"%PDF-1.4 identical content " * 12000                # ~330 KB: bigger than the two 64 KB edges
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf", same)
        put(self.root, f"02- Shop Drawings/B/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf", same)
        diff = bytearray(same)
        diff[len(diff) // 2] ^= 0xFF                          # same size and same first / last 64 KB, a different middle
        put(self.root, f"02- Shop Drawings/C/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf", bytes(diff))
        self.crawl()
        q = [r[0] for r in self.db.execute("SELECT qhash FROM files ORDER BY locator")]
        self.assertEqual(len(set(q)), 1)                      # the quick hash cannot tell the third apart: that is its design
        h = self.hasher().run()
        self.assertEqual(h["hashed"], 3)
        shas = [r[0] for r in self.db.execute("SELECT sha256 FROM files ORDER BY locator")]
        self.assertEqual(len(set(shas)), 2)
        self.assertEqual(self.n("SELECT COUNT(*) FROM blobs"), 2)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 3)
        self.assertEqual(FI.status(db=self.dbp)["dup_files"], 1)

    def test_qhash_differs_with_size_or_edges(self):
        self.assertNotEqual(FI.qhash_of(10, b"a", b"b"), FI.qhash_of(11, b"a", b"b"))
        self.assertNotEqual(FI.qhash_of(10, b"a", b"b"), FI.qhash_of(10, b"a", b"c"))

    def test_pdf_page_count_is_stored_in_the_hashing_read(self):
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00.pdf", pdf_pages(3))
        put(self.root, "02- Shop Drawings/A/not a pdf.docx", b"PK\x03\x04 word")
        self.crawl()
        self.hasher().run()
        self.assertEqual(self.db.execute("SELECT pages FROM blobs b JOIN files f ON f.sha256=b.sha256 WHERE f.ext='pdf'").fetchone()[0], 3)
        self.assertEqual(self.n("SELECT COUNT(*) FROM blobs WHERE pages IS NULL"), 1)      # the Word file has none
        h = FI.lookup("SD-MEC-0046", db=self.dbp)[0]
        self.assertEqual(h.pages, 3)

    def test_big_files_are_skipped_and_pages_need_the_size_cap(self):
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00.pdf", pdf_pages(2))
        put(self.root, "02- Shop Drawings/A/huge.pdf", b"%PDF" + b"0" * 5000)
        cr = self.crawler(max_hash_bytes=4000)
        cr.run(600)
        self.assertEqual(self.n("SELECT hash_state FROM files WHERE name='huge.pdf'"), "skipped")
        self.assertIsNotNone(self.n("SELECT COUNT(*) FROM files WHERE name='huge.pdf' AND qhash IS NOT NULL"))
        self.hasher(max_hash_bytes=4000).run()
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='skipped' AND sha256 IS NULL"), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 1)
        pages = FI.Hasher(self.db, fs=self.fs, clock=self.clock, pages_max=10)           # over the page cap: hashed in chunks
        self.db.execute("UPDATE files SET hash_state='pending', sha256=NULL WHERE hash_state='done'")
        self.db.execute("DELETE FROM blobs")
        pages.run()
        self.assertEqual(self.n("SELECT COUNT(*) FROM blobs WHERE pages IS NOT NULL"), 0)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 1)

    def test_priority_ref_cs_rc_submitted_first_then_the_rest(self):
        put(self.root, "02- Shop Drawings/zz/unrelated.pdf", b"%PDF other")
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00 - C - CS.pdf", b"%PDF cs")
        put(self.root, f"02- Shop Drawings/A/{SD46}/misc/notes.pdf", b"%PDF notes")
        self.crawl()
        order = []
        h = self.hasher()
        orig = h._one
        h._one = lambda r, p: (order.append(r["name"]), orig(r, p))[1]
        h.run()
        self.assertEqual(order[0], f"{SD46}_00 - C - CS.pdf")
        self.assertEqual(order[1], "notes.pdf")
        self.assertEqual(order[-1], "unrelated.pdf")                    # everything else comes after, in the same daytime round

    def test_byte_budget_stops_the_round_and_the_next_one_continues(self):
        for i in range(5):
            put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_0{i} - RC.pdf", bytes([65 + i]) * 1000)
        self.crawl()
        h1 = self.hasher().run(budget_bytes=2500)
        self.assertEqual(h1["hashed"], 3)
        self.assertEqual(h1["pending_left"], 2)
        h2 = self.hasher().run(budget_bytes=2500)
        self.assertEqual(h2["pending_left"], 0)

    def test_unreadable_file_is_marked_error_and_retried_on_request(self):
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf")
        self.crawl()
        self.fs.fail_dirs["_00 - RC.pdf"] = PermissionError
        for i in range(FI.HASH_ERR_MAX):                    # one bad run is not an error: it needs HASH_ERR_MAX of them
            self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='error'"), 0)
            h = self.hasher().run()
            self.assertEqual((h["hashed"], h["errors"]), (0, 1))
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='error'"), 1)
        self.fs.fail_dirs.clear()
        self.hasher().run()
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 0)     # errors wait ...
        self.hasher().run(retry_errors=True)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 1)

    def test_verdict_overrides_kind_with_full_confidence(self):
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00.pdf", b"%PDF cover")
        self.crawl()
        self.hasher().run()
        sha = self.db.execute("SELECT sha256 FROM files").fetchone()[0]
        self.assertEqual(FI.set_verdict(self.db, sha, "full"), 1)
        h = FI.lookup("SD-MEC-0046", db=self.dbp)[0]
        self.assertEqual((h.kind, h.conf), ("full", 1.0))


class Reading(Base):
    def setUp(self):
        super().setUp()
        build_tree(self.root)
        self.crawl()
        self.db.commit()

    def test_lookup_kinds_revs_and_order(self):
        hits = FI.lookup("SD-MEC-0046", db=self.dbp)
        self.assertEqual({(h.kind, h.rev) for h in hits},
                         {("submitted", 0), ("rc", 0), ("submitted", 1), ("cs", 1)})
        kinds = [h.kind for h in hits]
        self.assertEqual(kinds, sorted(kinds))                                       # grouped by kind ...
        subm = [h.rev for h in hits if h.kind == "submitted"]
        self.assertEqual(subm, sorted(subm, reverse=True))                           # ... the newest revision first in a kind
        self.assertEqual([h.kind for h in FI.lookup("SD-MEC-0046", 1, "cs", db=self.dbp)], ["cs"])
        self.assertEqual({h.rev for h in FI.lookup(("SD", "MEC", 46), kinds=["rc", "cs"], db=self.dbp)}, {0, 1})
        self.assertEqual(len(FI.lookup("sd mec 46", db=self.dbp)), 4)                # spellings of the number
        self.assertEqual(FI.lookup("SD-MEC-9999", db=self.dbp), [])
        h = FI.lookup("SD-MEC-0046", 1, "cs", db=self.dbp)[0]
        self.assertTrue(Path(h.path).is_file())
        self.assertEqual(h.source, "server")
        self.assertEqual(h.disc_folder, "MEP/Mechanical")
        self.assertTrue(h.name_safe)

    def test_reclassify_applies_new_rules_and_keeps_verdicts(self):
        self.db.execute("UPDATE files SET kind='other', conf=0.1, rev=NULL")
        self.db.commit()
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock)
        h.run()
        sha = self.db.execute("SELECT sha256 FROM files WHERE name LIKE '%_00.pdf' AND ref_key='SD-MEC-0046'").fetchone()[0]
        FI.set_verdict(self.db, sha, "cover")
        n = FI.reclassify(self.db)
        self.assertGreaterEqual(n, 7)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE kind='cs'"), 2)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE kind='cover' AND conf=1.0"), 1)

    def test_gone_files_only_when_asked(self):
        p = self.root / f"02- Shop Drawings/MEP/Mechanical/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf"
        p.unlink()
        touch_dir(p.parent)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.crawl()
        self.assertEqual([h.kind for h in FI.lookup("SD-MEC-0046", 0, "rc", db=self.dbp)], [])
        gone = FI.lookup("SD-MEC-0046", 0, "rc", db=self.dbp, include_gone=True)
        self.assertEqual([h.present for h in gone], [False])

    def test_dirs_for_gives_the_reference_folder(self):
        d = FI.dirs_for("SD-MEC-0046", db=self.dbp)
        self.assertEqual(len(d), 1)
        self.assertTrue(Path(d[0]).is_dir())
        self.assertEqual(Path(d[0]).name, SD46)
        self.assertEqual(FI.dirs_for("SD-MEC-9999", db=self.dbp), [])

    def test_status_is_counts_and_times_only(self):
        st = FI.status(db=self.dbp)
        self.assertEqual((st["files"], st["gone"], st["pending_dirs"]), (8, 0, 0))
        self.assertEqual(st["kinds"]["cs"], 2)
        self.assertTrue(st["roots"][0]["online"])
        self.assertIsNotNone(st["roots"][0]["last_full_at"])
        self.assertEqual(st["schema_version"], 1)
        self.assertNotIn(str(self.root), repr(st))
        self.assertEqual(FI.status(db=self.tmp / "nothing.sqlite"), {"exists": False})

    def test_readers_are_read_only_and_see_wal_writes(self):
        con = FI.connect(self.dbp, readonly=True)
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("DELETE FROM files")
        con.close()
        self.assertEqual(self.db.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")


class ReviewFixes(Base):
    """The Opus review of 24 Nov: write-lock hygiene, lock races, shared-read opens, lexical settings, fail-closed hours,
    error rows, the three-digit revision, lookup order, dead shares."""

    # ---- HIGH: the hasher never holds the write lock across file reads
    def test_hasher_commits_each_file_so_a_writer_is_never_locked_out(self):
        for i in range(4):
            put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_0{i} - RC.pdf", bytes([70 + i]) * 500)
        self.crawl()
        other = FI.connect(self.dbp)
        other.execute("PRAGMA busy_timeout=100")
        seen = []

        def hook(path):                                       # the hasher is mid-run, between two files
            other.execute("INSERT OR REPLACE INTO meta(name, value) VALUES('probe', ?)", (str(len(seen)),))
            other.commit()
            seen.append(1)
        self.fs.on_read = hook
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        other.close()
        self.assertEqual((h["hashed"], len(seen)), (4, 4))      # every probe write got through while the hasher ran

    def test_hasher_and_crawler_running_together(self):
        for i in range(30):
            put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_{i:02d} - RC.pdf", bytes([65 + i % 20]) * 800)
        self.crawl()
        errors, stop = [], threading.Event()
        slow = TickFs(Clock())
        slow.on_read = lambda p: __import__("time").sleep(0.03)

        def hasher():
            con = FI.connect(self.dbp)
            try:
                FI.Hasher(con, fs=slow, clock=__import__("time").time).run(any_hour=True)
            except Exception as e:                           # noqa: BLE001
                errors.append(repr(e))
            finally:
                con.close()
                stop.set()
        t = threading.Thread(target=hasher)
        t.start()
        con2 = FI.connect(self.dbp)
        con2.execute("PRAGMA busy_timeout=300")                # a crawler that waits 0.3 s must still get its writes in
        cr = FI.Crawler(con2, [{"path": str(self.root), "kind": "server", "label": "share"}], clock=__import__("time").time,
                        threads=1)
        n = 0
        while not stop.is_set() and n < 200:
            put(self.root, f"05- Technical Submittal/New/f{n}.pdf", f"%PDF new {n}".encode())
            touch_dir(self.root / "05- Technical Submittal/New")
            try:
                cr.run(30, any_hour=True)
            except Exception as e:                           # noqa: BLE001
                errors.append(repr(e))
                break
            n += 1
        t.join(30)
        con2.close()
        self.assertEqual(errors, [])
        self.assertGreater(n, 1)
        self.assertGreaterEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 30)

    def test_the_parent_relist_after_a_missing_dir_does_not_hold_the_write_lock(self):
        build_tree(self.root)
        self.crawl()
        other = FI.connect(self.dbp)
        other.execute("PRAGMA busy_timeout=100")
        wrote = []
        victim = "03- Material Submission/Civil/HVP-PLAZA-MAT-CIV-NGB-KES-0012"
        orig = self.fs.scandir

        def scan(path):                                       # the parent is being listed: a second writer must get in
            if path.replace("\\", "/").endswith("03- Material Submission/Civil"):
                other.execute("INSERT OR REPLACE INTO meta(name, value) VALUES('p', '1')")
                other.commit()
                wrote.append(1)
            return orig(path)
        self.fs.scandir = scan
        shutil.rmtree(self.root / victim)
        touch_dir(self.root / "03- Material Submission/Civil")
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.crawl()
        other.close()
        self.assertTrue(wrote)

    # ---- MEDIUM 1: lock races
    def test_lock_unparsable_file_is_fresh_until_its_mtime_is_old(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "crawler.lock"
            path.write_text("{not json", encoding="utf-8")
            self.assertFalse(FI.FileLock(path).acquire())            # fresh by mtime: somebody is writing it
            old = path.stat().st_mtime - FI.LOCK_STALE_S - 100
            os.utime(path, (old, old))
            lk = FI.FileLock(path)
            self.assertTrue(lk.acquire())
            lk.release()

    def test_lock_of_a_dead_owner_is_released_at_once_and_a_live_one_is_never_taken(self):
        code = "import sys; from zevbot import fileindex as FI; assert FI.FileLock(sys.argv[1]).acquire()"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "crawler.lock"
            subprocess.run([sys.executable, "-c", code, str(path)], check=True)     # exits without releasing
            lk = FI.FileLock(path)
            self.assertTrue(lk.acquire())
            self.assertFalse(FI.FileLock(path).acquire())                           # this process is alive
            d_ = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**d_, "start": "1"}), encoding="utf-8")     # the pid was reused
            self.assertTrue(FI.FileLock(path).acquire())

    def test_lock_of_another_machine_waits_for_the_stale_time(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "crawler.lock"
            path.write_text(json.dumps({"pid": 2 ** 22 + 1, "ts": time.time(), "token": "x", "start": "1",
                                        "host": "elsewhere"}), encoding="utf-8")
            self.assertFalse(FI.FileLock(path).acquire())

    def test_lock_only_its_owner_refreshes_or_removes_it(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock()
            path = Path(d) / "crawler.lock"
            a, b = FI.FileLock(path, clock), FI.FileLock(path, clock)
            self.assertTrue(a.acquire())
            clock.tick(FI.LOCK_STALE_S + 1)
            self.assertTrue(b.acquire())                             # a crashed / stalled: b took it over
            clock.tick(60)
            self.assertFalse(a.beat())                               # a notices it lost the lock ...
            self.assertFalse(a.held)
            a.release()                                              # ... and must not remove b's lock
            self.assertTrue(path.exists())
            self.assertFalse(FI.FileLock(path, clock).acquire())
            self.assertTrue(b.beat())
            b.release()
            self.assertFalse(path.exists())

    def test_lock_beat_writes_through_a_temp_file_and_leaves_a_whole_lock(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock()
            path = Path(d) / "crawler.lock"
            a = FI.FileLock(path, clock)
            self.assertTrue(a.acquire())
            clock.tick(100)
            with mock.patch.object(Path, "write_text", autospec=True, side_effect=Path.write_text) as w:
                self.assertTrue(a.beat())
                targets = [c.args[0].name for c in w.call_args_list]
            self.assertTrue(all(n.endswith(".tmp") for n in targets) and targets)    # never in place
            import json
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["ts"], clock.t)
            self.assertEqual([p.name for p in Path(d).iterdir()], ["crawler.lock"])
            a.release()

    def test_a_stale_lock_is_taken_by_exactly_one_of_many(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "crawler.lock"
            old = Clock(T0 - FI.LOCK_STALE_S - 500)
            seed = FI.FileLock(path, old)
            self.assertTrue(seed.acquire())
            seed.held = False                                        # it "crashed": the file stays, stale
            locks = [FI.FileLock(path, Clock()) for _ in range(8)]
            got, barrier = [], threading.Barrier(len(locks))

            def go(lk):
                barrier.wait()
                got.append(lk.acquire())
            ts = [threading.Thread(target=go, args=(lk,)) for lk in locks]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(sum(got), 1)
            for lk in locks:
                lk.release()
            self.assertEqual(list(Path(d).iterdir()), [])             # no stale.* leftovers

    def test_a_crawler_stops_when_it_loses_its_lock(self):
        with tempfile.TemporaryDirectory() as d:
            build_tree(self.root)
            lk = FI.FileLock(Path(d) / "crawler.lock", self.clock)
            self.assertTrue(lk.acquire())
            cr = self.crawler(lock=lk)
            lk.held = False                                          # somebody took it over
            c = cr.run(600)
            self.assertEqual(c.get("lock_lost"), 1)
            self.assertEqual(self.n("SELECT COUNT(*) FROM files"), 0)

    # ---- MEDIUM 2: shared-read opens
    @unittest.skipUnless(sys.platform == "win32", "FILE_SHARE flags are a Windows matter")
    def test_reading_does_not_block_a_rename_or_delete(self):
        p = put(self.root, "a/big.pdf", b"x" * (3 << 20))
        fs = FI.RealFs()
        it = fs.chunks(str(p), 1 << 20)
        self.assertEqual(len(next(it)), 1 << 20)                    # the handle is open and mid-read
        moved = p.with_name("moved.pdf")
        os.rename(p, moved)                                         # a plain open() would raise PermissionError here
        self.assertEqual(len(next(it)) + (1 << 20), 2 << 20)
        it.close()
        h = FI.open_shared(str(moved))
        os.remove(moved)                                            # delete while a handle is open
        self.assertEqual(len(h.read(10)), 10)
        h.close()

    def test_open_shared_reads_and_reports_missing_files(self):
        p = put(self.root, "a/x.pdf", b"%PDF-1.4 abc")
        with FI.open_shared(str(p)) as f:
            self.assertEqual(f.read(), b"%PDF-1.4 abc")
        with self.assertRaises(FileNotFoundError):
            FI.open_shared(str(self.root / "a" / "nope.pdf"))
        self.assertEqual(FI.RealFs().read_edges(str(p), p.stat().st_size)[0], b"%PDF-1.4 abc")

    # ---- MEDIUM 3: settings is lexical
    def test_settings_never_touches_the_share(self):
        share = str(self.root)
        cfg = {"paths": {"gmail_index": str(self.tmp / "state" / "gmail_index.sqlite")},
               "transmittals": {"server_roots": [share]}}

        def guard(fn):
            def inner(p, *a, **k):
                self.assertNotIn(share, str(p), "the share was touched")
                return fn(p, *a, **k)
            return inner
        with mock.patch.object(FR, "_is_link", guard(FR._is_link)), mock.patch.object(FR, "_real", guard(FR._real)), \
                mock.patch("os.path.realpath", guard(os.path.realpath)), mock.patch("os.path.islink", guard(os.path.islink)), \
                mock.patch("os.scandir", guard(os.scandir)):
            s = FI.settings(cfg)
            self.assertTrue(FI.root_ok(share))
        self.assertEqual([r["path"] for r in s["roots"]], [share])

    def test_the_disk_checks_run_inside_a_crawl_and_refuse_a_link_root(self):
        build_tree(self.root)
        with mock.patch.object(FR, "_is_link", return_value=True):
            c = self.crawl()
        self.assertEqual(c["roots_refused"], 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files"), 0)
        self.assertFalse(FI.root_runtime_ok(str(self.root), [FR._real(self.tmp)]))              # around / inside a deny folder
        self.assertTrue(FI.root_runtime_ok(str(self.root), []))

    # ---- MEDIUM 4: hours fail closed
    def test_the_gate_is_closed_by_default_and_opens_only_on_request(self):
        build_tree(self.root)
        self.clock.t = dt.datetime(2026, 11, 24, 3, 0).timestamp()
        self.assertEqual(self.crawler().run(600), {"outside_hours": 1})                # no hours argument: still closed
        self.assertEqual(FI.Hasher(self.db, fs=self.fs, clock=self.clock).run(), {"outside_hours": 1})
        self.assertEqual(self.n("SELECT COUNT(*) FROM files"), 0)
        self.assertGreater(self.crawler().run(600, any_hour=True)["dirs_listed"], 0)   # an explicit bypass
        self.assertGreater(FI.Hasher(self.db, fs=self.fs, clock=self.clock).run(any_hour=True)["hashed"], 0)
        self.assertEqual(self.crawler().run(600, hours="garbage"), {"outside_hours": 1})   # a bad window falls back to the default

    def test_a_run_stops_when_the_window_closes_midway(self):
        build_tree(self.root)
        self.clock.t = dt.datetime(2026, 11, 24, 18, 59, 40).timestamp()
        self.fs.cost = 15.0                                           # each listing costs 15 s: the window ends at 19:00
        c = self.crawl()
        self.assertEqual(c.get("window_closed"), 1)
        self.assertLessEqual(c["dirs_listed"], 3)
        self.assertGreater(c["pending_dirs"], 0)
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf")
        self.fs.cost = 0.0
        self.clock.t = dt.datetime(2026, 11, 24, 10, 0).timestamp()
        self.crawl()
        self.clock.t = dt.datetime(2026, 11, 24, 18, 59, 59).timestamp()
        self.fs.on_read = lambda p: self.clock.tick(2)                 # the second file read crosses 19:00
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual(h.get("window_closed"), 1)
        self.assertLessEqual(h["hashed"], 2)

    def test_the_budget_is_clamped_to_the_configured_ceiling(self):
        self.assertEqual(FI.clamp_budget(99999, 600, 1800), 1800)
        self.assertEqual(FI.clamp_budget(None, 600, 1800), 600)
        self.assertEqual(FI.clamp_budget(0, 300, 1800), 300)
        self.assertEqual(FI.clamp_budget(-5, 300, 1800), 1.0)
        s = FI.settings({"paths": {"gmail_index": str(self.tmp / "g.sqlite")}, "file_index": {"max_budget_s": 900}})
        self.assertEqual(s["max_budget_s"], 900)

    # ---- MEDIUM 5: a share blip does not park important files in "error"
    def test_a_share_blip_leaves_the_files_pending_and_the_root_offline(self):
        for i in range(8):
            put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_0{i} - RC.pdf", bytes([70 + i]) * 300)
        self.crawl()
        self.fs.fail_dirs[" - RC.pdf"] = PermissionError              # every read fails: the share is blipping
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual(h.get("aborted_errors"), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='error'"), 0)       # nothing is parked in error
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='pending'"), 8)
        self.assertEqual(self.n("SELECT online FROM roots"), 0)
        self.fs.offline = True                                                                # the share is really down
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual((h["offline"], h.get("back_online", 0)), (8, 0))                      # the re-probe fails: it waits
        self.assertEqual(self.n("SELECT online FROM roots"), 0)
        self.fs.offline = False
        self.fs.fail_dirs.clear()
        self.crawl()                                                                          # the crawler brings the root back
        self.assertEqual(self.n("SELECT online FROM roots"), 1)
        self.assertEqual(FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()["hashed"], 8)

    def test_hash_reprobes_an_offline_root_and_goes_on_without_a_crawl(self):
        """Fix (a), 26 Nov: one network blip set online=0 and hashing skipped every file until the next crawl. The hasher now
        probes an offline root at the start of a run (a directory, plus one stat) and hashes as soon as it answers."""
        for i in range(3):
            put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_0{i} - RC.pdf", bytes([80 + i]) * 300)
        self.crawl()
        self.db.execute("UPDATE roots SET online=0")                                          # the blip, as the old run left it
        self.db.commit()
        self.fs.offline = True
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual((h["hashed"], h["offline"], h.get("back_online", 0)), (0, 3, 0))      # still down: nothing changes
        self.assertEqual(self.n("SELECT online FROM roots"), 0)
        self.fs.offline = False                                                               # the share is back; NO crawl runs
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual((h["back_online"], h["hashed"], h["offline"]), (1, 3, 0))
        self.assertEqual(self.n("SELECT online FROM roots"), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE hash_state='done'"), 3)
        self.assertIsNotNone(self.n("SELECT last_ok_at FROM roots"))

    def test_hash_does_not_probe_a_root_that_is_online_or_not_a_directory(self):
        put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf")
        self.crawl()
        before = self.fs.calls
        FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual(FI.Hasher(self.db, fs=self.fs, clock=self.clock).run().get("probed_offline", 0), 0)
        self.db.execute("UPDATE roots SET online=0, path=?", (str(self.root / "gone-folder"),))   # a path that is not a directory
        self.db.commit()
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual((h["probed_offline"], h.get("back_online", 0)), (1, 0))
        self.assertEqual(self.n("SELECT online FROM roots"), 0)
        self.assertGreater(self.fs.calls, before)

    def test_a_vanished_file_stays_pending_for_the_crawler_to_judge(self):
        p = put(self.root, f"02- Shop Drawings/A/{SD46}/R0/SOFT COPY/{SD46}_00 - RC.pdf")
        self.crawl()
        p.unlink()
        h = FI.Hasher(self.db, fs=self.fs, clock=self.clock).run()
        self.assertEqual((h["hashed"], h["missing"], h["errors"]), (0, 1, 0))
        self.assertEqual(self.n("SELECT hash_state FROM files"), "pending")
        self.assertEqual(self.n("SELECT hash_err FROM files"), 0)

    # ---- MEDIUM 6: the three-digit revision belongs to the reference's own number
    def test_three_digit_revision_only_after_the_refs_own_number(self):
        c = FI.classify(f"x/{SD46} DWG ME-1201-002.pdf")
        self.assertIsNone(c["rev"])
        self.assertNotIn("rev3", c["flags"])
        c = FI.classify(f"02- Shop Drawings/MEP/{SD46}/R0/SOFT COPY/{SD46} DWG ME-1201-001.pdf")
        self.assertEqual(c["rev"], 0)                                 # the Rn folder decides, not the sheet number
        self.assertNotIn("rev3", c["flags"])
        c = FI.classify(f"x/{SD46} Chillers 2025-010.pdf")
        self.assertIsNone(c["rev"])
        c = FI.classify(f"x/{SD46}_000-Revise & Resubmit (C)- ZONE 01 - CS.pdf")
        self.assertEqual((c["rev"], c["flags"]), (0, "rev3"))
        c = FI.classify(f"x/{SD46}-001 layout.pdf")
        self.assertEqual((c["rev"], c["flags"]), (1, "rev3"))

    # ---- MEDIUM 7: lookup order and inactive roots
    def test_lookup_orders_revisions_newest_first_within_a_kind_and_skips_inactive_roots(self):
        for rev in range(3):
            put(self.root, f"02- Shop Drawings/A/{SD46}/R{rev}/SOFT COPY/{SD46}_0{rev} - C - CS.pdf", f"%PDF cs {rev}".encode())
        self.crawl()
        hits = FI.lookup("SD-MEC-0046", kinds="cs", db=self.dbp)
        self.assertEqual([h.rev for h in hits], [2, 1, 0])
        FI.Crawler(self.db, [{"path": str(self.tmp / "other"), "kind": "server", "label": "other"}])    # the root left the config
        self.assertEqual(FI.lookup("SD-MEC-0046", db=self.dbp), [])
        self.assertEqual(FI.dirs_for("SD-MEC-0046", db=self.dbp), [])

    # ---- LOW
    def test_a_share_that_dies_mid_run_answers_not_found_and_the_run_stops(self):
        build_tree(self.root)
        for i in range(150):
            put(self.root, f"05- Technical Submittal/G{i}/f.pdf", b"%PDF g")
        self.crawl()
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        self.fs.calls = 0
        self.fs.drop_after = 3                                         # three good calls, then FileNotFoundError for everything
        before = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        c = self.crawl()
        self.assertEqual(c["offline_roots"], 1)
        self.assertEqual(c.get("parent_relists", 0), 0)
        self.assertLessEqual(self.fs.calls, 3 + 64 + 3)                # one batch of probes and the reachability check, not 150+
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), before)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE gone_at IS NOT NULL"), 0)

    def test_an_empty_root_listing_is_never_believed(self):
        build_tree(self.root)
        self.crawl()
        before = self.n("SELECT COUNT(*) FROM files WHERE present=1")
        self.fs.empty_dirs.add("/share")
        touch_dir(self.root)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        c = self.crawl()
        self.assertEqual(c["empty_root"], 1)
        self.assertEqual(c["offline_roots"], 1)
        c2 = self.crawl()                                              # and not on the second look either
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE present=1"), before)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE gone_at IS NOT NULL"), 0)
        self.assertEqual(c2["offline_roots"] + c2.get("empty_root", 0) >= 1, True)

    def test_name_safe_is_empty_not_the_raw_name_when_the_vault_cannot_load(self):
        put(self.root, "02- Shop Drawings/A/20261124070227 plan 0501234567.pdf")
        with mock.patch("zevbot.brain.vault.redact", side_effect=RuntimeError("vault unavailable")):
            self.assertEqual(FI.safe_name("anything 0501234567.pdf"), "")
            c = self.crawl()
        self.assertEqual(c["name_safe_empty"], 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM files WHERE name_safe=''"), 1)
        self.assertEqual(FI.safe_name("x.pdf"), "x.pdf")
        self.assertEqual(FI.reclassify(self.db) >= 0, True)                           # reclassify fills it once the vault loads
        self.assertNotEqual(self.db.execute("SELECT name_safe FROM files").fetchone()[0], "")

    def test_status_words_without_a_letter_and_the_code_word(self):
        c = FI.classify(f"x/{SD46}/R1/{SD46}_01 - Revise and Resubmit - CS.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"]), ("cs", "C", 1))
        c = FI.classify(f"x/{SD46}/R1/{SD46}_01 Approved as Noted - CS.pdf")
        self.assertEqual((c["kind"], c["code"]), ("cs", "B"))
        c = FI.classify(f"x/{SD46}/R1/{SD46}_01 Revise and Resubmit.pdf")
        self.assertEqual((c["kind"], c["code"], c["conf"]), ("cs", "C", 0.5))
        c = FI.classify(f"x/{SD46}/R1/{SD46}-CodeC.pdf")
        self.assertEqual((c["kind"], c["code"], c["rev"], c["flags"]), ("cs", "C", 1, "codeword"))
        c = FI.classify(f"x/{SD46}/R1/{SD46}-CodeX.pdf")
        self.assertEqual((c["kind"], c["code"]), ("cs", "X"))
        c = FI.classify(f"x/{SD46}/R0/{SD46}_00 Rejected - RC.pdf")                    # an NCR-style status before RC stays an rc
        self.assertEqual(c["kind"], "rc")

    def test_the_old_hash_error_column_is_added_to_an_existing_store(self):
        con = sqlite3.connect(str(self.tmp / "old.sqlite"))
        con.executescript(FI.SCHEMA.replace(", hash_err INTEGER DEFAULT 0", ""))
        con.commit()
        con.close()
        con = FI.connect(self.tmp / "old.sqlite")
        self.assertIn("hash_err", {r[1] for r in con.execute("PRAGMA table_info(files)")})
        con.close()

    def test_a_transient_read_error_does_not_give_up_the_lock(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock()
            path = Path(d) / "crawler.lock"
            lk = FI.FileLock(path, clock)
            self.assertTrue(lk.acquire())
            clock.tick(100)
            orig = Path.read_text

            def flaky(self_, *a, **k):
                if self_ == path:
                    raise PermissionError("busy")
                return orig(self_, *a, **k)
            with mock.patch.object(Path, "read_text", autospec=True, side_effect=flaky):
                self.assertTrue(lk.beat())                                   # unreadable: still ours
                self.assertTrue(lk.held)
            clock.tick(1)
            self.assertTrue(lk.beat())                                       # the next beat refreshes it normally
            import json
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["ts"], clock.t)
            path.write_text("{garbage", encoding="utf-8")                    # torn / unparsable: also kept, not dropped
            clock.tick(100)
            self.assertTrue(lk.beat())
            self.assertTrue(lk.held)
            lk.release()                                                      # and release still removes it
            self.assertFalse(path.exists())

    def test_the_lock_is_given_up_only_when_gone_or_another_token(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock()
            path = Path(d) / "crawler.lock"
            lk = FI.FileLock(path, clock)
            self.assertTrue(lk.acquire())
            path.unlink()
            clock.tick(100)
            self.assertFalse(lk.beat())
            self.assertFalse(lk.held)
            other = FI.FileLock(path, clock)
            self.assertTrue(other.acquire())
            lk2 = FI.FileLock(path, clock)
            lk2.held, lk2.token, lk2._beat = True, "not-the-token", 0.0
            self.assertFalse(lk2.beat())
            self.assertTrue(path.exists())
            other.release()

    def test_a_changed_dir_loop_stops_when_the_root_failed(self):
        build_tree(self.root)
        self.crawl()
        for d in ("02- Shop Drawings", "03- Material Submission", "01- Correspondence", "05- Technical Submittal"):
            touch_dir(self.root / d)
        self.clock.tick(FI.RESTAT_MIN_S + 100)
        cr = self.crawler()
        orig = cr._list_dir
        calls = []

        def fail_after_first(root, d):
            calls.append(d["id"])
            orig(root, d)
            cr._root_failed = True                                           # the share dropped while listing the first one
        cr._list_dir = fail_after_first
        c = cr.run(600)
        self.assertEqual(c["changed_dirs"], 1)
        self.assertEqual(len(calls), 1)

    def test_the_word_code_needs_a_dash_or_underscore(self):
        c = FI.classify(f"02- Shop Drawings/MEP/{SD46}/R0/SOFT COPY/{SD46}_00 Fire Code B.pdf")
        self.assertEqual((c["kind"], c["rev"], c["code"]), ("submitted", 0, None))
        self.assertNotIn("codeword", c["flags"])
        c = FI.classify(f"x/{SD46}/R1/{SD46}_Code B.pdf")
        self.assertEqual((c["kind"], c["code"]), ("cs", "B"))
        self.assertEqual(FI.classify(f"x/{SD46}/R1/{SD46} Code C.pdf")["kind"], "other")

    def test_dead_code_is_gone(self):
        src = Path(FI.__file__).read_text(encoding="utf-8")
        for name in ("_OLD_CODE", "_FLAG =", "finally:\n            pass"):
            self.assertNotIn(name, src)



class LockAndSettings(unittest.TestCase):
    def test_one_crawler_and_stale_takeover(self):
        with tempfile.TemporaryDirectory() as d:
            clock = Clock()
            a = FI.FileLock(Path(d) / "crawler.lock", clock)
            b = FI.FileLock(Path(d) / "crawler.lock", clock)
            self.assertTrue(a.acquire())
            self.assertFalse(b.acquire())
            clock.tick(FI.LOCK_STALE_S + 1)                  # nobody refreshed it: a crashed run
            self.assertTrue(b.acquire())
            b.release()
            self.assertTrue(a.acquire())
            a.release()

    def test_settings_roots_hours_and_store_dir(self):
        with tempfile.TemporaryDirectory() as d:
            root, local = Path(d) / "share", Path(d) / "mine"
            root.mkdir()
            local.mkdir()
            cfg = {"paths": {"gmail_index": str(Path(d) / "state" / "gmail_index.sqlite")},
                   "transmittals": {"server_roots": [str(root), str(Path(d) / "Accounts Data" / "x")],
                                    "local_roots": [str(local)]},
                   "file_index": {"roots": [str(local)], "store_dir": str(Path(d) / "elsewhere"), "hours": "08:00-17:00"}}
            s = FI.settings(cfg)
            self.assertEqual([r["path"] for r in s["roots"]], [str(root)])           # the submittals tree only
            self.assertEqual(s["rejected"], 1)
            self.assertEqual(s["db"], Path(d) / "state" / "fileindex" / "files.sqlite")
            self.assertEqual(s["store_dir"], Path(d) / "elsewhere")
            self.assertEqual(s["hours"], "08:00-17:00")
            s2 = FI.settings({"paths": cfg["paths"], "transmittals": cfg["transmittals"]})
            self.assertEqual(s2["hours"], "07:00-19:00")
            self.assertEqual(s2["store_dir"], Path(d) / "state" / "fileindex" / "blobs")
            self.assertFalse((Path(d) / "elsewhere").exists())                       # nothing is written there by the index


if __name__ == "__main__":
    unittest.main()
