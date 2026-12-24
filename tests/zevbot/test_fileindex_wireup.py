"""B3: the file index wired in, "index first, then live fallback" (design 24 Nov 2026, section 4).

Index-first lookups (find_on_server, the watcher, the page counter, mail attachments), the re-check before a file is
served, the live fallback (and the marked row), index errors and a locked store that never break a reply, the Index and
Index age rows of the not-found card, the rule that a consultant return is only named when the index shows one, and the
autosync `files` / `mail_attachments` steps. Synthetic names, temporary trees and stores only; nothing touches the share,
Gmail or WhatsApp.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from zevbot import fileindex as FI
from zevbot import housestyle as HS
from zevbot import mailfiles as MF
from zevbot import pagecount as PC
from zevbot import transmittals as TX
from zevbot.dc import autosync as AS
from tests.zevbot import test_transmittals as T0
from tests.zevbot.test_dc_autosync import FakeRunner, make_gmail_index
from tests.qa.test_old_names import CS_NAME, FULL, REF, ROW

CS = T0.CS
DUBAI = dt.timezone(dt.timedelta(hours=4))
MID = "18c0ffee00000001"
TID = "28c0ffee00000001"


def pdf_bytes(pages: int) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((60, 80), f"synthetic page {i + 1}", fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


class Tree(unittest.TestCase):
    """A synthetic share with the ref folder of SD-MEC-0046 (the share's old naming), crawled into a temporary store."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-wire-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "share" / "4. SUBMITTALS"
        self.dir = self.root / "02- Shop Drawings" / "MEP" / "Mechanical" / FULL
        self.fidir = self.tmp / "fi"
        self.dbp = self.fidir / "files.sqlite"
        self.index = T0.make_index(self.tmp / "g.sqlite", list(T0.ROWS) + [ROW])
        self.cfg = {"paths": {"gmail_index": str(self.index)},
                    "transmittals": {"server_roots": [str(self.root)], "dir": str(self.tmp / "tx")},
                    "file_index": {"dir": str(self.fidir)}}
        self.logs: list = []

    def tree(self, cs: bool = True, submitted: bool = True):
        if cs:
            T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=2)
        if submitted:
            T0.make_form(self.sub(), FULL, 0, "signed")

    def sub(self) -> Path:
        """The submitted copy where the share keeps it: R0 / SOFT COPY (a plain <ref>_00.pdf beside the ref folder reads
        as an 'other' file to the index)."""
        return self.dir / "R0" / "SOFT COPY" / f"{FULL}_00.pdf"

    def crawl(self, clock=None) -> dict:
        con = FI.connect(self.dbp)
        try:
            return FI.Crawler(con, [{"path": str(self.root), "kind": "server", "label": "share"}], threads=1,
                              **({"clock": clock} if clock else {})).run(600.0, any_hour=True)
        finally:
            con.close()

    def q(self, sql, *a):
        con = sqlite3.connect(str(self.dbp))
        try:
            return con.execute(sql, a).fetchall()
        finally:
            con.close()


class TestIndexFirst(Tree):
    def test_everything_still_there_is_a_hit_and_the_folder_is_the_answer(self):
        self.tree()
        self.crawl()
        ans = FI.index_first(self.cfg, REF, log=self.logs.append)
        self.assertEqual((ans.state, ans.stale), ("hit", 0))
        self.assertEqual(ans.dirs, [str(self.dir)])
        self.assertGreaterEqual(ans.checked, 2)

    def test_a_gone_file_marks_its_row_and_asks_the_live_search(self):
        self.tree()
        self.crawl()
        (self.dir / CS_NAME).unlink()
        ans = FI.index_first(self.cfg, REF, log=self.logs.append)
        self.assertEqual((ans.state, ans.stale), ("stale", 1))
        self.assertEqual(ans.dirs, [])
        flags = self.q("SELECT flags FROM files WHERE kind='cs'")[0][0]
        self.assertIn("stale", flags)
        self.assertEqual(self.q("SELECT COUNT(*) FROM dirs WHERE listed_at IS NULL AND present=1")[0][0], 1)   # re-list queued
        self.assertEqual(self.q("SELECT COUNT(*) FROM files WHERE present=0")[0][0], 0)       # only a listing says "gone"

    def test_a_changed_file_size_or_mtime_is_stale(self):
        self.tree()
        self.crawl()
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=5)                   # another size
        self.assertEqual(FI.index_first(self.cfg, REF).state, "stale")
        self.crawl()                                                                            # the re-list takes the new size
        self.assertEqual(FI.index_first(self.cfg, REF).state, "hit")
        p = self.sub()
        m = p.stat().st_mtime + 600
        os.utime(p, (m, m))                                                                     # same size, a newer mtime
        self.assertEqual(FI.index_first(self.cfg, REF).state, "stale")

    def test_an_unreachable_share_is_not_a_hit_and_not_an_error(self):
        self.tree()
        self.crawl()
        ans = FI.index_first(self.cfg, REF, isdir=lambda p: False, log=self.logs.append)
        self.assertEqual(ans.state, "offline")
        self.assertEqual(self.q("SELECT COUNT(*) FROM files WHERE flags LIKE '%stale%'")[0][0], 0)   # nothing marked

    def test_no_row_or_no_store_or_the_index_off_is_no_answer(self):
        self.assertEqual(FI.index_first(self.cfg, REF).state, "none")                           # no store yet
        self.tree()
        self.crawl()
        self.assertEqual(FI.index_first(self.cfg, ("SD", "MEC", 99)).state, "none")             # a reference it never saw
        off = {**self.cfg, "file_index": {"dir": str(self.fidir), "enabled": False}}
        self.assertEqual(FI.index_first(off, REF).state, "disabled")

    def test_a_path_with_accounts_in_it_is_never_listed_or_answered(self):
        self.tree()
        self.crawl()
        con = sqlite3.connect(str(self.dbp))                                                    # a row that should never exist
        con.execute("UPDATE dirs SET rel=replace(rel, 'Mechanical', 'Accounts Data')")
        con.execute("UPDATE roots SET path=path || ''")
        con.commit()
        con.close()
        ans = FI.index_first(self.cfg, REF)
        self.assertNotEqual(ans.state, "hit")
        self.assertFalse([d for d in ans.dirs if "accounts" in d.lower()])

    def test_a_broken_store_never_raises_and_logs_counts_only(self):
        self.tree()
        self.crawl()
        self.dbp.write_bytes(b"this is not a database " * 50)
        for w in (self.dbp.with_name("files.sqlite-wal"), self.dbp.with_name("files.sqlite-shm")):
            w.unlink(missing_ok=True)
        ans = FI.index_first(self.cfg, REF, log=self.logs.append)
        self.assertEqual(ans.state, "error")
        self.assertTrue(self.logs and all(str(self.tmp) not in m and FULL not in m for m in self.logs), self.logs)

    def test_a_locked_store_does_not_hold_the_reply_or_break_it(self):
        self.tree()
        self.crawl()
        (self.dir / CS_NAME).unlink()
        holder = sqlite3.connect(str(self.dbp), timeout=1)
        holder.execute("BEGIN IMMEDIATE")                                                       # the crawler is writing
        try:
            with mock.patch.object(FI, "WRITE_TIMEOUT_S", 0.1):
                t0 = time.monotonic()
                ans = FI.index_first(self.cfg, REF)
                self.assertLess(time.monotonic() - t0, 5)
            self.assertEqual(ans.state, "stale")                                                # still answered: the live search
            self.assertEqual(self.q("SELECT COUNT(*) FROM files WHERE flags LIKE '%stale%'")[0][0], 0)   # the mark was skipped
        finally:
            holder.rollback()
            holder.close()

    def test_files_of_other_kinds_are_checked_too_but_the_ones_that_matter_first(self):
        self.tree()
        for i in range(FI.VERIFY_MAX + 5):
            T0.make_form(self.dir / f"{FULL}_00 note {i}.pdf", FULL, 0, "letter")
        self.crawl()
        calls = []
        real = os.stat
        FI.index_first(self.cfg, REF, stat=lambda p: calls.append(p) or real(p))
        self.assertLessEqual(len(calls), FI.VERIFY_MAX)
        self.assertTrue(any(CS_NAME in c for c in calls))                                       # the cs is always among them


class TestFindOnServer(Tree):
    def cache(self):
        return TX.Cache(self.tmp / "cache")

    def test_the_index_answers_and_the_live_walk_does_not_run(self):
        self.tree()
        self.crawl()
        info: dict = {}
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            c = self.cache()
            counts = TX.find_on_server(c, self.cfg, REF, info=info, rev=0,
                                       done=lambda: CS.COMMENTED in c.sheets(REF).get(0, {}))
        rd.assert_not_called()
        self.assertEqual((info["index"], info["walked"]), ("hit", 0))
        self.assertEqual(counts["cached_commented"], 1, counts)

    def test_a_gone_file_falls_back_to_the_live_walk_and_still_finds_the_rest(self):
        self.tree()
        self.crawl()
        gone = self.sub()                                                                        # R0's submitted copy
        gone.unlink()
        info: dict = {}
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            counts = TX.find_on_server(self.cache(), self.cfg, REF, info=info, rev=0)
        rd.assert_called_once()
        self.assertEqual((info["index"], info["stale"]), ("stale", 1))
        self.assertEqual(counts["cached_commented"], 1, counts)                                  # the live walk found rev 0's

    def test_high1_a_file_in_a_folder_the_crawler_has_not_listed_yet_is_still_found(self):
        """The index lists R0 in folder A; today's commented cover of R0 landed in folder B, not crawled yet. The scan of A
        does not have it, so the live walk runs and finds B: never a not-found for a file that exists."""
        self.tree(cs=False)
        self.crawl()
        b = self.root / "02- Shop Drawings" / "MEP" / "Other" / FULL
        T0.make_form(b / CS_NAME, FULL, 0, "commented", extra_pages=2)                          # B: after the crawl
        info: dict = {}
        found: list = []
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            c = self.cache()
            counts = TX.find_on_server(c, self.cfg, REF, info=info, rev=0, found=found,
                                       done=lambda: CS.COMMENTED in c.sheets(REF).get(0, {}))
        rd.assert_called_once()                                                                  # the walk ran after the index
        self.assertEqual((info["index"], info["walked"]), ("hit", 1))
        self.assertEqual(counts["cached_commented"], 1, counts)
        self.assertIn(str(b), found)
        self.assertIn(CS.COMMENTED, self.cache().sheets(REF)[0])

    def test_high1_the_wanted_kind_decides_through_done(self):
        self.tree()                                                                              # the cs IS in the indexed folder
        self.crawl()
        c = self.cache()
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            TX.find_on_server(c, self.cfg, REF, rev=0, done=lambda: CS.COMMENTED in c.sheets(REF).get(0, {}))
        rd.assert_not_called()                                                                   # found by the index: no walk
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            TX.find_on_server(self.cache(), self.cfg, REF, rev=0, done=lambda: False)            # still missing: the walk
        rd.assert_called_once()
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            TX.find_on_server(self.cache(), self.cfg, REF, rev=0, done=mock.Mock(side_effect=RuntimeError("x")))
        rd.assert_called_once()                                                                  # a doubt is a walk

    def test_high1_no_row_of_the_wanted_revision_means_no_index_answer(self):
        self.tree()
        self.crawl()
        self.assertEqual(FI.index_first(self.cfg, REF, 3).state, "none")                        # rows exist, none of R3
        info: dict = {}
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            TX.find_on_server(self.cache(), self.cfg, REF, info=info, rev=3)
        rd.assert_called_once()
        self.assertEqual(info["index"], "none")
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:                         # no revision known: nothing to rely on
            TX.find_on_server(self.cache(), self.cfg, REF)
        rd.assert_called_once()

    def test_no_answer_runs_the_live_path_unchanged(self):
        self.tree()                                                                              # never crawled
        info: dict = {}
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            counts = TX.find_on_server(self.cache(), self.cfg, REF, info=info)
        rd.assert_called_once()
        self.assertEqual(info["index"], "none")
        self.assertEqual(counts["cached_commented"], 1, counts)

    def test_an_index_that_raises_is_logged_and_the_live_path_runs(self):
        self.tree()
        self.crawl()
        logs: list = []
        with mock.patch.object(FI, "index_first", side_effect=RuntimeError("boom with " + str(self.tmp))), \
                mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            counts = TX.find_on_server(self.cache(), self.cfg, REF, log=logs.append)
        rd.assert_called_once()
        self.assertEqual(counts["cached_commented"], 1, counts)
        self.assertTrue(logs and all(str(self.tmp) not in m for m in logs), logs)                # the type name only


class TestEvidenceAndRows(Tree):
    def add_mail_row(self, name, rev, kind, mid=MID):
        con = FI.connect(self.dbp)
        con.execute("INSERT INTO files(source, locator, name, ext, message_id, hash_state, ref_key, ref_type, disc, num, rev, "
                    "kind, present, first_seen, last_seen) VALUES('gmail',?,?, 'pdf', ?, 'remote', 'SD-MEC-0046', 'SD', 'MEC', "
                    "46, ?, ?, 1, 1, 1)", (f"{mid}/0/{name}", name, mid, rev, kind))
        con.commit()
        con.close()

    def test_a_server_submitted_copy_is_no_evidence_of_a_return(self):
        self.tree(cs=False)
        self.crawl()
        ev = FI.evidence(REF, 0, db=self.dbp)
        self.assertEqual((ev["ok"], ev["known"], ev["server"]), (True, True, {"submitted"}))
        self.assertFalse(FI.has_return(ev, []))
        self.assertFalse(FI.has_return(ev, None))
        self.assertTrue(FI.has_return(ev, [("a", "b")]))                                         # a return-direction mail

    def test_a_cs_file_on_the_server_for_that_revision_is_evidence_for_that_revision_only(self):
        self.tree(cs=False)
        T0.make_form(self.dir / "R1" / f"{FULL}_01 - C - CS.pdf", FULL, 1, "commented")
        self.crawl()
        self.assertTrue(FI.has_return(FI.evidence(REF, 1, db=self.dbp), []))
        self.assertFalse(FI.has_return(FI.evidence(REF, 0, db=self.dbp), []))                    # another key's rev: no claim

    def test_a_mail_attachment_counts_only_for_its_exact_revision_and_kind(self):
        self.tree(cs=False)
        self.crawl()
        self.add_mail_row("x - B - CS.pdf", 1, "cs")
        self.add_mail_row("plain.pdf", 0, "other", mid="18c0ffee00000002")
        self.add_mail_row("unknown rev - CS.pdf", None, "cs", mid="18c0ffee00000003")             # no revision: never counts
        self.assertFalse(FI.has_return(FI.evidence(REF, 0, db=self.dbp), []))
        self.assertTrue(FI.has_return(FI.evidence(REF, 1, db=self.dbp), []))

    def test_medium2_a_row_just_found_gone_is_never_named_by_the_card_nor_counted_as_arrived(self):
        self.tree()
        self.crawl()
        self.assertIn("cs", FI.evidence(REF, 0, db=self.dbp)["server"])
        self.assertEqual(FI.arrivals(REF, 0, 0, db=self.dbp), 2)
        (self.dir / CS_NAME).unlink()
        self.assertEqual(FI.index_first(self.cfg, REF).state, "stale")                           # the row is marked
        ev = FI.evidence(REF, 0, db=self.dbp)
        self.assertNotIn("cs", ev["server"])
        self.assertFalse(FI.has_return(ev, []))
        self.assertEqual(FI.arrivals(REF, 0, 0, db=self.dbp), 1)

    def test_medium2_a_listing_that_sees_the_file_unchanged_clears_the_mark(self):
        self.tree()
        self.crawl()
        hits = [h for h in FI.lookup(REF, 0, db=self.dbp) if h.kind == "cs"]
        self.assertEqual(FI.mark_stale(self.dbp, hits, {hits[0].locator: "changed"}), 1)
        self.assertNotIn("cs", FI.evidence(REF, 0, db=self.dbp)["server"])
        self.crawl()                                                                             # the queued re-list: unchanged
        self.assertIn("cs", FI.evidence(REF, 0, db=self.dbp)["server"])
        self.assertEqual(self.q("SELECT COUNT(*) FROM files WHERE flags LIKE '%stale%'")[0][0], 0)

    def test_medium3_only_a_complete_restat_counts_as_fresh(self):
        self.tree()
        self.crawl(clock=lambda: 1_000_000.0)
        fr = FI.freshness(db=self.dbp)
        self.assertEqual(fr["restat_at"], 1_000_000.0)
        self.assertTrue(FI.is_fresh(fr, 1_000_100.0, 7200))
        con = FI.connect(self.dbp)                                                               # a budget-cut round, later
        FI.Crawler(con, [{"path": str(self.root), "kind": "server", "label": "share"}], threads=1,
                   clock=lambda: 1_005_000.0).run(0.0, any_hour=True)
        con.close()
        fr = FI.freshness(db=self.dbp)
        self.assertEqual(fr["restat_at"], 1_000_000.0)                                          # not moved by the cut round
        self.assertEqual(fr["crawl_at"], 1_005_000.0)                                           # though the crawl ran
        self.assertFalse(FI.is_fresh(fr, 1_009_000.0, 7200))
        self.assertFalse(FI.is_fresh({**fr, "restat_at": None}, 1_000_100.0, 7200))

    def test_medium3_a_new_folder_waiting_to_be_listed_is_no_complete_restat(self):
        self.tree()
        self.crawl(clock=lambda: 1_000_000.0)
        (self.root / "02- Shop Drawings" / "MEP" / "Other").mkdir(parents=True)
        con = FI.connect(self.dbp)
        con.execute("UPDATE dirs SET listed_at=NULL WHERE rowid=(SELECT MIN(rowid) FROM dirs WHERE rel LIKE '%Mechanical')")
        con.commit()
        con.close()
        con = FI.connect(self.dbp)
        FI.Crawler(con, [{"path": str(self.root), "kind": "server", "label": "share"}], threads=1,
                   clock=lambda: 1_002_000.0).run(0.0, any_hour=True)                            # cut before it is listed
        con.close()
        self.assertEqual(FI.freshness(db=self.dbp)["restat_at"], 1_000_000.0)

    def test_medium3_the_watched_references_are_the_crawlers_hot_refs(self):
        f = self.tmp / "file_watches.json"
        f.write_text(json.dumps({"watches": {
            "a": {"status": "active", "ref": ["SD", "MEC", 46]}, "b": {"status": "done", "ref": ["SD", "LAN", 1]},
            "c": {"status": "notifying", "ref": ["MAT", "LAN", 16]}, "d": {"status": "active", "ref": "junk"}}}), encoding="utf-8")
        self.assertEqual(FI.watched_refs(f), [("SD", "MEC", 46), ("MAT", "LAN", 16)])
        self.assertEqual(FI.watched_refs(self.tmp / "none.json"), [])
        f.write_text("{damaged", encoding="utf-8")
        self.assertEqual(FI.watched_refs(f), [])

    def test_freshness_is_the_last_full_crawl_and_offline_is_said(self):
        self.tree()
        self.assertFalse(FI.freshness(db=self.dbp)["exists"])
        self.crawl()
        fr = FI.freshness(db=self.dbp)
        self.assertTrue(fr["exists"] and fr["online"] and fr["full_at"] and fr["crawl_at"])
        con = sqlite3.connect(str(self.dbp))
        con.execute("UPDATE roots SET online=0")
        con.commit()
        con.close()
        self.assertFalse(FI.freshness(db=self.dbp)["online"])

    def fresh(self, **kw):
        return {"exists": True, "online": True, "full_at": 1_000_000.0, "ok_at": 1_000_000.0, "crawl_at": 1_000_000.0, **kw}

    def test_the_rows_say_only_what_the_index_shows(self):
        ev = {"ok": True, "known": True, "server": {"submitted"}, "mail": set(), "return_mail_rows": 0}
        rows = TX.index_rows("en", 0, ev, [], self.fresh(), None, 1_000_100.0)
        self.assertEqual(rows[0][1:3], ("Index", "R0 on server: submitted copy; no return mail or comment sheet indexed"))
        self.assertNotIn("return found", rows[0][2])
        rows = TX.index_rows("en", 0, ev, None, self.fresh(), None, 1_000_100.0)                  # the mail index unreadable
        self.assertEqual(rows[0][2], "R0 on server: submitted copy")                              # nothing said about mail
        rows = TX.index_rows("en", 0, ev, [("a", "b")], self.fresh(), None, 1_000_100.0)
        self.assertEqual(rows[0][2], "R0 on server: submitted copy; return found in the mail index")
        ev2 = {**ev, "server": {"submitted", "cs"}}
        self.assertEqual(TX.index_rows("en", 0, ev2, [], self.fresh(), None, 1)[0][2],
                         "R0 on server: submitted copy, commented cover")                         # a file shows it: no mail clause
        none = {"ok": True, "known": False, "server": set(), "mail": set(), "return_mail_rows": 0}
        self.assertEqual(TX.index_rows("en", 0, none, [], self.fresh(), None, 1)[0][2], "nothing indexed for this reference")
        known_empty = {**ev, "server": set()}
        self.assertEqual(TX.index_rows("en", 2, known_empty, [], self.fresh(), None, 1)[0][2],
                         "nothing for R2 on server; no return mail or comment sheet indexed")
        self.assertEqual(TX.index_rows("en", 0, ev, [], {"exists": False}, None, 1), [])          # no file index: no rows
        self.assertEqual(TX.index_rows("en", 0, {"ok": False}, [], self.fresh(), None, 1), [])    # unreadable: no rows

    def test_the_freshness_row_in_english_and_arabic(self):
        ev = {"ok": True, "known": True, "server": {"submitted"}, "mail": set(), "return_mail_rows": 0}
        now = dt.datetime(2026, 11, 26, 12, 0, tzinfo=DUBAI)
        crawl = dt.datetime(2026, 11, 26, 11, 20, tzinfo=DUBAI).timestamp()
        mail = dt.datetime(2026, 11, 19, 23, 8, tzinfo=DUBAI)
        row = TX.index_rows("en", 0, ev, [], self.fresh(full_at=crawl), mail, now.timestamp())[1]
        self.assertEqual(row[1], "Index age")
        self.assertEqual(row[2], "server crawled 26 Nov 11:20; mail synced through 19 Nov 23:08 (over 24 h ago)")
        row = TX.index_rows("en", 0, ev, [], self.fresh(full_at=crawl - 3 * 86400), None, now.timestamp())[1]
        self.assertIn("(over 24 h ago)", row[2])
        row = TX.index_rows("en", 0, ev, [], self.fresh(full_at=None), None, now.timestamp())[1]
        self.assertEqual(row[2], "server crawl not finished yet")
        row = TX.index_rows("en", 0, ev, [], self.fresh(online=False, ok_at=crawl), None, now.timestamp())[1]
        self.assertEqual(row[2], "server offline (last seen 26 Nov 11:20)")
        ar = TX.index_rows("ar", 0, ev, [], self.fresh(full_at=crawl), mail, now.timestamp())
        self.assertEqual(ar[0][1], "الفهرس")
        self.assertIn("نوفمبر", ar[1][2])
        self.assertIn("آخر فحص كامل للسيرفر", ar[1][2])

    def test_the_card_with_the_rows_keeps_the_house_style(self):
        ev = {"ok": True, "known": True, "server": {"submitted", "rc"}, "mail": set(), "return_mail_rows": 0}
        for lang in ("en", "ar"):
            rows = TX.index_rows(lang, 0, ev, [], self.fresh(), dt.datetime(2026, 11, 19, tzinfo=DUBAI), 1_000_100.0)
            msg = TX.miss_text(lang, TX.TEXT[lang]["kind_miss"][CS.COMMENTED], FULL, 0, None,
                               {"server": "", "mail": None, "down": False}, [], extra=rows)
            self.assertEqual(HS.problems(msg), [], msg)
            self.assertIn(("*Index:*" if lang == "en" else "*الفهرس:*"), msg)


class PilotBase(T0.TestPilot):
    """The synthetic share is crawled into a temp store; the pilot reads it live (file_index.dir)."""

    def setUp(self):
        super().setUp()
        self.index = T0.make_index(self.tmp / "on.sqlite", list(T0.ROWS) + [ROW])
        self.root = self.tmp / "share" / "4. SUBMITTALS"
        self.dir = self.root / "02- Shop Drawings" / "MEP" / "Mechanical" / FULL
        self.fidir = self.tmp / "fi"
        self.dbp = self.fidir / "files.sqlite"

    def make(self, tx=None, fi=True):
        cfg = self.mcfg(roles={T0.OWNER: "owner", T0.SECOND: "dc"})
        cfg["paths"]["gmail_index"] = str(self.index)
        cfg["transmittals"] = {"dir": str(self.cache_dir), **(tx or {})}
        if fi:
            cfg["file_index"] = {"dir": str(self.tmp / "fi")}
        self.cfg = cfg
        self.p, self.ob = self.pilot(cfg, self.model)
        self.p.od_progress_s = 10.0                              # a quick lookup sends no interim card

    def crawl(self):
        con = FI.connect(self.dbp)
        try:
            FI.Crawler(con, [{"path": str(self.root), "kind": "server", "label": "share"}], threads=1).run(600.0, any_hour=True)
        finally:
            con.close()

    def go(self, text):
        n = len(self.dry())
        self.ask(text)
        self.p.wait_on_demand()
        return self.dry()[n:]


class TestPilotIndexFirst(PilotBase):
    def sub(self) -> Path:
        return self.dir / "R0" / "SOFT COPY" / f"{FULL}_00.pdf"

    def serve(self, text, cs=True):
        T0.make_form(self.sub(), FULL, 0, "signed")
        if cs:
            T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=2)
        self.crawl()
        self.make({"server_roots": [str(self.root)]})
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            out = self.go(text)
        return out, rd

    def test_the_live_sd_mec_46_exchange_is_served_from_the_index_in_one_message(self):
        """Live 24 Nov: "Sd mec 46 commented copy". The index lists the old-named CS; no walk of the share is made."""
        out, rd = self.serve("Sd mec 46 commented copy")
        rd.assert_not_called()
        self.assertEqual(len(out), 1, [o["payload"] for o in out])
        pl = out[0]["payload"]
        cap = pl.get("caption") or pl.get("message") or ""
        self.assertTrue(pl.get("media_path"), pl)
        self.assertIn("Commented cover sheet", cap.splitlines()[0])
        self.assertIn(f"*Ref:* {FULL} Rev 0", cap)
        self.assertEqual(self.model.calls, [])

    def test_the_kind_asked_for_is_the_kind_served_fresh_not_commented(self):
        out, rd = self.serve("fresh cover page of SD-MEC-0046 rev 0")
        rd.assert_not_called()
        self.assertEqual(len(out), 1)
        head = (out[0]["payload"].get("caption") or out[0]["payload"].get("message") or "").splitlines()[0]
        self.assertIn("Fresh cover sheet", head)
        self.assertNotIn("Commented", head)

    def test_high1_a_cover_that_landed_in_an_uncrawled_folder_is_still_served(self):
        """Review HIGH 1: the index knows folder A (submitted only); the commented cover arrived in folder B after the crawl.
        The index must not turn that into a not-found."""
        T0.make_form(self.sub(), FULL, 0, "signed")
        self.crawl()
        T0.make_form(self.root / "02- Shop Drawings" / "MEP" / "Other" / FULL / CS_NAME, FULL, 0, "commented", extra_pages=2)
        self.make({"server_roots": [str(self.root)]})
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            out = self.go("Sd mec 46 commented copy")
        rd.assert_called_once()
        self.assertEqual(len(out), 1)
        pl = out[0]["payload"]
        self.assertTrue(pl.get("media_path"), pl)
        self.assertIn("Commented cover sheet", (pl.get("caption") or pl.get("message") or "").splitlines()[0])

    def test_a_file_that_vanished_since_the_crawl_falls_back_to_the_live_walk(self):
        T0.make_form(self.sub(), FULL, 0, "signed")
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=2)
        self.crawl()
        self.sub().unlink()                                                                      # gone at the share
        self.make({"server_roots": [str(self.root)]})
        with mock.patch.object(TX, "ref_dirs", wraps=TX.ref_dirs) as rd:
            out = self.go("Sd mec 46 commented copy")
        rd.assert_called_once()                                                                  # the live walk ran
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["payload"].get("media_path"))                                     # the commented copy still found
        con = sqlite3.connect(str(self.dbp))
        self.assertGreaterEqual(con.execute("SELECT COUNT(*) FROM files WHERE flags LIKE '%stale%'").fetchone()[0], 1)
        con.close()

    def test_a_broken_index_never_costs_the_reply(self):
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=2)
        self.crawl()
        self.dbp.write_bytes(b"not a database " * 40)
        for w in (self.dbp.with_name("files.sqlite-wal"), self.dbp.with_name("files.sqlite-shm")):
            w.unlink(missing_ok=True)
        self.make({"server_roots": [str(self.root)]})
        logs: list = []
        self.p.log = logs.append
        out = self.go("Sd mec 46 commented copy")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["payload"].get("media_path"))
        self.assertTrue(all(str(self.tmp) not in m for m in logs), logs)

    def test_the_not_found_card_has_the_index_row_and_the_age_row_and_never_claims_a_return(self):
        """MASTER LOGS says rev 0 was returned (code C); the share holds only the submitted copy and a cs of ANOTHER revision.
        The card says what the index shows for R0, and does not name a return."""
        T0.make_form(self.sub(), FULL, 0, "signed")
        T0.make_form(self.dir / "R1" / f"{FULL}_01 - C - CS.pdf", FULL, 1, "commented")
        self.crawl()
        self.make({"server_roots": [str(self.root)]})
        out = self.go("Sd mec 46 commented copy")
        msgs = [o["payload"].get("caption") or o["payload"].get("message") or "" for o in out]
        card = next(m for m in msgs if "not found" in m.splitlines()[0].lower())
        self.assertEqual(len(out), 1, msgs)                                                      # one message for the event
        self.assertIn("• *Index:* R0 on server: submitted copy", card)
        self.assertNotIn("commented cover", card.split("• *Index:*")[1].splitlines()[0])         # the R1 cs is no R0 evidence
        self.assertNotIn("return found in the mail index", card)
        self.assertRegex(card, r"• \*Index age:\* server crawled \d+ \w+ \d\d:\d\d")
        self.assertEqual(HS.problems(card), [], card)

    def test_no_file_index_set_up_means_the_card_is_exactly_as_before(self):
        T0.make_form(self.sub(), FULL, 0, "signed")
        self.make({"server_roots": [str(self.root)]}, fi=False)
        out = self.go("Sd mec 46 commented copy")
        card = (out[0]["payload"].get("caption") or out[0]["payload"].get("message") or "")
        self.assertNotIn("*Index", card)

    def test_an_admin_is_never_denied_by_the_index(self):
        out, _rd = self.serve("Sd mec 46 commented copy")
        self.assertTrue(out[0]["payload"].get("media_path"))
        self.make({"server_roots": [str(self.root)]})
        n = len(self.dry())
        self.ask("Sd mec 46 commented copy", who=T0.SECOND)                                      # the second admin / dc role
        self.p.wait_on_demand()
        self.assertTrue(self.dry()[n:])


for _n in [n for n in dir(T0.TestPilot) if n.startswith("test_")]:                               # do not re-run inherited tests
    setattr(PilotBase, _n, None)


class TestWatcherQuiet(unittest.TestCase):
    """The watcher asks the index first: a complete, recently crawled index with nothing new since the watch began means no
    share I/O this round; a new row, an old crawl, a missing store or a doubt means the look-up runs."""

    def setUp(self):
        from tests.zevbot import test_file_watcher as W
        self.W = W
        self.case = W.WatchCase("setUp")
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        c = self.case
        self.root = c.tmp / "share" / "4. SUBMITTALS"
        self.d = self.root / "SD" / f"{W.REF54} Park planting" / "R0"
        self.d.mkdir(parents=True)
        T0.make_form(self.d / f"{W.REF54}_00.pdf", W.REF54, 0, "signed")
        self.fidir = c.tmp / "fi"
        self.dbp = self.fidir / "files.sqlite"
        c.remake({"server_roots": [str(self.root)]}, extra={"file_index": {"dir": str(self.fidir)}})

    def crawl(self, at):
        con = FI.connect(self.dbp)
        try:
            FI.Crawler(con, [{"path": str(self.root), "kind": "server", "label": "share"}], threads=1,
                       clock=lambda: at).run(600.0, any_hour=True)
        finally:
            con.close()

    def lookups(self):
        c = self.case
        with mock.patch.object(TX, "find_on_server", return_value={}) as srv:
            c.check()
        return srv.call_count

    def test_quiet_then_new_row_then_old_crawl(self):
        c = self.case
        c.crawl_t = c.clock.t
        self.crawl(c.clock.t - 600)                                                              # crawled before the watch
        c.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertEqual(len(c.watching()), 1)
        logs: list = []
        c.p.log = logs.append
        self.assertEqual(self.lookups(), 0)                                                      # quiet: no share I/O
        self.assertIn("watcher: server look-up skipped (index quiet)", logs)
        c.clock.t += 60
        T0.make_form(self.d / "new - C - CS.pdf", self.W.REF54, 0, "commented")                 # something arrives
        self.crawl(c.clock.t)
        c.clock.t += 31 * 60
        self.assertGreaterEqual(self.lookups(), 1)                                               # a new row: the look-up runs
        c.clock.t += 3 * 3600                                                                    # the crawl is now old
        self.crawl(c.clock.t - 3 * 3600 + 10)                                                    # (an old crawl, no new rows)
        self.assertGreaterEqual(self.lookups(), 1)

    def test_medium3_a_budget_cut_crawl_does_not_make_the_index_fresh(self):
        c = self.case
        self.crawl(c.clock.t - 3 * 3600)                                                         # complete, but 3 h old
        con = FI.connect(self.dbp)
        FI.Crawler(con, [{"path": str(self.root), "kind": "server", "label": "share"}], threads=1,
                   clock=lambda: c.clock.t - 60).run(0.0, any_hour=True)                         # a recent round that did nothing
        con.close()
        fr = FI.freshness(db=self.dbp)
        self.assertGreater(fr["crawl_at"], c.clock.t - 120)
        c.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertGreaterEqual(self.lookups(), 1)                                               # the look-up runs

    def test_medium3_the_share_is_never_skipped_two_rounds_in_a_row(self):
        c = self.case
        self.crawl(c.clock.t - 600)
        c.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertEqual(self.lookups(), 0)                                                      # skipped
        c.clock.t += 31 * 60
        self.assertGreaterEqual(self.lookups(), 1)                                               # the next round always looks
        c.clock.t += 31 * 60
        self.assertEqual(self.lookups(), 0)                                                      # then it may skip again

    def test_no_store_or_unreadable_store_means_the_lookup_runs(self):
        c = self.case
        c.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertGreaterEqual(self.lookups(), 1)                                               # no store at all
        self.fidir.mkdir(parents=True, exist_ok=True)
        self.dbp.write_bytes(b"junk " * 100)
        c.clock.t += 31 * 60
        self.assertGreaterEqual(self.lookups(), 1)

    def test_an_unfinished_first_crawl_is_no_proof_of_nothing(self):
        c = self.case
        self.crawl(c.clock.t - 600)
        con = sqlite3.connect(str(self.dbp))
        con.execute("UPDATE roots SET last_full_at=NULL")                                        # the first full pass is not done
        con.commit()
        con.close()
        c.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertGreaterEqual(self.lookups(), 1)


class TestPageCountIndexFirst(Tree):
    def test_the_hasher_page_count_is_used_and_the_file_is_not_opened(self):
        data = pdf_bytes(3)
        self.dir.mkdir(parents=True)
        (self.dir / f"{FULL}_00.pdf").write_bytes(data)
        self.crawl()
        con = FI.connect(self.dbp)
        FI.Hasher(con).run(any_hour=True)
        con.close()
        sha = hashlib.sha256(data).hexdigest()
        self.assertEqual(FI.pages_for(sha, len(data), db=self.dbp), 3)
        cached = self.tmp / "cache" / "full.pdf"                                                  # the transmittals cache copy
        cached.parent.mkdir()
        cached.write_bytes(data)
        pc = PC.PageCounts()
        idx = lambda s, size: FI.pages_for(s, size, db=self.dbp)                                   # noqa: E731
        with mock.patch("pymupdf.open", side_effect=AssertionError("must not open the file")):
            self.assertEqual(pc.count(cached, sha, idx), 3)
        self.assertEqual((pc.reads, getattr(pc, "from_index", 0)), (0, 1))

    def test_a_different_size_a_wrong_sha_a_failing_index_or_none_opens_the_file(self):
        data = pdf_bytes(2)
        self.dir.mkdir(parents=True)
        (self.dir / f"{FULL}_00.pdf").write_bytes(pdf_bytes(5))
        self.crawl()
        con = FI.connect(self.dbp)
        FI.Hasher(con).run(any_hour=True)
        con.close()
        sha5 = hashlib.sha256(pdf_bytes(5)).hexdigest()
        f = self.tmp / "c.pdf"
        f.write_bytes(data)                                                                       # 2 pages, not the indexed 5
        idx = lambda s, size: FI.pages_for(s, size, db=self.dbp)                                   # noqa: E731
        self.assertEqual(PC.PageCounts().count(f, sha5, idx), 2)                                   # the size differs: counted for real
        self.assertEqual(PC.PageCounts().count(f, "0" * 64, idx), 2)                               # unknown sha
        self.assertEqual(PC.PageCounts().count(f, sha5, mock.Mock(side_effect=sqlite3.OperationalError("locked"))), 2)
        self.assertEqual(PC.PageCounts().count(f, None, idx), 2)
        self.assertIsNone(PC.PageCounts().count(self.tmp / "missing.pdf", sha5, idx))             # a missing file is None

    def test_pages_for_with_no_store_is_none(self):
        self.assertIsNone(FI.pages_for("a" * 64, 10, db=self.tmp / "none.sqlite"))


class TestMailAttachmentsIndexFirst(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-wmail-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = self.tmp / "fi" / "files.sqlite"
        self.store = self.tmp / "store"
        self.ms = {"fi_db": self.db, "fi_store": self.store}
        self.cache = MF.Cache(self.tmp / "mf")
        con = FI.connect(self.db)
        con.close()

    def blob(self, data: bytes, ext="pdf") -> str:
        sha = hashlib.sha256(data).hexdigest()
        p = self.store / sha[:2] / f"{sha}.{ext}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return sha

    def row(self, name, data, pos=0, state="done", mid=MID, n_atts=None):
        sha = self.blob(data) if state == "done" else None
        con = FI.connect(self.db)
        con.execute("INSERT INTO files(source, locator, name, name_safe, ext, size, sha256, message_id, thread_id, hash_state, "
                    "present, first_seen, last_seen) VALUES('gmail',?,?,?,?,?,?,?,?,?,1,1,1)",
                    (f"{mid}/{pos}/{name}", name, name, name.rpartition('.')[2], len(data), sha, mid, TID, state))
        if n_atts is not None:
            con.execute("INSERT OR REPLACE INTO mail_msgs(message_id, thread_id, atts_listed_at, n_atts, status) "
                        "VALUES(?,?,1,?, 'listed')", (mid, TID, n_atts))
        con.commit()
        con.close()
        return sha

    A = b"%PDF-1.4 synthetic attachment one " * 4
    B = b"%PDF-1.4 synthetic attachment two " * 4

    def test_every_attachment_downloaded_fills_the_cache_with_no_gmail_fetch(self):
        self.row("one.pdf", self.A, 0, n_atts=2)
        self.row("two.pdf", self.B, 1)
        self.assertTrue(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))
        files = self.cache.files(MID)
        self.assertEqual([f["name"] for f in files], ["one.pdf", "two.pdf"])
        self.assertEqual(Path(files[0]["path"]).read_bytes(), self.A)
        self.assertEqual(self.cache.status(MID)["status"], "ok")

    def test_anything_short_of_a_complete_verified_set_changes_nothing(self):
        self.row("one.pdf", self.A, 0, n_atts=2)
        self.row("two.pdf", self.B, 1, state="remote")                                           # one never downloaded
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))
        self.assertEqual(self.cache.files(MID), [])
        self.assertIsNone(self.cache.status(MID))

    def test_a_missing_tampered_or_oversize_copy_is_refused(self):
        sha = self.row("one.pdf", self.A, 0, n_atts=1)
        blob = self.store / sha[:2] / f"{sha}.pdf"
        blob.write_bytes(b"%PDF" + b"Z" * (len(self.A) - 4))                                       # same size, other bytes
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))                 # the sha no longer matches
        blob.write_bytes(self.A)
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10))                       # over the sending limit
        blob.unlink()
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))                 # the copy is gone
        self.assertEqual(self.cache.files(MID), [])

    def test_low5_a_mail_with_no_listing_row_is_refused(self):
        self.row("one.pdf", self.A, 0)                                                           # a files row, no mail_msgs row
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))
        self.assertIsNone(FI.message_copies(MID, db=self.db, store_dir=self.store))
        self.row("two.pdf", self.B, 0, mid="18c0ffee00000009", n_atts=None)                      # the row exists, the count unknown
        self.assertIsNone(FI.message_copies("18c0ffee00000009", db=self.db, store_dir=self.store))

    def test_a_listed_count_that_the_rows_do_not_meet_is_refused(self):
        self.row("one.pdf", self.A, 0, n_atts=3)
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))

    def test_no_index_means_no_answer_and_no_error(self):
        self.assertFalse(MF.fill_from_index({"fi_db": None, "fi_store": None}, self.cache, MID, 10 << 20))
        self.assertFalse(MF.fill_from_index({"fi_db": self.tmp / "nope.sqlite", "fi_store": self.store}, self.cache, MID, 1 << 20))
        self.db.write_bytes(b"junk" * 100)
        self.assertFalse(MF.fill_from_index(self.ms, self.cache, MID, 10 << 20))

    def test_attachment_names_of_the_index_join_what_the_cache_knows(self):
        self.row("Shop drawing mech.pdf", self.A, 0, n_atts=1)
        known = MF.index_names(self.ms, {"other": ["seen.pdf"], MID: ["seen2.pdf"]})
        self.assertEqual(known["other"], ["seen.pdf"])
        self.assertEqual(known[MID], ["seen2.pdf", "Shop drawing mech.pdf"])
        self.assertEqual(MF.index_names({"fi_db": None}, {"a": ["b"]}), {"a": ["b"]})

    def test_the_settings_carry_the_index_paths(self):
        s = MF.settings({"paths": {"gmail_index": str(self.tmp / "g.sqlite")}, "file_index": {"store_dir": str(self.store)}})
        self.assertEqual(Path(s["fi_store"]), self.store)
        self.assertEqual(Path(s["fi_db"]).name, "files.sqlite")
        off = MF.settings({"paths": {"gmail_index": str(self.tmp / "g.sqlite")}, "file_index": {"enabled": False}})
        self.assertIsNone(off["fi_db"])


class TestAutosyncSteps(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-as-wire-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.gi = make_gmail_index(self.tmp / "g.sqlite", "2026-11-13T18:00:00+04:00", [])
        self.share = self.tmp / "share"
        self.share.mkdir()
        self.cfg = {"paths": {"gmail_index": str(self.gi)}, "transmittals": {"server_roots": [str(self.share)]},
                    "file_index": {"dir": str(self.tmp / "fi"), "mail_attachments": True, "hours": "07:00-19:00"}}

    def round(self, now, runner, **kw):
        return AS.run_round(self.cfg, self.tmp, now, runner=runner, python="python", **kw)

    @staticmethod
    def at(hh, mm=0):
        return dt.datetime(2026, 11, 14, hh, mm, tzinfo=DUBAI)

    def names(self, r):
        out = []
        for c in r.calls:
            if "-m" in c and "zevbot.fileindex" in c:
                out.append("fileindex " + c[c.index("zevbot.fileindex") + 1])
            elif any("dc_gmail_backfill.py" in str(x) for x in c):
                out.append("backfill " + next(x for x in c if x in ("run", "finalize", "cleanup")))
            elif any("dc_gmail_fetch.py" in str(x) for x in c):
                out.append("fetch")
            elif "zevbot.dc.sync" in c:
                out.append("masterlogs")
        return out

    def test_the_order_is_logs_mail_attachments_finalize_cleanup_then_files(self):
        r = FakeRunner(self.gi)
        rec = self.round(self.at(10), r)
        self.assertEqual(self.names(r), ["masterlogs", "fetch", "backfill run", "backfill finalize", "backfill cleanup",
                                         "fileindex crawl", "fileindex hash"])
        run = next(c for c in r.calls if "run" in c and any("dc_gmail_backfill" in str(x) for x in c))
        for flag in ("--recent", "--since", "--gap-s", "--max-runs", "--budget-s", "--workers"):
            self.assertIn(flag, run)
        self.assertEqual(run[run.index("--workers") + 1], "1")
        self.assertEqual(run[run.index("--tiers") + 1], "B1,B2")                                  # the incremental window, no pass A
        self.assertIn("mail_attachments", rec)
        self.assertEqual(set(rec["mail_attachments"]), {"run", "finalize", "cleanup"})
        self.assertEqual(set(rec["files"]), {"crawl", "hash"})
        self.assertNotIn("SECRET", json.dumps(rec))

    def test_the_since_date_is_a_few_days_back_and_grows_after_a_gap(self):
        r = FakeRunner(self.gi)
        self.round(self.at(10), r)
        run = next(c for c in r.calls if "run" in c and any("dc_gmail_backfill" in str(x) for x in c))
        self.assertEqual(run[run.index("--since") + 1], "2026-11-11")                            # 3 days
        state = AS._load(self.tmp / "state" / "dc_autosync.json")
        self.assertIn("att_last_ok", state)
        state["att_last_ok"] = dt.datetime(2026, 11, 8, 10, tzinfo=DUBAI).isoformat()
        state["last_attempt"] = dt.datetime(2026, 11, 8, 10, tzinfo=DUBAI).isoformat()
        AS._save(self.tmp / "state" / "dc_autosync.json", state)
        r2 = FakeRunner(self.gi)
        self.round(dt.datetime(2026, 11, 15, 10, tzinfo=DUBAI), r2)                               # the next day: mail due again
        run = next(c for c in r2.calls if "run" in c and any("dc_gmail_backfill" in str(x) for x in c))
        self.assertEqual(run[run.index("--since") + 1], "2026-11-06")                            # 7 days since the last good run + 2 slack

    def test_the_files_step_is_fail_closed_outside_file_index_hours(self):
        r = FakeRunner(self.gi)
        rec = self.round(self.at(21), r, no_mail=False)
        self.assertNotIn("fileindex crawl", self.names(r))
        self.assertNotIn("fileindex hash", self.names(r))
        self.assertEqual(rec["files"], {"outside_hours": 1})                                      # a quiet no-op, never a spawn
        self.cfg["file_index"]["hours"] = "garbage"                                              # a bad setting: the default hours
        r = FakeRunner(self.gi)
        self.round(self.at(21, 30), r)
        self.assertNotIn("fileindex crawl", self.names(r))

    def test_the_files_budget_is_short_and_inside_the_round(self):
        r = FakeRunner(self.gi)
        self.round(self.at(10), r)
        crawl = next(c for c in r.calls if "crawl" in c)
        hashing = next(c for c in r.calls if "hash" in c and "zevbot.fileindex" in c)
        b1, b2 = int(crawl[crawl.index("--budget") + 1]), int(hashing[hashing.index("--budget") + 1])
        self.assertLessEqual(b1, 150)
        self.assertLessEqual(b2, 60)
        self.assertLess(b1 + b2, AS.ROUND_BUDGET_S // 4)

    def test_no_mail_or_forced_mail_runs_only_what_the_mode_wants(self):
        r = FakeRunner(self.gi)
        self.round(self.at(10), r, no_mail=True)
        self.assertEqual(self.names(r), ["masterlogs"])                                           # a logs-only run: nothing else
        r = FakeRunner(self.gi)
        self.round(self.at(11), r, force_mail=True)                                               # an admin's /sync waits for nobody
        self.assertEqual(self.names(r), ["masterlogs", "fetch"])

    def test_the_attachments_step_needs_a_good_mail_fetch_and_the_setting(self):
        def failing(cmd, **kw):
            p = FakeRunner(self.gi)(cmd, **kw)
            return subprocess.CompletedProcess(cmd, 6 if any("dc_gmail_fetch.py" in str(x) for x in cmd) else 0, p.stdout, "")
        calls = []
        self.round(self.at(10), lambda cmd, **kw: calls.append(cmd) or failing(cmd, **kw))
        self.assertFalse([c for c in calls if any("dc_gmail_backfill" in str(x) for x in c)])     # the fetch failed: no step
        self.cfg["file_index"]["mail_attachments"] = False
        r = FakeRunner(self.gi)
        self.round(self.at(15), r)                                                                # mail fresh, setting off
        self.assertNotIn("backfill run", self.names(r))

    def test_stop_bot_between_steps_and_a_missing_roots_setting(self):
        calls = []

        def stopper(cmd, **kw):
            calls.append(cmd)
            if any("dc_gmail_fetch.py" in str(x) for x in cmd):
                (self.tmp / "STOP_BOT").write_text("x", encoding="utf-8")                          # appears during the fetch
            return FakeRunner(self.gi)(cmd, **kw)
        rec = self.round(self.at(10), stopper)
        self.assertFalse([c for c in calls if any("dc_gmail_backfill" in str(x) for x in c) or "zevbot.fileindex" in c])
        self.assertNotIn("files", rec)
        (self.tmp / "STOP_BOT").unlink()
        del self.cfg["transmittals"]["server_roots"]
        r = FakeRunner(self.gi)
        self.round(self.at(16), r)
        self.assertNotIn("fileindex crawl", self.names(r))                                        # no roots: no files step

    def test_a_timeout_or_crash_in_a_step_is_a_count_never_the_round(self):
        def boom(cmd, **kw):
            if any("dc_gmail_backfill.py" in str(x) for x in cmd) and "run" in cmd:
                raise subprocess.TimeoutExpired(cmd, 1)
            if "zevbot.fileindex" in cmd:
                raise OSError("share gone")
            return FakeRunner(self.gi)(cmd, **kw)
        rec = self.round(self.at(10), boom)
        self.assertEqual(rec["mail_attachments"]["run"]["rc"], "timeout")
        self.assertEqual(rec["files"]["crawl"]["rc"], "error")
        self.assertNotIn("att_last_ok", AS._load(self.tmp / "state" / "dc_autosync.json"))        # a failed run is not a success

    def test_a_round_with_no_time_left_starts_no_new_step(self):
        t = [0.0]
        with mock.patch.object(AS.time, "monotonic", lambda: t[0]):
            def slow(cmd, **kw):
                t[0] += 1450 if any("dc_gmail_fetch.py" in str(x) for x in cmd) else 0         # the fetch used the round
                return FakeRunner(self.gi)(cmd, **kw)
            r = FakeRunner(self.gi)
            rec = self.round(self.at(10), lambda cmd, **kw: r.calls.append(cmd) or slow(cmd, **kw))
        self.assertEqual(rec["mail_attachments"], {"run": {"skipped": "no_time"}})
        self.assertEqual(rec["files"], {"skipped": "no_time"})

    def test_medium4_every_attachment_child_ends_before_the_round_does(self):
        t = [0.0]
        calls = []

        def runner(cmd, **kw):
            if any("dc_gmail_backfill.py" in str(x) for x in cmd):
                name = next(x for x in cmd if x in ("run", "finalize", "cleanup"))
                calls.append((name, kw["timeout"], AS.ROUND_BUDGET_S - t[0]))                  # the time left when it started
                t[0] += {"run": 1250, "finalize": 100, "cleanup": 100}[name]
            elif any("dc_gmail_fetch.py" in str(x) for x in cmd):
                t[0] += 100
            return FakeRunner(self.gi)(cmd, **kw)
        with mock.patch.object(AS.time, "monotonic", lambda: t[0]):
            rec = self.round(self.at(10), runner)
        self.assertEqual([c[0] for c in calls], ["run", "finalize"])                            # cleanup: under MIN_STEP_S left
        for name, timeout, left in calls:
            self.assertLessEqual(timeout, left - AS.FINISH_MARGIN_S, (name, timeout, left))
        self.assertEqual(rec["mail_attachments"]["cleanup"], {"skipped": "no_time"})
        self.assertLess(t[0], AS.ROUND_BUDGET_S)

    def test_medium3_the_files_step_hands_the_watched_refs_to_the_crawler_when_a_watch_file_exists(self):
        r = FakeRunner(self.gi)
        self.round(self.at(10), r)
        self.assertNotIn("--watches", next(c for c in r.calls if "crawl" in c))                  # no watch file: no argument
        (self.tmp / ".sessions").mkdir()
        (self.tmp / ".sessions" / "file_watches.json").write_text("{}", encoding="utf-8")
        r = FakeRunner(self.gi)
        self.round(self.at(14), r)
        crawl = next(c for c in r.calls if "crawl" in c)
        self.assertTrue(crawl[crawl.index("--watches") + 1].endswith("file_watches.json"))
        hashing = next(c for c in r.calls if "hash" in c and "zevbot.fileindex" in c)
        self.assertNotIn("--watches", hashing)

    def test_the_settings_are_clamped(self):
        s = AS.settings({"dc_sync": {"att_runs": 99, "att_gap_s": -4, "files_crawl_s": 5, "att_budget_s": "x"}})
        self.assertEqual((s["att_runs"], s["att_gap_s"], s["files_crawl_s"], s["att_budget_s"]), (6, 0, 20, 420))


class TestConfigDefaults(unittest.TestCase):
    def test_low6_mail_attachments_is_off_by_default_everywhere(self):
        from zevbot.config import DEFAULTS, merge
        self.assertIs(DEFAULTS["file_index"]["mail_attachments"], False)
        self.assertIs(merge({})["file_index"]["mail_attachments"], False)
        ex = json.loads((Path(__file__).resolve().parents[2] / "config.example.json").read_text(encoding="utf-8"))
        self.assertIs(ex["file_index"]["mail_attachments"], False)
        self.assertFalse(AS._attachments_wanted(merge({})))
        self.assertTrue(AS._attachments_wanted({"file_index": {"mail_attachments": True}}))

    def test_store_dir_is_explicit_in_the_defaults_and_the_example(self):
        from zevbot import names
        from zevbot.config import DEFAULTS, merge
        want = names.drive_data_dir("E:\\") + "\\files"     # the new name, or the old one while that is the folder that exists
        self.assertIn(want, ("E:\\zevbot-data\\files",))
        self.assertEqual(DEFAULTS["file_index"]["store_dir"], want)
        self.assertEqual(merge({})["file_index"]["store_dir"], want)
        self.assertEqual(merge({"file_index": {"hours": "08:00-18:00"}})["file_index"]["store_dir"], want)
        ex = json.loads((Path(__file__).resolve().parents[2] / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(ex["file_index"]["store_dir"], "E:\\zevbot-data\\files")
        s = FI.settings({"paths": {"gmail_index": "g.sqlite"}, **merge({})})
        self.assertEqual(str(s["store_dir"]), want)


class TestBench(unittest.TestCase):
    def test_the_wireup_cases_are_in_the_bench_and_read_as_requests(self):
        path = Path(__file__).resolve().parents[2] / "bench" / "cases" / "transmittals.jsonl"
        cases = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        mine = [c for c in cases if "index_first" in c["tags"]]
        self.assertGreaterEqual(len(mine), 3)
        for c in mine:
            self.assertIsNotNone(TX.parse_request(c["text"], allow_noref=True), c["id"])
        kinds = {TX.parse_request(c["text"], allow_noref=True).kind for c in mine}
        self.assertIn("commented", kinds)


if __name__ == "__main__":
    unittest.main()
