"""B2: the mail backfill (scripts/dc_gmail_backfill.py), the reference parser fixes and the re-parse migration.

Synthetic stream-json fixtures only: no mail text, address or name of a real person appears here. The fake child answers
the backfill's search / thread prompts from a small in-memory mailbox, so the paths that decide "done" are pinned: a spilled
thread, a page that may be short, an unanswered query, an empty day the index disagrees with, a body that must never reach
the disk, a window that resumes.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import sqlite3
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import dc_gmail_backfill as B  # noqa: E402
from zevbot import fileindex as FI  # noqa: E402
from zevbot.dc import indexdb  # noqa: E402
from zevbot.dc.refs import parse_refs  # noqa: E402
from scripts import gmail_import as GI  # noqa: E402
from tests.zevbot.test_gmail_sync_fix import out, res, use  # noqa: E402

SEARCH, GET = "mcp__claude_ai_Gmail__search_threads", "mcp__claude_ai_Gmail__get_thread"
CONS, COMP = "kestrel-group.example", "northgate-builders.example"
BODY = "BODYMARKER-never-on-disk-7731"
TODAY = dt.date(2026, 11, 24)
SINCE = dt.date(2026, 10, 1)


def msg(mid, tid, day, sender, subject, atts=(), hour=9):
    return {"id": mid, "threadId": tid, "date": f"{day}T{hour:02d}:00:00+00:00", "subject": subject, "sender": sender,
            "toRecipients": ["x@" + (COMP if CONS in sender else CONS)], "ccRecipients": [], "labelIds": ["INBOX"],
            "snippet": "snippet", "plaintextBody": BODY, "htmlBody": "<p>" + BODY + "</p>",
            "attachments": [{"filename": a, "id": "att-" + a[:6], "mimeType": "application/pdf", "partId": "1"} for a in atts]}


def thread(tid, *messages):
    return {"id": tid, "messageCount": len(messages), "messages": list(messages)}


class World:
    """A mailbox + the fake child. Records every query and every thread read."""

    def __init__(self, threads):
        self.threads = {t["id"]: t for t in threads}
        self.queries, self.reads = [], []
        self.page_cap = 50
        self.ignore_filters = False            # every query answers the whole mailbox (a page that can never be split)
        self.skip = set()                      # queries the child "forgets"
        self.spill = set()                     # thread ids whose PLAIN_TEXT result is too big
        self.giant = set()                     # thread ids too big in every format (MINIMAL too)
        self.empty_all = False                 # every search answers {}
        self.calls = 0
        self.fail_after = None

    @staticmethod
    def _sent(t):
        return any(COMP in m["sender"] for m in t["messages"])

    def _match(self, t, q):
        if self.ignore_filters:
            return True
        a = re.search(r"after:(\d{4})/(\d\d)/(\d\d)", q)
        b = re.search(r"before:(\d{4})/(\d\d)/(\d\d)", q)
        lo = dt.date(*map(int, a.groups())) if a else dt.date.min
        hi = dt.date(*map(int, b.groups())) if b else dt.date.max
        days = [dt.date.fromisoformat(m["date"][:10]) for m in t["messages"]]
        if not any(lo <= d < hi for d in days):
            return False
        sent = self._sent(t)
        has = any(m["attachments"] for m in t["messages"])
        for tok in q.split():
            if tok in ("in:sent", "in:inbox") and not (sent if tok == "in:sent" else not sent):
                return False
            if tok in ("-in:sent", "-in:inbox") and not ((not sent) if tok == "-in:sent" else sent):
                return False
            if tok == "has:attachment" and not has:
                return False
            if tok == "-has:attachment" and has:
                return False
            if tok == "-category:primary":
                return False
        return True

    def _search(self, q):
        hit = [t for t in self.threads.values() if self._match(t, q)]
        shown = hit[: self.page_cap]
        return {"resultCountEstimate": len(hit), "threads": [
            {"id": t["id"], "messageCount": len(t["messages"]),
             "messages": [{"id": m["id"], "sender": m["sender"], "threadId": t["id"]} for m in t["messages"][:5]]}
            for t in shown]} if hit and not self.empty_all else {}

    def child(self, prompt, allowed):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            return None
        ev = []
        if "Queries:" in prompt:
            for i, q in enumerate(re.findall(r"^- (.+)$", prompt.split("Queries:")[1], re.M)):
                self.queries.append(q)
                if q in self.skip:
                    continue
                ev += [use(f"s{i}", SEARCH, query=q, pageSize=50, view="THREAD_VIEW_METADATA_ONLY"),
                       res(f"s{i}", json.dumps(self._search(q)))]
        else:
            fmt = re.search(r"messageFormat (\w+)", prompt).group(1)
            for i, tid in enumerate(re.findall(r"^- (\w+)$", prompt, re.M)):
                self.reads.append((tid, fmt))
                ev.append(use(f"g{i}", GET, threadId=tid, messageFormat=fmt))
                if tid in self.spill and (fmt == "PLAIN_TEXT" or tid in self.giant):
                    ev.append(res(f"g{i}", 'Error: result (91,000 characters) exceeds maximum allowed tokens. Output has '
                                           'been saved to C:/x/.claude/projects/p/tool-results/mcp-gmail-1.txt\nPreview: {"id":'))
                    continue
                t = json.loads(json.dumps(self.threads[tid]))
                if fmt == "MINIMAL":
                    for m in t["messages"]:
                        for k in ("plaintextBody", "htmlBody", "attachments"):
                            m.pop(k, None)
                ev.append(res(f"g{i}", json.dumps(t)))
        return out(*ev)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-bf-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.gi = self.tmp / "gmail_index.sqlite"
        con = GI.connect(self.gi)
        con.commit()
        indexdb.migrate(con)
        con.close()
        self.cfg = {"paths": {"gmail_index": str(self.gi)}, "gmail": {"consultant_domains": [CONS],
                                                                       "company_domains": [COMP]}}
        self.stores = B.Stores(self.cfg, self.gi, self.tmp / "fileindex" / "files.sqlite", self.tmp / "store")
        self.addCleanup(self.stores.close)

    def backfill(self, world, since=SINCE, **kw):
        eng = B.Engine(world.child, "claude_ai_Gmail", workers=1, clock=time.monotonic, **kw)
        return B.Backfill(self.stores, eng, TODAY, since, log=lambda m: None), eng

    def add_mail(self, rows):
        con = sqlite3.connect(self.gi)
        for mid, tid, date, subj, frm in rows:
            con.execute("insert into gmail(message_id, thread_id, date, subject, from_domain, direction, refs) "
                        "values(?,?,?,?,?,?,?)", (mid, tid, date, subj, frm, "other", "[]"))
        con.commit()
        con.close()

    def q(self, sql, *a):
        con = sqlite3.connect(self.gi)
        try:
            return con.execute(sql, a).fetchall()
        finally:
            con.close()


RET_NAME = "HVP-PLAZA-SD-MEC-NGB-KES-0046-00 - B - CS.pdf"
SHEET = "Comment Sheet HVP-PLAZA-SD-MEC-NGB-KES-0046-00.pdf"
SUBJ = "RE: HVP-PLAZA-SD-MEC-NGB-KES-0046-00 Shop drawing"


def world_0046():
    return World([
        thread("t_sub", msg("m_sub", "t_sub", "2026-10-03", "a@" + COMP, "HVP-PLAZA-SD-MEC-NGB-KES-0046-00 Shop drawing",
                            ["HVP-PLAZA-SD-MEC-NGB-KES-0046-00.pdf"])),
        thread("t_ret", msg("m_ret", "t_ret", "2026-10-09", "b@" + CONS, SUBJ, [RET_NAME, SHEET]),
               msg("m_ret2", "t_ret", "2026-10-09", "a@" + COMP, "RE: " + SUBJ)),
        thread("t_news", msg("m_news", "t_news", "2026-10-20", "n@other.example", "Weekly digest")),
    ])


class TestWindows(unittest.TestCase):
    def test_half_months_cover_the_range_without_gaps(self):
        w = B.half_months(dt.date(2025, 9, 1), TODAY)
        self.assertEqual(w[0][:2], ("2025-09a", dt.date(2025, 9, 1)))
        self.assertEqual(w[-1][0], "2026-11b")
        for (_l, _a, b), (_l2, a2, _b2) in zip(w, w[1:]):
            self.assertEqual(b + dt.timedelta(days=1), a2)
        self.assertEqual(len(w), 30)
        self.assertEqual(B.half_months(dt.date(2026, 11, 20), TODAY)[0][:2], ("2026-11b", dt.date(2026, 11, 16)))

    def test_day_form_query_is_exclusive_and_open_ended_today(self):
        self.assertEqual(B.span_query("in:sent", dt.date(2026, 10, 1), dt.date(2026, 10, 15), TODAY),
                         "in:sent after:2026/10/01 before:2026/10/16")
        self.assertEqual(B.span_query("-in:sent", TODAY, TODAY, TODAY), "-in:sent after:2026/11/24")


class TestSpikeShape(unittest.TestCase):
    def test_slim_drops_bodies_and_keeps_attachment_names(self):
        t = thread("t1", msg("m1", "t1", "2026-10-03", "a@x.example", "s", ["f.pdf"]))
        s = B.slim_thread(t)
        self.assertNotIn(BODY, json.dumps(s))
        self.assertEqual(s["messages"][0]["attachments"], [{"name": "f.pdf", "mime": "application/pdf"}])
        self.assertNotIn("att-", json.dumps(s))                       # the attachment id is not stable and not kept
        self.assertIsNone(B.slim_thread({"id": "x", "messages": []}))
        self.assertIsNone(B.slim_thread([]))


class TestEndToEnd(Base):
    def test_return_mail_and_attachments_land_and_no_body_reaches_the_disk(self):
        w = world_0046()
        bf, _eng = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        # the return mail is in the index, parsed with the fixed parser, direction 'return'
        rows = self.q("select direction, refs, rev from gmail where message_id='m_ret'")
        self.assertEqual(rows[0][0], "return")
        self.assertIn("SD-MEC-0046", json.loads(rows[0][1]))
        self.assertNotIn("SD-MEC-00", json.loads(rows[0][1]))
        self.assertEqual(rows[0][2], "00")
        # the attachment rows
        fi = self.stores.fi
        files = fi.execute("select name, kind, code, ref_key, rev, direction, hash_state, source from files "
                           "where message_id='m_ret' order by locator").fetchall()
        self.assertEqual(len(files), 2)
        cs = next(f for f in files if f["name"] == RET_NAME)
        self.assertEqual((cs["kind"], cs["code"], cs["ref_key"], cs["rev"], cs["direction"], cs["hash_state"], cs["source"]),
                         ("cs", "B", "SD-MEC-0046", 0, "received", "remote", "gmail"))
        self.assertEqual(fi.execute("select count(*) from files where locator='m_ret/0/" + RET_NAME + "'").fetchone()[0], 1)
        self.assertEqual(fi.execute("select count(*) from mail_msgs").fetchone()[0], 4)
        # refs from attachment names: one row each, source 'attachment' only where the subject lacks the key
        self.assertEqual(self.q("select refs_src from gmail_refs where message_id='m_sub' and ref_key='SD-MEC-0046'"),
                         [("attachment",)] if "SD-MEC-0046" not in {p["key"] for p in parse_refs(
                             "HVP-PLAZA-SD-MEC-NGB-KES-0046-00 Shop drawing")} else [("subject",)])
        self.assertEqual(self.q("select refs_src from gmail_refs where message_id='m_ret' and ref_key='SD-MEC-0046'"),
                         [("subject",)])
        # every window that was fully answered is done; the one holding today is not
        st = {r[0]: r[1] for r in fi.execute("select window, status from mail_scan")}
        self.assertEqual(st["A:2026-10a"], "done")
        self.assertEqual(st["B1:2026-10a"], "done")
        self.assertEqual(st["A:2026-11b"], "partial")
        # no body, subject-free raw file or marker anywhere on disk (sqlite files, WAL, gmail_raw, the store)
        for p in self.tmp.rglob("*"):
            if p.is_file():
                self.assertNotIn(BODY.encode(), p.read_bytes(), str(p.name))
        self.assertFalse(list((self.tmp / "gmail_raw").glob("backfill_[0-9]*")) if (self.tmp / "gmail_raw").exists() else [])

    def test_the_gap_numbers_move(self):
        con = sqlite3.connect(self.gi)
        con.execute("insert into docs(source, ref_key, ref_type, return_date, rev) values('master_logs','SD-MEC-0046','SD','2026-10-09','0')")
        con.execute("insert into docs(source, ref_key, ref_type, return_date, rev) values('master_logs','SD-MEC-0050','SD',NULL,'0')")
        con.commit()
        con.close()
        before = B.coverage(self.gi)
        self.assertEqual((before["no_mail"], before["returned_no_return_mail"]), (2, 1))
        bf, _ = self.backfill(world_0046())
        bf.pass_a(bf.todo("A"))
        after = B.coverage(self.gi)
        self.assertEqual((after["no_mail"], after["returned_no_return_mail"]), (1, 0))


class TestHonesty(Base):
    def test_a_spilled_thread_is_read_as_minimal_and_the_window_is_not_done(self):
        w = world_0046()
        w.spill = {"t_ret"}
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        self.assertIn(("t_ret", "MINIMAL"), w.reads)
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "spilled")
        self.assertEqual(self.q("select direction from gmail where message_id='m_ret'")[0][0], "return")   # the messages came
        self.assertEqual(self.stores.fi.execute("select count(*) from files where message_id='m_ret'").fetchone()[0], 0)
        self.assertEqual(self.stores.fi.execute("select status from mail_msgs where message_id='m_ret'").fetchone()[0], "spilled")
        self.assertEqual(bf.counts["threads_spilled"], 1)
        bf2, _ = self.backfill(w)                                     # a spilled window is not asked for again
        self.assertEqual([x for x in bf2.todo("A") if x[0] == "2026-10a"], [])

    def test_a_thread_too_big_even_as_minimal_is_remembered_and_never_asked_again(self):
        w = world_0046()
        w.spill = w.giant = {"t_ret"}
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "spilled")             # reported, not unread, not done
        self.assertEqual(self.stores.giants(), {"t_ret"})
        self.assertEqual(bf.counts["threads_giant"], 1)
        n = len(w.reads)
        st, _n = bf.read_and_ingest(["t_ret"])
        self.assertEqual((len(w.reads), st["spilled"], st["unread"]), (n, 1, 0))      # no run spent on it again

    def test_spill_file_is_deleted_only_inside_the_cli_tool_results_folder(self):
        home = self.tmp / "home"
        good = home / ".claude" / "projects" / "p" / "tool-results" / "r.txt"
        other = home / "docs" / "r.txt"
        for f in (good, other):
            f.parent.mkdir(parents=True)
            f.write_text("x")
        mk = lambda f: {"cls": "spill", "text": f"exceeds maximum allowed tokens. Output has been saved to {f}."}  # noqa: E731
        with mock.patch("pathlib.Path.home", return_value=home):
            self.assertEqual(B.purge_spill_files([mk(good), mk(other)]), 1)
        self.assertFalse(good.exists())
        self.assertTrue(other.exists())

    def test_a_full_page_that_cannot_be_split_keeps_the_window_partial(self):
        threads = [thread(f"t{i}", msg(f"m{i}", f"t{i}", "2026-10-05", "n@other.example", "x")) for i in range(60)]
        w = World(threads)
        w.ignore_filters = True                                       # every query returns the same 50 of 60
        bf, _ = self.backfill(w, since=dt.date(2026, 10, 1))
        bf.pass_a([x for x in bf.windows if x[0] == "2026-10a"])
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "partial")
        self.assertGreater(bf.counts["unsplittable"], 0)

    def test_a_short_multi_day_window_is_split_and_then_done(self):
        threads = [thread(f"t{i}", msg(f"m{i}", f"t{i}", f"2026-10-{(i % 10) + 1:02d}", "n@other.example", "x"))
                   for i in range(80)]
        w = World(threads)
        bf, eng = self.backfill(w)
        lists = bf.list_b([x for x in bf.windows if x[0] == "2026-10a"])   # no attachments: nothing to list, and complete
        self.assertTrue(lists["2026-10a"]["complete"])
        listed = B.list_spans(eng, {"k": [("-in:sent", dt.date(2026, 10, 1), dt.date(2026, 10, 15), 0)]}, TODAY)
        self.assertTrue(listed["k"]["complete"])
        self.assertEqual(len(listed["k"]["threads"]), 80)             # 80 > one page of 50: the span was halved
        self.assertTrue(any("before:2026/10/08" in q or "before:2026/10/09" in q for q in w.queries))

    def test_an_unanswered_query_is_never_a_done_window(self):
        w = world_0046()
        w.skip = {"-in:sent after:2026/10/09 before:2026/10/10"}
        bf, _ = self.backfill(w)
        bf.pass_a([x for x in bf.windows if x[0] == "2026-10a"])
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "partial")

    def test_an_empty_answer_for_a_day_the_index_has_mail_on_is_suspect(self):
        self.add_mail([("o1", "to1", "2026-10-06T08:00:00+00:00", "x", "other.example"),
                       ("o2", "to2", "2026-10-06T09:00:00+00:00", "y", "other.example")])
        w = World([])
        w.empty_all = True
        bf, _ = self.backfill(w)
        bf.pass_a([x for x in bf.windows if x[0] == "2026-10a"])
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "partial")
        self.assertEqual(bf.counts["empty_suspect_days"], 1)

    def test_a_genuinely_empty_window_is_done(self):
        w = World([])
        bf, _ = self.backfill(w)
        bf.pass_a([x for x in bf.windows if x[0] == "2026-10a"])
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "done")

    def test_a_thread_that_never_came_back_is_unread_and_partial(self):
        w = world_0046()
        orig = w.child

        def drop(prompt, allowed):
            text = orig(prompt, allowed)
            return "\n".join(line for line in text.split("\n") if "t_ret" not in line or "tool_use" in line and False) \
                if "messageFormat" in prompt else text
        w.child = drop
        bf, _ = self.backfill(w)
        bf.pass_a([x for x in bf.windows if x[0] == "2026-10a"])
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "partial")
        self.assertGreater(bf.counts["threads_unread"], 0)


class TestResume(Base):
    def test_done_windows_are_skipped_and_listed_threads_are_not_read_again(self):
        w = world_0046()
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        reads_before = len(w.reads)
        w2 = world_0046()
        bf2, _ = self.backfill(w2)
        todo = [x[0] for x in bf2.todo("A")]
        self.assertEqual(todo, ["2026-11b"])                          # only the window that holds today is open
        bf2.pass_a(bf2.todo("A"))
        bf2.pass_b(bf2.todo("B1", "B2", "B3"))
        self.assertEqual(w2.reads, [])
        self.assertGreater(reads_before, 0)

    def test_a_run_that_runs_out_of_budget_stops_cleanly_and_the_next_one_finishes(self):
        w = world_0046()
        bf, eng = self.backfill(w, max_runs=2)
        bf.pass_a(bf.todo("A"))
        self.assertLessEqual(eng.runs, 2)
        statuses = {r[0]: r[1] for r in self.stores.fi.execute("select window, status from mail_scan")}
        self.assertNotIn("done", [v for k, v in statuses.items() if k == "A:2026-11b"])
        w2 = World(list(w.threads.values()))
        bf2, _ = self.backfill(w2)
        bf2.pass_a(bf2.todo("A"))
        self.assertEqual(self.stores.scan_status("A:2026-10a"), "done")
        self.assertEqual(self.stores.scan_status("A:2026-10b"), "done")


class TestOutage(Base):
    def test_a_streak_of_empty_runs_stops_the_backfill_and_nothing_is_marked_done(self):
        w = World([thread(f"t{i}", msg(f"m{i}", f"t{i}", "2026-10-05", "n@other.example", "x")) for i in range(3)])
        w.fail_after = 0                                              # every run returns nothing: the network is down
        bf, eng = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        self.assertTrue(eng.stopped_by_outage)
        self.assertLessEqual(eng.runs, B.Engine.OUTAGE_STREAK + 3)    # it did not keep burning runs
        self.assertEqual({r[0] for r in self.stores.fi.execute("select status from mail_scan")} - {"partial"}, set())
        self.assertTrue(eng.exhausted())

    def test_one_good_run_resets_the_streak(self):
        w = world_0046()
        bf, eng = self.backfill(w)
        eng._note(False)
        eng._note(False)
        eng._note(True)
        self.assertEqual(eng.streak, 0)
        self.assertFalse(eng.stopped_by_outage)


class TestListCache(Base):
    def test_a_complete_listing_is_reused_by_the_next_run_and_an_incomplete_one_is_not(self):
        w = world_0046()
        bf, _ = self.backfill(w)
        first = bf.list_b([x for x in bf.windows if x[0] == "2026-10a"])
        self.assertTrue(first["2026-10a"]["complete"])
        w2 = World([])
        bf2, _ = self.backfill(w2)
        again = bf2.list_b([x for x in bf2.windows if x[0] == "2026-10a"])
        self.assertEqual(w2.queries, [])                              # no search at all
        self.assertEqual(set(again["2026-10a"]["threads"]), set(first["2026-10a"]["threads"]))
        self.assertEqual(again["2026-10a"]["senders"]["t_ret"], first["2026-10a"]["senders"]["t_ret"])
        w3 = World([])
        w3.skip = {"has:attachment -in:sent after:2026/10/16 before:2026/11/01"}      # one query is never answered
        bf3, _ = self.backfill(w3)
        part = bf3.list_b([x for x in bf3.windows if x[0] == "2026-10b"])
        self.assertFalse(part["2026-10b"]["complete"])
        self.assertIsNone(self.stores.load_list("2026-10b"))                          # an incomplete listing is not cached


class TestLockedStore(Base):
    def test_a_locked_store_is_waited_for_not_fatal(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise sqlite3.OperationalError("database is locked")
            return "ok"
        with mock.patch.object(B.time, "sleep"):
            self.assertEqual(B.retry_locked(flaky), "ok")
            self.assertEqual(len(calls), 3)
            with self.assertRaises(sqlite3.OperationalError):
                B.retry_locked(lambda: (_ for _ in ()).throw(sqlite3.OperationalError("no such table: x")))
            with self.assertRaises(sqlite3.OperationalError):                    # locked for good: it does give up
                B.retry_locked(lambda: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")), tries=2)

    def test_a_write_while_another_connection_holds_the_store_waits_and_lands(self):
        other = sqlite3.connect(self.stores.fi_db, timeout=1)
        other.execute("begin immediate")
        self.stores.fi.execute("pragma busy_timeout=50")                           # the real store waits 30 s; the test must not
        n = []

        def release(_s):
            n.append(1)
            if len(n) == 2:
                other.rollback()
        with mock.patch.object(B.time, "sleep", release):
            self.stores.set_scan("A:x", "done", 1)
        self.assertEqual(self.stores.scan_status("A:x"), "done")
        other.close()


class TestFinalize(Base):
    def test_a_consultant_mail_whose_attachments_name_the_ref_becomes_a_return_with_its_revision(self):
        w = World([thread("t_x", msg("m_x", "t_x", "2026-10-09", "b@" + CONS, "Documents", [RET_NAME, SHEET])),
                   thread("t_w", msg("m_w", "t_w", "2026-10-10", "b@" + CONS, "Withdrawal notice", ["HVP-PLAZA-SD-MEC-NGB-KES-0050-00.pdf"]))])
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        self.assertEqual(self.q("select direction, rev from gmail where message_id='m_x'"), [("consultant_other", None)])
        r = B.finalize(self.stores)
        self.assertEqual(r["att_returns"], 1)
        self.assertEqual(self.q("select direction, rev from gmail where message_id='m_x'"), [("return", "00")])
        self.assertEqual(B.finalize(self.stores)["att_returns"], 0)                      # idempotent
        self.assertEqual(B.coverage(self.gi)["mails"], 2)


class TestPacing(Base):
    def test_a_gap_is_slept_before_every_child_run(self):
        w = world_0046()
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic, gap_s=2.5)
        with mock.patch.object(B.time, "sleep") as sl:
            eng.search(["-in:sent after:2026/10/09 before:2026/10/10"])
            eng.read(["t_ret"])
        self.assertEqual([c.args[0] for c in sl.call_args_list], [2.5, 2.5])
        self.assertEqual(eng.runs, 2)


class TestTooLarge(Base):
    def test_an_attachment_the_connector_refuses_as_too_large_is_skipped_not_retried(self):
        cap = B.DlCapture("claude_ai_Gmail", 1 << 20, self.tmp.resolve())
        dl = "mcp__claude_ai_Gmail__download_gmail_attachment"
        cap.line(json.dumps(use("d0", dl, messageId="m_ret", attachmentId="x", filename=RET_NAME)))
        ev = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "d0", "is_error": True, "content": [
            {"type": "text", "text": 'The attachment "x.pdf" is 14,572,371 bytes, over this tool limit of 12 MB.'}]}]}}
        cap.line(json.dumps(ev))
        self.assertEqual(cap.refused, {("m_ret", RET_NAME)})
        w = world_0046()
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic)
        d = B.Downloader(self.stores, eng, "claude", "haiku", {}, fetch=lambda batch: {"m_ret": []})
        d.refused = {("m_ret", RET_NAME)}
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual(d.counts["too_large"], 1)
        row = self.stores.fi.execute("select hash_state, flags from files where name=?", (RET_NAME,)).fetchone()
        self.assertEqual((row["hash_state"], "too_large" in row["flags"]), ("skipped", True))
        self.assertEqual([x["name"] for x in B.download_targets(self.stores, {("SD", "MEC", 46)})], [SHEET])


class TestReviewFixes(Base):
    """The Opus review items: exact download names, magic bytes of the row's extension, the audit of stored files, the
    mail_msgs upsert, the run-folder sweep, the one-time reference repair."""

    def seed(self):
        w = world_0046()
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        return w

    def downloader(self, w, fetch):
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic)
        return B.Downloader(self.stores, eng, "claude", "haiku", {}, fetch=fetch)

    PDF = b"%PDF-1.4 commented copy " * 8

    def test_only_an_exact_or_normalised_name_is_accepted_never_the_only_file_that_came(self):
        w = self.seed()
        d = self.downloader(w, lambda batch: {"m_ret": [("some other file.pdf", self.PDF)]})
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}, ))
        self.assertEqual(d.counts["files"], 0)                                      # the lone stray file is NOT the wanted one
        self.assertEqual(d.counts["failed"], 2)
        self.assertEqual(self.stores.fi.execute("select hash_err from files where name=?", (RET_NAME,)).fetchone()[0], 1)
        d2 = self.downloader(w, lambda batch: {"m_ret": [(RET_NAME.upper().replace("  ", " "), self.PDF),
                                                         ("  " + SHEET + " ", self.PDF + b"2")]})
        d2.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual(d2.counts["files"], 2)                                     # same names after case / space normalising

    def test_bytes_that_do_not_match_the_rows_extension_are_a_failure(self):
        w = self.seed()
        d = self.downloader(w, lambda batch: {"m_ret": [(RET_NAME, b"<html>not a pdf</html>"), (SHEET, self.PDF)]})
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual((d.counts["files"], d.counts["failed"], d.counts["bad_content"]), (1, 1, 1))
        self.assertEqual(self.stores.fi.execute("select hash_state, hash_err from files where name=?", (RET_NAME,)).fetchone()[:], ("remote", 1))

    def test_the_audit_resets_bad_magic_missing_files_and_two_names_for_one_blob(self):
        w = self.seed()
        d = self.downloader(w, lambda batch: {"m_ret": [(RET_NAME, self.PDF), (SHEET, self.PDF)]})
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))                # one message, same bytes, two names
        self.assertEqual(self.stores.fi.execute("select count(*) from files where hash_state='done'").fetchone()[0], 2)
        r = B.audit_downloads(self.stores)
        self.assertEqual((r["checked"], r["reset"], r["same_blob_two_names"]), (2, 2, 2))
        self.assertEqual(self.stores.fi.execute("select count(*) from files where hash_state='done'").fetchone()[0], 0)
        self.assertEqual(r["blobs_removed"], 1)
        self.assertEqual([p for p in (self.tmp / "store").rglob("*.pdf")], [])        # the stray blob is gone from the store
        self.assertEqual(self.stores.fi.execute("select count(*) from blobs").fetchone()[0], 0)
        # a stored file with the wrong magic, and a stored file that vanished
        d = self.downloader(w, lambda batch: {"m_ret": [(RET_NAME, self.PDF)]})
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        row = self.stores.fi.execute("select sha256 from files where name=?", (RET_NAME,)).fetchone()
        (self.tmp / "store" / row[0][:2] / f"{row[0]}.pdf").write_bytes(b"junk")
        r = B.audit_downloads(self.stores)
        self.assertEqual((r["bad_magic"], r["reset"]), (1, 1))
        self.assertEqual(B.audit_downloads(self.stores)["reset"], 0)                  # nothing left to reset: idempotent

    def test_a_good_download_survives_the_audit(self):
        w = self.seed()
        d = self.downloader(w, lambda batch: {"m_ret": [(RET_NAME, self.PDF), (SHEET, self.PDF + b"x")]})
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        r = B.audit_downloads(self.stores)
        self.assertEqual((r["checked"], r["reset"]), (2, 0))

    def test_a_spilled_reread_never_downgrades_a_listed_message(self):
        w = self.seed()
        thread_ = B.slim_thread(w.threads["t_ret"])
        before = self.stores.fi.execute("select n_atts, status from mail_msgs where message_id='m_ret'").fetchone()[:]
        self.assertEqual(before, (2, "listed"))
        minimal = json.loads(json.dumps(thread_))
        for m in minimal["messages"]:
            m["attachments"] = []
        self.stores.ingest([minimal], status="spilled")
        self.assertEqual(self.stores.fi.execute("select n_atts, status from mail_msgs where message_id='m_ret'").fetchone()[:], (2, "listed"))
        self.stores.ingest([{"id": "t_new", "messageCount": 1, "messages": [dict(minimal["messages"][0], id="m_new", threadId="t_new")]}],
                           status="spilled")
        self.assertEqual(self.stores.fi.execute("select status from mail_msgs where message_id='m_new'").fetchone()[0], "spilled")

    def test_run_folders_of_dead_runs_are_swept_and_a_fresh_one_is_not(self):
        base = self.tmp / "store" / "_run"
        old, fresh = base / "dl-old", base / "dl-fresh"
        for d in (old, fresh):
            (d / "tmp").mkdir(parents=True)
            (d / "tmp" / "x.bin").write_bytes(b"x")
        import os as _os
        past = __import__("time").time() - 7200
        _os.utime(old, (past, past))
        self.assertEqual(B.sweep_run_dirs(self.tmp / "store"), 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def corrupt_like_the_old_parser(self):
        """The state the first two parsers left behind: a bad attachment key, a return label and a revision resting on it."""
        con = sqlite3.connect(self.gi)
        con.execute("insert into gmail(message_id, thread_id, date, subject, from_domain, direction, refs, rev) values"
                    "('m_old','t_old','2026-10-12T08:00:00+00:00','Photos','" + CONS + "','return','[\"SD-MEC-77\"]','01')")
        con.execute("insert into gmail_att_refs values('m_old','SD-MEC-77')")
        con.execute("insert into gmail_att_refs values('m_ret','SD-MEC-100')")                    # '...-0046-100' read as a number
        con.execute("insert into gmail(message_id, thread_id, date, subject, from_domain, direction, refs) values"
                    "('m_sub2','t_s','2026-10-13T08:00:00+00:00','HVP-MAT-ARC-NGB-KES-0005-031 note','" + COMP + "','submission','[\"MAT-ARC-031\"]')")
        con.execute("delete from sync_cursor where name in ('refs_parser','att_refs_parser')")
        con.commit()
        con.close()
        self.stores.fi.execute("insert into files(source, locator, name, ext, message_id, hash_state, present) values"
                               "('gmail','m_old/0/photo.jpg','photo.jpg','jpg','m_old','remote',1)")
        self.stores.fi.commit()

    def test_the_reference_repair_drops_what_the_old_parsers_invented_and_is_idempotent(self):
        self.seed()
        self.corrupt_like_the_old_parser()
        r = B.cleanup_refs(self.stores, self.tmp / "bk")
        self.assertFalse(r["skipped"])
        self.assertEqual(r["att_keys_dropped"], 2)                                          # SD-MEC-77, SD-MEC-100
        self.assertEqual(r["relabels_undone"], 1)                                           # m_old rested on SD-MEC-77 only
        self.assertGreaterEqual(r["revs_changed"], 1)
        self.assertEqual(r["subject_reparse"]["keys_dropped"], 1)                           # MAT-ARC-031 from the subject
        self.assertTrue(list((self.tmp / "bk").glob("gmail_index.before-refs-v*.sqlite")))  # a backup was made first
        self.assertEqual(self.q("select direction, rev from gmail where message_id='m_old'"), [("consultant_other", None)])
        self.assertEqual(json.loads(self.q("select refs from gmail where message_id='m_sub2'")[0][0]), ["MAT-ARC-0005"])
        self.assertEqual(self.q("select ref_key from gmail_att_refs where message_id='m_ret' order by 1"), [("SD-MEC-0046",)])
        self.assertEqual(self.q("select count(*) from gmail_refs where ref_key in ('SD-MEC-77','SD-MEC-100','MAT-ARC-031')"), [(0,)])
        self.assertEqual(self.q("select direction from gmail where message_id='m_ret'"), [("return",)])   # a real return stays
        self.assertEqual(B.cleanup_refs(self.stores, self.tmp / "bk"), {"skipped": True, "cursor": "3"})
        r2 = B.cleanup_refs(self.stores, self.tmp / "bk", force=True)                      # forced again: nothing left to change
        self.assertEqual((r2["att_keys_dropped"], r2["relabels_undone"], r2["revs_changed"], r2["files_reclassified"]), (0, 0, 0, 0))


class TestTiers(Base):
    def test_consultant_threads_are_read_first_then_ours_then_the_rest(self):
        bf, _ = self.backfill(world_0046())
        self.assertEqual(bf.tier_of({CONS}), "B1")
        self.assertEqual(bf.tier_of({COMP, CONS}), "B1")
        self.assertEqual(bf.tier_of({COMP}), "B2")
        self.assertEqual(bf.tier_of({"x.example"}), "B3")
        w = world_0046()
        w.threads["t_x"] = thread("t_x", msg("m_x", "t_x", "2026-10-10", "n@other.example", "Quote", ["quote.pdf"]))
        bf, _ = self.backfill(w)
        bf.pass_b(bf.todo("B1"), ["B1"])
        self.assertEqual({t for t, _f in w.reads}, {"t_ret"})         # only the consultant's thread in tier B1
        bf.pass_b(bf.todo("B3"), ["B3"])
        self.assertIn("t_x", {t for t, _f in w.reads})


class TestDownload(Base):
    def seed(self):
        w = world_0046()
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        return w, bf

    def test_targets_are_the_consultants_files_of_returned_references_only(self):
        self.seed()
        self.assertEqual(len(B.download_targets(self.stores, set())), 0)                # nothing returned: nothing wanted
        t = B.download_targets(self.stores, {("SD", "MEC", 46)})
        self.assertEqual({x["name"] for x in t}, {RET_NAME, SHEET})                     # not our own submission copy
        self.assertEqual({x["pos"] for x in t}, {0, 1})

    def test_bytes_go_to_the_store_with_sha_in_files_and_blobs_and_a_miss_counts_a_try(self):
        w, bf = self.seed()
        data = b"%PDF-1.4 fake commented copy " * 10

        def fetch(batch):
            return {"m_ret": [(RET_NAME, data)]}                     # the comment sheet never arrives
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic)
        dl = B.Downloader(self.stores, eng, "claude", "haiku", {}, fetch=fetch)
        dl.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual((dl.counts["files"], dl.counts["failed"]), (1, 1))
        row = self.stores.fi.execute("select sha256, size, hash_state, qhash from files where name=?", (RET_NAME,)).fetchone()
        import hashlib
        sha = hashlib.sha256(data).hexdigest()
        self.assertEqual((row["sha256"], row["size"], row["hash_state"]), (sha, len(data), "done"))
        self.assertTrue((self.tmp / "store" / sha[:2] / f"{sha}.pdf").is_file())
        self.assertEqual(self.stores.fi.execute("select size from blobs where sha256=?", (sha,)).fetchone()[0], len(data))
        miss = self.stores.fi.execute("select hash_state, hash_err from files where name=?", (SHEET,)).fetchone()
        self.assertEqual((miss["hash_state"], miss["hash_err"]), ("remote", 1))
        left = B.download_targets(self.stores, {("SD", "MEC", 46)})
        self.assertEqual([x["name"] for x in left], [SHEET])                            # a stored file is not fetched again

    def test_store_dir_on_c_is_refused(self):
        with self.assertRaises(SystemExit):
            B.resolve_store({}, r"C:\anything")
        self.assertEqual(B.resolve_store({}, r"E:\zevbot-data\files"), Path(r"E:\zevbot-data\files"))
        self.assertEqual(B.DEFAULT_STORE.drive, "E:")


class TestDlCapture(Base):
    def test_blob_is_read_when_it_arrives_only_from_a_tool_results_folder_under_projects(self):
        proj = self.tmp / "projects"
        good = proj / "p1" / "s1" / "tool-results" / "mcp-claude_ai_Gmail-blob-1-aaaaaa.pdf"
        bad = self.tmp / "elsewhere" / "tool-results" / "mcp-claude_ai_Gmail-blob-2-bbbbbb.pdf"
        for f, data in ((good, b"%PDF-good"), (bad, b"%PDF-bad")):
            f.parent.mkdir(parents=True)
            f.write_bytes(data)
        cap = B.DlCapture("claude_ai_Gmail", 1 << 20, proj.resolve())
        dl = "mcp__claude_ai_Gmail__download_gmail_attachment"
        msg_text = lambda f: ('Downloaded from Gmail by Anthropic tool: "x.pdf" (application/pdf, 9 bytes).'  # noqa: E731
                              f'[Resource from claude.ai Gmail at gmail-attachment://m1/1] Binary content saved to {f}')
        for i, (mid, name, f) in enumerate((("m1", "a.pdf", good), ("m2", "b.pdf", bad))):
            cap.line(json.dumps(use(f"d{i}", dl, messageId=mid, attachmentId="x", filename=name)))
            cap.line(json.dumps(res(f"d{i}", msg_text(f))))
        self.assertEqual(cap.data, {("m1", "a.pdf"): b"%PDF-good"})                 # the second is outside projects
        cap.line("not json")                                                          # never raises on a stray line


class TestRefsParser(unittest.TestCase):
    def keys(self, text):
        return [(r["key"], r["rev"]) for r in parse_refs(text)]

    def test_revision_after_the_number_is_not_the_reference(self):
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-00"), [("SD-MEC-0046", "00")])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-02 Rev 2"), [("SD-MEC-0046", "02")])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046_01"), [("SD-MEC-0046", "01")])      # unchanged

    def test_three_digit_revision_is_anchored_to_the_refs_own_number(self):
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-001"), [("SD-MEC-0046", "001")])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-030"), [("SD-MEC-0046", "030")])
        # not a revision, and NEVER the number: the 3-5 digit part before it is the number
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-100"), [("SD-MEC-0046", None)])
        self.assertEqual(self.keys("HVP-MAT-ARC-0005-031"), [("MAT-ARC-0005", None)])
        self.assertEqual(self.keys("HVP-MAT-ARC-0005-999"), [("MAT-ARC-0005", None)])
        self.assertEqual(self.keys("SD-MEC-46-00"), [("SD-MEC-00", None)])                           # no number to anchor on

    def test_code_a_to_d_and_x_close_a_name(self):
        for c in "ABCDX":
            self.assertEqual(self.keys(f"HVP-PLAZA-SD-MEC-NGB-KES-0046-Code{c}"), [("SD-MEC-0046", None)])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-00-CodeB"), [("SD-MEC-0046", "00")])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-CodeE"), [])                        # E is no status code

    def test_rev_tails_are_stripped_like_the_code_tail(self):
        self.assertEqual(self.keys("P1-SD-MEC-0046-Rev-01"), [("SD-MEC-0046", "01")])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-R-02"), [("SD-MEC-0046", "02")])
        self.assertEqual(self.keys("HVP-PLAZA-SD-MEC-NGB-KES-0046-Rev-01-CodeB"), [("SD-MEC-0046", "01")])

    def test_dash_digits_without_a_known_type_are_no_reference(self):
        self.assertEqual(self.keys("BS-EN-206-1"), [])
        self.assertEqual(self.keys("ISO-IEC-17025-05"), [])
        self.assertEqual(self.keys("EN-1992-1-1"), [])

    def test_the_older_readings_are_still_available_for_the_migration(self):
        old = {r["key"] for r in parse_refs("HVP-MAT-ARC-0005-031 and P1-SD-MEC-0046-Rev-01", legacy=True)}
        self.assertTrue({"MAT-ARC-031", "SD-MEC-01"} <= old)

    def test_plain_references_are_unchanged(self):
        self.assertEqual(self.keys("MAT-ZLA-0042"), [("MAT-ZLA-0042", None)])
        self.assertEqual(self.keys("HVP-PLAZA-MS-ELE-NGB-KES-0004"), [("MS-ELE-0004", None)])
        self.assertEqual(self.keys("HVP-PLAZA-WIR-CIV-NGB-KES-0123_02"), [("WIR-CIV-0123", "02")])


class TestMigrationReparse(Base):
    def test_malformed_keys_are_dropped_good_and_status_keys_stay_and_it_runs_once(self):
        con = sqlite3.connect(self.gi)
        con.execute("delete from sync_cursor where name='refs_parser'")
        rows = [("g1", "HVP-PLAZA-SD-MEC-NGB-KES-0046-00 Shop drawing", '["SD-MEC-00"]', None),
                ("g2", "HVP-PLAZA-SD-MEC-NGB-KES-0046-CodeC returned", '[]', None),
                ("g3", "HVP-PLAZA-MS-ELE-NGB-KES-0004 and HVP-PLAZA-SD-MEC-NGB-KES-0046-01", '["MS-ELE-0004","SD-MEC-01","TEC-GEN-0009"]', "01"),
                ("g4", "no reference at all", '[]', None)]
        for mid, subj, refs, rev in rows:
            con.execute("insert into gmail(message_id, thread_id, date, subject, refs, rev, direction) values(?,?,?,?,?,?,?)",
                        (mid, "t", "2026-10-01T00:00:00+00:00", subj, refs, rev, "other"))
        con.execute("insert into gmail_att_refs values('g4','SD-MEC-0046')")
        con.commit()
        r = indexdb.migrate(con)["reparsed"]
        self.assertEqual((r["rows_changed"], r["keys_dropped"]), (3, 2))                 # SD-MEC-00 and SD-MEC-01
        get = lambda m: (json.loads(con.execute("select refs from gmail where message_id=?", (m,)).fetchone()[0]),  # noqa: E731
                         con.execute("select rev from gmail where message_id=?", (m,)).fetchone()[0])
        self.assertEqual(get("g1"), (["SD-MEC-0046"], "00"))
        self.assertEqual(get("g2")[0], ["SD-MEC-0046"])
        self.assertEqual(get("g3")[0], ["MS-ELE-0004", "SD-MEC-0046", "TEC-GEN-0009"])        # the status key stays
        keys = {(m, k, s) for m, k, s in con.execute("select message_id, ref_key, refs_src from gmail_refs")}
        self.assertNotIn(("g1", "SD-MEC-00", "subject"), keys)
        self.assertIn(("g1", "SD-MEC-0046", "subject"), keys)
        self.assertIn(("g4", "SD-MEC-0046", "attachment"), keys)
        self.assertEqual(con.execute("select count(*) from gmail_refs where ref_key in ('SD-MEC-00','SD-MEC-01')").fetchone()[0], 0)
        self.assertEqual(indexdb.migrate(con)["reparsed"], {})                           # once per parser version
        self.assertIn("SD-MEC-0046", json.loads(con.execute("select refs from gmail where message_id='g4'").fetchone()[0]))
        con.close()

    def test_attachment_keys_survive_a_re_import_of_the_mail(self):
        con = sqlite3.connect(self.gi)
        con.execute("insert into gmail(message_id, thread_id, date, subject, refs, direction) values('g1','t','2026-10-01T00:00:00+00:00','x','[]','other')")
        con.execute("insert into gmail_att_refs values('g1','SD-MEC-0046')")
        con.commit()
        indexdb.migrate(con)
        con.execute("update gmail set refs='[]' where message_id='g1'")                  # the importer rewrote the subject refs
        con.commit()
        indexdb.migrate(con)
        self.assertEqual(con.execute("select ref_key, refs_src from gmail_refs where message_id='g1'").fetchall(),
                         [("SD-MEC-0046", "attachment")])
        con.close()


class TestWireupFixes(Base):
    """B3 fixes: the run-folder sweep age follows the download timeout, an audit never runs beside a download, the incremental
    ("recent") window of the autosync round."""

    PDF = b"%PDF-1.4 commented copy " * 8

    def seed(self):
        w = world_0046()
        bf, _ = self.backfill(w)
        bf.pass_a(bf.todo("A"))
        bf.pass_b(bf.todo("B1", "B2", "B3"))
        return w

    def downloader(self, w, fetch, **kw):
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic)
        return B.Downloader(self.stores, eng, "claude", "haiku", {}, fetch=fetch, **kw)

    # ---- (c) sweep age tied to the download timeout
    def test_the_sweep_age_is_the_larger_of_30_minutes_and_three_download_timeouts(self):
        self.assertEqual(B.run_dir_age(420), 1800.0)
        self.assertEqual(B.run_dir_age(900), 2700.0)
        self.assertEqual(B.run_dir_age(60), 1800.0)

    def test_a_run_folder_younger_than_three_timeouts_is_kept(self):
        import os as _os
        base = self.tmp / "store" / "_run"
        mid = base / "dl-mid"
        (mid / "tmp").mkdir(parents=True)
        past = time.time() - 2000                                      # 33 min: over 30 min, under 3 x 900 s
        _os.utime(mid, (past, past))
        self.assertEqual(B.sweep_run_dirs(self.tmp / "store", timeout=900), 0)
        self.assertTrue(mid.exists())
        self.assertEqual(B.sweep_run_dirs(self.tmp / "store", timeout=420), 1)       # the default timeout: swept
        self.assertFalse(mid.exists())

    def test_the_downloader_sweeps_with_its_own_timeout(self):
        import os as _os
        w = self.seed()
        mid = self.tmp / "store" / "_run" / "dl-mid"
        (mid / "tmp").mkdir(parents=True)
        past = time.time() - 2000
        _os.utime(mid, (past, past))
        d = self.downloader(w, lambda batch: {"m_ret": []}, timeout=900)
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertTrue(mid.exists())                                  # a 900 s child may still be running in that folder
        d2 = self.downloader(w, lambda batch: {"m_ret": []}, timeout=420)
        d2.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertFalse(mid.exists())

    # ---- (d) the audit never runs beside a download
    def test_the_audit_refuses_while_a_download_is_running_and_runs_after(self):
        w = self.seed()
        seen = {}

        def fetch(batch):
            seen["running"] = B.downloads_running(self.tmp / "store")
            seen["audit"] = B.audit_downloads(self.stores)                              # in the middle of a download
            return {"m_ret": [(RET_NAME, self.PDF), (SHEET, self.PDF + b"2")]}
        d = self.downloader(w, fetch)
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual(seen["running"], 1)
        self.assertEqual(seen["audit"], {"refused": "download_in_progress", "downloads": 1})
        self.assertEqual(d.counts["files"], 2)                                          # the download itself was not disturbed
        self.assertEqual(B.downloads_running(self.tmp / "store"), 0)                    # the lock is released
        r = B.audit_downloads(self.stores)
        self.assertEqual((r["checked"], r["reset"]), (2, 0))

    def test_every_shard_has_its_own_lock_and_audit_sees_them_all(self):
        store = self.tmp / "store"
        a = B._run_lock(store, "download-0of2.lock")
        b = B._run_lock(store, "download-1of2.lock")
        self.assertTrue(a.acquire() and b.acquire())
        try:
            self.assertEqual(B.downloads_running(store), 2)
            self.assertEqual(B.audit_downloads(self.stores)["refused"], "download_in_progress")
        finally:
            a.release()
            b.release()
        self.assertEqual(B.downloads_running(store), 0)

    def test_a_stale_download_lock_does_not_block_the_audit(self):
        store = self.tmp / "store"
        lock = B._run_lock(store, "download-0of1.lock")
        self.assertTrue(lock.acquire())
        path = store / "_run" / "download-0of1.lock"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["ts"] = time.time() - B.run_dir_age() - 600
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(B.downloads_running(store), 0)                                # a crashed download: not running
        self.assertNotIn("refused", B.audit_downloads(self.stores))
        lock.held = False

    def test_a_second_download_of_the_same_shard_is_refused_and_an_audit_blocks_a_download(self):
        w = self.seed()
        store = self.tmp / "store"
        held = B._run_lock(store, "download-0of1.lock")
        self.assertTrue(held.acquire())
        d = self.downloader(w, lambda batch: self.fail("must not fetch"))
        d.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual(d.counts.get("locked"), 1)
        held.release()
        audit = B._run_lock(store, "audit.lock")
        self.assertTrue(audit.acquire())
        d2 = self.downloader(w, lambda batch: self.fail("must not fetch"))
        d2.run(B.download_targets(self.stores, {("SD", "MEC", 46)}))
        self.assertEqual(d2.counts.get("audit_running"), 1)
        self.assertEqual(B.audit_downloads(self.stores), {"refused": "audit_running"})   # nor two audits at once
        audit.release()
        self.assertEqual(B.downloads_running(store), 0)

    def test_the_audit_command_prints_the_refusal(self):
        import io
        from contextlib import redirect_stdout
        cfg_path = self.tmp / "cfg.json"
        cfg_path.write_text(json.dumps({**self.cfg, "bridge": {"host": "127.0.0.1", "port": 8080}, "allowed_senders": [],
                                        "allowed_recipients": [], "file_index": {"dir": str(self.tmp / "fileindex"),
                                                                                 "store_dir": str(self.tmp / "store")}}),
                            encoding="utf-8")
        lock = B._run_lock(self.tmp / "store", "download-0of1.lock")
        self.assertTrue(lock.acquire())
        try:
            buf = io.StringIO()
            with redirect_stdout(buf), mock.patch.object(B, "resolve_store", return_value=self.tmp / "store"):   # tmp is on C:
                rc = B.main(["audit", "--config", str(cfg_path)])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue().strip().splitlines()[-1])["refused"], "download_in_progress")
        finally:
            lock.release()

    # ---- the incremental window
    def test_recent_mode_labels_the_windows_and_never_marks_them_done(self):
        w = world_0046()
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic)
        bf = B.Backfill(self.stores, eng, TODAY, dt.date(2026, 11, 10), log=lambda m: None, recent=True)
        self.assertTrue(all(x[0].startswith("R") for x in bf.windows))
        self.assertEqual(bf.windows[0][1], dt.date(2026, 11, 10))                       # clipped to --since
        self.assertEqual(len(bf.todo("B1")), len(bf.windows))                           # always everything: no done window
        bf.pass_b(bf.todo("B1", "B2"), ["B1", "B2"])
        rows = self.stores.fi.execute("select window, status from mail_scan").fetchall()
        self.assertTrue(rows and all(r["window"].split(":")[1].startswith("R") for r in rows), [tuple(r) for r in rows])
        self.assertNotIn("done", {r["status"] for r in rows})

    def test_a_recent_run_does_not_poison_the_full_backfills_windows_or_lists(self):
        w = world_0046()
        eng = B.Engine(w.child, "claude_ai_Gmail", workers=1, clock=time.monotonic)
        recent = B.Backfill(self.stores, eng, TODAY, dt.date(2026, 10, 8), log=lambda m: None, recent=True)
        recent.pass_b(recent.todo("B1"), ["B1"])
        full, _ = self.backfill(w)
        self.assertEqual(len(full.todo("B1")), len(full.windows))                       # the full run still has all of its windows
        full.pass_a(full.todo("A"))
        full.pass_b(full.todo("B1", "B2", "B3"))
        self.assertGreaterEqual(self.stores.fi.execute("select count(*) from files where source='gmail'").fetchone()[0], 3)
        self.assertEqual(self.stores.scan_status("B1:2026-10b"), "done")                # the closed window was scanned in full

    def test_the_recent_flag_is_a_run_option(self):
        self.assertIn('"--recent"', Path(B.__file__).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
