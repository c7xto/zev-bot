"""DC data refresh on SYNTHETIC fixtures: index migration, reference index parity, incremental mail import,
MASTER LOGS mirror refresh on mtime/size change, connector-response conversion, freshness line."""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import display as D, emoji, indexdb, sync
from zevbot.dc.gmail import GmailIndex
from tests.fixtures.dc_synthetic import FRESH_SYNC, ROWS, make_gmail_index, make_workbook

DUBAI = _dt.timezone(_dt.timedelta(hours=4))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-dc-sync-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.gi = make_gmail_index(self.tmp / "gmail_index.sqlite", FRESH_SYNC)
        self.wb = make_workbook(self.tmp / "master_logs.xlsx")
        self.cfg = {"paths": {"gmail_index": str(self.gi), "master_logs": str(self.wb)}}
        self.sessions = self.tmp / "sessions"
        old = sync.SESSIONS
        sync.SESSIONS = self.sessions
        self.addCleanup(setattr, sync, "SESSIONS", old)

    def con(self):
        c = indexdb.open_rw(self.gi)
        self.addCleanup(c.close)
        return c


class TestMigrate(Base):
    def test_indexes_refs_and_idempotent(self):
        before = {k: GmailIndex(self.gi).events(k) for k in ("SD-GEO-0001", "MAT-ZLA-0007", "MS-STR-0004")}
        c = self.con()
        first = indexdb.migrate(c)
        self.assertGreater(first["refs_added"], 0)
        self.assertEqual(indexdb.migrate(c)["refs_added"], 0)          # second run changes nothing
        idx = indexdb.counts(c)["indexes"]
        for name in ("gmail_date", "gmail_thread", "gmail_dir_date", "gmail_refs_key"):
            self.assertIn(name, idx)
        plan = " ".join(str(r) for r in c.execute(
            "explain query plan select * from gmail_refs where ref_key='SD-GEO-0001'"))
        self.assertIn("gmail_refs_key", plan)
        after = {k: GmailIndex(self.gi).events(k) for k in before}
        self.assertEqual(before, after)                                   # same answers, indexed path
        if first["fts"]:
            n = c.execute("select count(*) from gmail_fts where gmail_fts match 'returned'").fetchone()[0]
            self.assertGreater(n, 0)

    def test_import_keeps_ref_index_current(self):
        from scripts import gmail_import as GI
        indexdb.migrate(self.con())
        page = self.tmp / "p" / "page_01.json"
        page.parent.mkdir()
        page.write_text(json.dumps([{"id": "new1", "thread_id": "t9", "date": "2026-11-12T08:00:00Z",
                                     "subject": "RE: ZZ-TEST-SD-GEO-AA-BB-0001_02 returned", "from": "x@qq.example",
                                     "to": ["dc@co.example"], "cc": [], "labels": ["INBOX"], "snippet": "see"}]),
                        encoding="utf-8")
        c = GI.run([page], str(self.gi), None, ["qq.example"], ["co.example"])
        self.assertEqual(c["refs_added"], 1)
        ev, _ = GmailIndex(self.gi).events("SD-GEO-0001")
        self.assertIn("new1", [e["message_id"] for e in ev])

    def test_reader_without_migration_still_works(self):
        ev, _ = GmailIndex(self.gi).events("SD-GEO-0001")                 # no gmail_refs table: LIKE scan
        self.assertTrue(ev)


class TestMasterLogsMirror(Base):
    def test_reindex_only_on_change_and_keep_on_failure(self):
        c = self.con()
        r1 = sync.sync_masterlogs(c, self.wb)
        self.assertEqual(r1["masterlogs"], "reindexed")
        n1 = c.execute("select count(*) from docs where source='master_logs'").fetchone()[0]
        self.assertEqual(n1, r1["docs"])
        self.assertTrue((self.sessions / "dc_index.json").exists())      # the bot's cache is rebuilt too
        self.assertEqual(sync.sync_masterlogs(c, self.wb)["masterlogs"], "unchanged")
        # the owner saves the workbook with one more row: mtime / size change -> re-index
        extra = list(ROWS) + [("ZZ-TEST-MAT-NEW-AA-BB-0042", "0", "Newly logged geotextile", _dt.date(2026, 11, 12),
                               "", "UR")]
        make_workbook(self.wb, extra)
        os.utime(self.wb, (1_900_000_000, 1_900_000_000))
        r2 = sync.sync_masterlogs(c, self.wb)
        self.assertEqual(r2["masterlogs"], "reindexed")
        self.assertEqual(c.execute("select count(*) from docs where ref_key='MAT-NEW-0042'").fetchone()[0], 1)
        if r2["fts"]:
            hit = c.execute("select ref_key from docs_fts where docs_fts match 'geotextile'").fetchone()
            self.assertEqual(hit[0], "MAT-NEW-0042")
        # a half-saved / unreadable workbook: retried, then the previous mirror stays
        self.wb.write_bytes(b"not a zip")
        os.utime(self.wb, (1_900_000_100, 1_900_000_100))
        r3 = sync.sync_masterlogs(c, self.wb, tries=2)
        self.assertEqual(r3["masterlogs"], "unreadable")
        self.assertEqual(c.execute("select count(*) from docs").fetchone()[0], r2["docs"])

    def test_missing_workbook(self):
        self.assertEqual(sync.sync_masterlogs(self.con(), self.tmp / "nope.xlsx")["masterlogs"], "missing")


class TestSyncRun(Base):
    def test_raw_connector_responses_and_cursor(self):
        raw = self.tmp / "raw"
        raw.mkdir()
        msg = lambda i, t, d: {"id": i, "threadId": t, "date": d, "subject": "ZZ-TEST-MS-STR-AA-BB-0004 resubmission",  # noqa: E731
                                "sender": "dc@co.example", "toRecipients": ["x@qq.example"], "ccRecipients": [],
                                "labelIds": ["SENT"], "snippet": "attached"}
        (raw / "search_1.json").write_text(json.dumps({"threads": [
            {"id": "tA", "messageCount": 1, "messages": [msg("a1", "tA", "2026-11-11T07:00:00Z")]},
            {"id": "tB", "messageCount": 3, "messages": [msg("b1", "tB", "2026-11-11T08:00:00Z")]}]}), encoding="utf-8")
        (raw / "thread_tB.json").write_text(json.dumps({"id": "tB", "messages": [
            msg("b1", "tB", "2026-11-11T08:00:00Z"), msg("b2", "tB", "2026-11-12T09:30:00Z")]}), encoding="utf-8")
        (raw / "broken.json").write_text("{", encoding="utf-8")
        recs, short, bad = sync.collect([raw])
        self.assertEqual((sorted(r["id"] for r in recs), short, bad), (["a1", "b1", "b2"], [], 1))
        self.cfg["gmail"] = {"consultant_domains": ["qq.example"], "company_domains": ["co.example"]}
        res = sync.run(self.cfg, [raw])
        self.assertEqual(res["fetched_messages"], 3)
        self.assertEqual(res["indexed"], 3)
        self.assertEqual(res["masterlogs"], "reindexed")
        self.assertTrue(res["newest_mail"].startswith("2026-11-12T09:30"))
        self.assertNotIn("subject", json.dumps(res))                     # counts only
        again = sync.run(self.cfg, [raw])                                 # idempotent
        self.assertEqual((again["mail_rows"], again["masterlogs"]), (res["mail_rows"], "unchanged"))
        self.assertEqual(sync.cursor_query(self.gi)["query"], "after:2026/11/11")
        ev, _ = GmailIndex(self.gi).events("MS-STR-0004")
        self.assertIn("b2", [e["message_id"] for e in ev])

    def test_short_thread_reported(self):
        raw = self.tmp / "raw2"
        raw.mkdir()
        (raw / "s.json").write_text(json.dumps({"threads": [{"id": "tX", "messageCount": 7, "messages": []}]}),
                                    encoding="utf-8")
        self.assertEqual(sync.collect([raw])[1], ["tX"])


class TestFreshnessLine(unittest.TestCase):
    def info(self, fresh=True):
        return {"available": True, "fresh": fresh, "last_sync": _dt.datetime(2026, 11, 12, 17, 30, tzinfo=_dt.timezone.utc)}

    def rec(self, returned):
        return {"ref": "ZZ-TEST-SD-GEO-AA-BB-0001", "key": "SD-GEO-0001", "rev": "1", "rev_num": 1, "title": "Quillcell",
                "sent": "2026-11-01", "returned": "2026-11-05" if returned else "", "status_raw": "B" if returned else "",
                "ref_type": "SD", "source": "MASTER LOGS and email"}

    def test_line_where_relevant(self):
        self.assertEqual(D.mail_line(self.info()), "Mail checked up to 12 Nov 21:30")
        self.assertIsNone(D.mail_line(self.info(False)))
        today = _dt.date(2026, 11, 12)
        pending = D.single(self.rec(False), "Quillcell", [], today, self.info())
        # design rule: a fresh mail index adds no line anywhere (its age shows only past 24 h, in the one note)
        self.assertNotIn("Mail checked", pending)
        self.assertNotIn("Mail checked", D.single(self.rec(True), "Quillcell", [], today, self.info()))
        self.assertNotIn("Mail checked", D.not_found("unicorn", [], self.info()))
        stale = D.not_found("unicorn", [], self.info(False))
        self.assertIn("Email data last updated", stale)                 # stale / missing mail is still said
        self.assertNotIn("Mail checked", stale)
        self.assertNotIn("Mail checked", emoji.decorate(pending))


if __name__ == "__main__":
    unittest.main()


class TestEpochCursor(unittest.TestCase):
    def test_epoch_query_is_newest_mail_minus_the_margin(self):
        import datetime as _dt
        import shutil
        import tempfile
        from pathlib import Path
        from zevbot.dc import sync
        from tests.fixtures.dc_synthetic import make_gmail_index
        tmp = Path(tempfile.mkdtemp(prefix="zevbot-cursor-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        gi = make_gmail_index(tmp / "g.sqlite")
        import sqlite3
        con = sqlite3.connect(gi)
        con.execute("insert or replace into sync_cursor values ('gmail_newest_date', '2026-11-14T08:00:00+04:00', '')")
        con.commit()
        con.close()
        q = sync.cursor_query(gi, epoch=True)["query"]
        newest = _dt.datetime(2026, 11, 14, 8, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()
        self.assertEqual(q, f"after:{int(newest - sync.MARGIN_H * 3600)}")
        self.assertEqual(sync.cursor_query(gi)["query"], "after:2026/11/13")      # the day form is unchanged


class TestEmptyFetchCountsAsCheck(Base):
    """Live 24 Nov: a Sync with zero new messages left gmail_last_sync at 19 Nov, so answers said 'MASTER LOGS only'."""
    OLD = "2026-11-19T23:09:32+04:00"

    def setUp(self):
        super().setUp()
        c = self.con()
        with c:
            c.execute("insert or replace into sync_cursor values ('gmail_last_sync', ?, ?)", (self.OLD, self.OLD))
            c.execute("insert or replace into sync_cursor values ('gmail_newest_date', ?, ?)", (self.OLD, self.OLD))
        self.raw = self.tmp / "empty"
        self.raw.mkdir()

    def cur(self, name):
        r = sqlite3.connect(self.gi).execute("select value from sync_cursor where name=?", (name,)).fetchone()
        return r[0] if r else None

    def page(self, text='{}'):
        (self.raw / "search_01.json").write_text(text, encoding="utf-8")

    def test_empty_complete_fetch_advances_check_not_newest(self):
        self.page()
        res = sync.run(self.cfg, [self.raw])
        self.assertTrue(res.get("checked_empty"))
        self.assertGreater(self.cur("gmail_last_sync"), self.OLD)
        self.assertEqual(self.cur("gmail_newest_date"), self.OLD)          # newest email is unchanged
        self.assertEqual(res["mail_checked_at"], self.cur("gmail_last_sync"))

    def test_empty_threads_list_page_also_counts(self):
        self.page('{"threads": []}')
        self.assertTrue(sync.run(self.cfg, [self.raw]).get("checked_empty"))
        self.assertGreater(self.cur("gmail_last_sync"), self.OLD)

    def test_search_bound_does_not_move_on_empty_fetch(self):
        before = sync.cursor_query(self.gi)
        self.page()
        sync.run(self.cfg, [self.raw])
        self.assertEqual(sync.cursor_query(self.gi), before)

    def test_held_or_bad_fetch_does_not_move_check(self):
        self.page()
        sync.run(self.cfg, [self.raw], hold_cursor=True)
        self.assertEqual(self.cur("gmail_last_sync"), self.OLD)
        self.page("{")
        sync.run(self.cfg, [self.raw])
        self.assertEqual(self.cur("gmail_last_sync"), self.OLD)
        empty = self.tmp / "nofiles"
        empty.mkdir()
        sync.run(self.cfg, [empty])
        self.assertEqual(self.cur("gmail_last_sync"), self.OLD)

    def test_freshness_note_disappears(self):
        gi = GmailIndex(self.gi)
        self.assertFalse(gi.info()["fresh"])
        self.page()
        sync.run(self.cfg, [self.raw])
        info = GmailIndex(self.gi).info()
        self.assertTrue(info["fresh"])
        self.assertGreater(info["last_sync"].replace(tzinfo=None), _dt.datetime(2026, 11, 20))

    def test_unrecognised_files_do_not_mark_the_check(self):
        (self.raw / "_state.json").write_text('{"threads": []}', encoding="utf-8")
        sync.run(self.cfg, [self.raw])
        self.assertEqual(self.cur("gmail_last_sync"), self.OLD)
        (self.raw / "err.json").write_text('{"error": 1}', encoding="utf-8")
        (self.raw / "empty.json").write_text("[]", encoding="utf-8")
        (self.raw / "other.json").write_text("{}", encoding="utf-8")       # {} only counts as a search_* page
        sync.run(self.cfg, [self.raw])
        self.assertEqual(self.cur("gmail_last_sync"), self.OLD)

    def test_missing_index_is_not_created(self):
        self.page()
        missing = self.tmp / "gmail_index_missing.sqlite"
        res = sync.run({"paths": {"gmail_index": str(missing)}}, [self.raw])
        self.assertEqual(res.get("error"), "gmail index missing")
        self.assertFalse(missing.exists())
