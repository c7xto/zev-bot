"""Opus review of claude/mail-sync-fix (7f5d5e5..acd2f5e): HIGH-1/2, M-1..M-5, L-1..L-4. No mail text in any fixture."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import unittest
from unittest import mock

from zevbot import gmailserver as GS
from tests.zevbot.test_gmail_sync_fix import GET, SEARCH, Base, TestThinConnector, dated_thread, out, res, use

SPILL = "Error: result exceeds maximum allowed tokens. Output has been saved to C:/x.txt"


class Windowed(Base):
    """Borrows the day-window fixtures of TestThinConnector."""
    thin = TestThinConnector.thin
    handler = TestThinConnector.handler
    today_has = TestThinConnector.today_has
    page = 50

    def handler_with_get(self, get_text):
        base = self.handler([self.thin("t_new1", "m_new1")])

        def h(cmd, prompt):
            if "Call " + GET in prompt:
                ids = re.findall(r"^- (\w+)$", prompt, re.M)
                ev = []
                for i, t in enumerate(ids):
                    ev += [use(f"g{i}", GET, threadId=t, messageFormat="MINIMAL"), res(f"g{i}", get_text)]
                return out(*ev)
            return base(cmd, prompt)
        return h


class TestHigh1PageSize(Windowed):
    def test_a_child_that_ignores_the_page_size_makes_every_window_short_and_holds(self):
        self.today_has()
        self.page = 10
        code, _p, syncs = self.drive(self.handler([self.thin("t_new1", "m_new1")]))
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertIn("--hold-cursor", syncs[0])

    def test_the_page_size_comes_from_the_tool_call_and_the_rule_uses_it(self):
        row = lambda est, n, tok=False, ps=50: {"estimate": est, "threads": {str(i): (1, []) for i in range(n)},
                                                "token": tok, "page_size": ps}
        is_short = self.F.is_short
        self.assertFalse(is_short(row(27, 24)))                    # the live 24 Nov shape still passes
        self.assertFalse(is_short(row(4, 1)))
        self.assertTrue(is_short(row(31, 24)))                     # 24 + max(5, 24 // 5) = 29 is the limit
        self.assertTrue(is_short(row(80, 1)))
        self.assertTrue(is_short(row(27, 24, ps=None)))            # no pageSize in the call
        self.assertTrue(is_short(row(8, 8, ps=10)))                # asked for 10, got 10
        self.assertTrue(is_short(row(50, 50)))
        self.assertTrue(is_short(row(3, 2, True)))
        self.assertFalse(is_short({**row(80, 60), "split": True}))
        ev = [use("a", SEARCH, query="q", pageSize=7), res("a", "{}"), use("b", SEARCH, query="q"), res("b", "{}")]
        its, _u, _r = self.F.classify_results(out(*ev).split("\n"), {SEARCH})
        self.assertEqual([i["page_size"] for i in its], [7, None])


class TestHigh2Undated(Windowed):
    def test_windowed_mode_holds_when_the_importer_skipped_undated_mail(self):
        self.today_has()
        self.sync_out = json.dumps({"indexed": 0, "bad_date": 1, "bad_date_hold": 1, "cursor_held": True})
        code, _p, _s = self.drive(self.handler([self.thin("t_new1", "m_new1")]))
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertTrue(self.last_json()["partial"])


class TestRealImporterUndated(Base):
    """The REAL importer: skipped (undated) mail is not a complete check."""

    def page_file(self, dated: bool, mid="m1"):
        f = self.tmp / f"page_{mid}.json"
        f.write_text(json.dumps([{"id": mid, "thread_id": "t1", "date": "2026-11-24T09:00:00Z" if dated else None,
                                  "subject": "s", "from": "a@x.example"}]), encoding="utf-8")
        return f

    def cursors(self):
        con = sqlite3.connect(self.gi)
        try:
            return dict(con.execute("select name, value from sync_cursor").fetchall())
        finally:
            con.close()

    def test_an_undated_message_is_not_stamped_fresh_until_it_has_been_tried_three_times(self):
        from scripts import gmail_import as GI
        rows = []
        for _ in range(4):
            c = GI.run([self.page_file(False)], str(self.gi), None, (), ())
            rows.append((c["bad_date"], c["bad_date_hold"], c["bad_date_given_up"],
                         "gmail_last_sync" in self.cursors()))
        self.assertEqual(rows[0], (1, 1, 0, False))
        self.assertEqual(rows[2], (1, 1, 0, False))
        self.assertEqual(rows[3], (1, 0, 1, True))             # the fourth run moves on and says so (given up = 1)

    def test_a_dated_run_resets_the_streak_and_stamps(self):
        from scripts import gmail_import as GI
        GI.run([self.page_file(False)], str(self.gi), None, (), ())
        c = GI.run([self.page_file(True, "m2")], str(self.gi), None, (), ())
        self.assertEqual((c["bad_date_hold"], c["indexed"]), (0, 1))
        self.assertIn("gmail_last_sync", self.cursors())
        self.assertEqual(self.cursors()["bad_date_streak"], "0")

    def test_the_sync_step_reports_the_hold(self):
        from zevbot.dc import sync
        GIf = self.page_file(False)
        got = sync.import_mail([GIf.parent], self.gi, {})
        self.assertTrue(got["cursor_held"])
        self.assertEqual(got["bad_date_hold"], 1)

    def test_a_future_dated_mail_never_becomes_the_cursor(self):
        from scripts import gmail_import as GI
        f = self.tmp / "future.json"
        f.write_text(json.dumps([{"id": "mf", "thread_id": "tf", "date": "2031-01-01T00:00:00Z", "subject": "s",
                                  "from": "a@x.example"}]), encoding="utf-8")
        GI.run([f], str(self.gi), None, (), ())
        self.assertLess(self.cursors()["gmail_newest_date"][:4], "2027")
        GI.mark_checked(str(self.gi))
        self.assertLess(self.cursors()["gmail_newest_date"][:4], "2027")


class TestM1M5Unreadable(Windowed):
    def test_a_too_large_thread_holds_three_rounds_then_is_reported_as_incomplete_every_round(self):
        self.today_has()
        seen = []
        for _ in range(4):
            code, _p, _s = self.drive(self.handler_with_get(SPILL))
            seen.append((code, self.last_json().get("incomplete_threads")))
        self.assertEqual([c for c, _i in seen], [self.F.EXIT_PARTIAL, self.F.EXIT_PARTIAL, 0, 0])
        self.assertEqual([i for _c, i in seen], [0, 0, 1, 1])   # never silent: counted from the round it is given up

    def test_a_thread_that_always_errors_is_counted_and_reported_after_the_hold_rounds(self):
        self.today_has()
        got = []
        for _ in range(4):
            code, _p, _s = self.drive(self.handler_with_get(json.dumps({"error": "backend"})))
            got.append((code, self.last_json().get("given_up_threads")))
        self.assertEqual(got[0][0], self.F.EXIT_PARTIAL)
        self.assertEqual(got[-1], (0, 1))

    def test_running_out_of_time_is_a_backlog_that_holds_and_is_never_given_up(self):
        self.today_has()
        real = self.F.run_child
        calls = {"n": 0}

        def limited(*a, **k):
            if "Call " + GET in a[1]:
                calls["n"] += 1
                if calls["n"] > 1:                              # no time left after the first batch
                    return None, [], a[5], "configured", 1, []
            return real(*a, **k)
        threads = [self.thin("t_a%d" % i, "m_a%d" % i) for i in range(3)]
        with mock.patch.object(self.F, "THREADS_PER_RUN", 1), mock.patch.object(self.F, "run_child", side_effect=limited):
            code, _p, _s = self.drive(self.handler(threads))
        j = self.last_json()
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertGreaterEqual(j["threads_unasked"], 1)
        self.assertEqual(j["given_up_threads"], 0)

    def test_a_half_window_that_is_still_full_is_split_by_inbox_next(self):
        self.today_has()
        base = self.handler([self.thin("t_new1", "m_new1")])

        def h(cmd, prompt):
            if "Queries:" in prompt:
                ev = []
                for i, q in enumerate(re.findall(r"^- (\S.+)$", prompt, re.M)):
                    th = [self.thin("t_new1", "m_new1")] if "-in:sent" in q and "before" not in q else []
                    big = bool(th) and "in:inbox" not in q
                    ev += [use(f"s{i}", SEARCH, query=q, pageSize=50),
                           res(f"s{i}", json.dumps({"resultCountEstimate": "80" if big else str(len(th)),
                                                    "threads": th}))]
                return out(*ev)
            return base(cmd, prompt)
        code, prompts, syncs = self.drive(h)
        self.assertEqual(code, 0, self.captured[-300:])
        self.assertTrue(any("has:attachment" in p for p in prompts))
        self.assertTrue(any("in:inbox" in p for p in prompts))
        self.assertNotIn("--hold-cursor", syncs[0])

    def test_a_window_that_stays_full_at_every_split_is_counted_unsplittable_and_held(self):
        self.today_has()
        code, _p, syncs = self.drive(self.handler([self.thin("t_new1", "m_new1")], estimate=80))
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertGreaterEqual(self.last_json()["unsplittable_windows"], 1)


class TestM2M3Canary(Windowed):
    def test_the_canary_prompt_loads_its_tool_first(self):
        self.assertIn("ToolSearch", self.F.CANARY_PROMPT)

    def test_the_canary_query_is_one_more_query_of_the_same_child_run(self):
        self.today_has()
        code, prompts, _s = self.drive(self.handler([self.thin("t_new1", "m_new1")]))
        self.assertEqual(code, 0)
        self.assertEqual(sum("- newer_than:2d" in p for p in prompts), 1)
        self.assertFalse([p for p in prompts if p.startswith("You check whether a mailbox")])

    def canary_handler(self, canary_ids, window_threads):
        def h(cmd, prompt):
            if "Queries:" in prompt:
                ev = []
                for i, q in enumerate(re.findall(r"^- (\S.*)$", prompt, re.M)):
                    th = canary_ids if q == "newer_than:2d" else (
                        window_threads if "-in:sent" in q and "before" not in q else [])
                    ev += [use(f"s{i}", SEARCH, query=q, pageSize=50),
                           res(f"s{i}", json.dumps({"resultCountEstimate": str(len(th)), "threads": th}))]
                return out(*ev)
            if "Call " + GET in prompt:
                return self.handler([])(cmd, prompt)
            return out(use("a", SEARCH, query="x"), res("a", json.dumps({"threads": [self.thin("tx", "mx")]})))
        return h

    def test_a_recent_thread_neither_listed_by_the_windows_nor_indexed_fails_the_round(self):
        self.today_has()
        code, _p, syncs = self.drive(self.canary_handler([self.thin("t_ghost", "m_ghost")], [self.thin("t_a", "m_a")]))
        self.assertEqual((code, syncs), (self.F.EXIT_EMPTY_SUSPECT, []))

    def test_windows_empty_while_the_recent_search_lists_mail_fails_even_if_it_is_indexed(self):
        self.today_has()
        code, _p, syncs = self.drive(self.canary_handler([self.thin("t_old", "m_old")], []))
        self.assertEqual((code, syncs), (self.F.EXIT_EMPTY_SUSPECT, []))

    def test_a_quiet_mailbox_is_a_normal_empty_check(self):
        self.today_has()
        code, _p, syncs = self.drive(self.canary_handler([], []))
        self.assertEqual(code, 0)
        self.assertNotIn("--hold-cursor", syncs[0])
        self.assertEqual(self.last_json()["canary"], "empty_ok")

    def test_a_recent_thread_that_the_windows_listed_is_fine(self):
        self.today_has()
        code, _p, _s = self.drive(self.canary_handler([self.thin("t_a", "m_a")], [self.thin("t_a", "m_a")]))
        self.assertEqual(code, 0)


class TestM4PagedCompleteness(Windowed):
    def test_a_paged_run_that_fills_its_page_without_a_token_switches_to_day_windows(self):
        self.today_has()
        full = {"resultCountEstimate": "400", "threads": [dated_thread("t%d" % i, "m%d" % i) for i in range(10)]}
        windowed = self.handler([self.thin("t_new1", "m_new1")])

        def h(cmd, prompt):
            if "Queries:" in prompt or "Call " + GET in prompt:
                return windowed(cmd, prompt)
            return out(use("a", SEARCH, query="x", pageSize=10), res("a", json.dumps(full)))
        code, prompts, _s = self.drive(h)
        self.assertTrue(prompts[0].startswith("You fetch e-mail metadata"))
        self.assertTrue(any(p.startswith("You list e-mail thread ids") for p in prompts))
        self.assertEqual(code, 0)

    def test_paged_short_unit(self):
        pg = lambda n, est, ps, nxt=False: {"tool": "search", "cls": "page", "next": nxt, "page_size": ps,
                                            "text": json.dumps({"resultCountEstimate": str(est),
                                                                "threads": [{"id": str(i)} for i in range(n)]})}
        self.assertFalse(self.F.paged_short([pg(3, 3, 10)]))
        self.assertTrue(self.F.paged_short([pg(10, 10, 10)]))
        self.assertTrue(self.F.paged_short([pg(4, 40, 10)]))
        self.assertFalse(self.F.paged_short([pg(4, 5, None)]))
        self.assertFalse(self.F.paged_short([pg(10, 18, 10, True), pg(8, 18, 10)]))   # followed to the end: complete


class TestLows(Base):
    def test_l1_the_sync_card_says_partly_fetched_and_loudly_counts_unreadable_threads(self):
        import datetime as dt
        from zevbot.dc import syncdesk as SD
        now = dt.datetime(2026, 11, 24, 16, 0, tzinfo=dt.timezone(dt.timedelta(hours=4)))
        plan = {"mail_asked": True, "mode": "mail"}
        part = SD.result_card({"mail": {"due": True, "rc": 10, "fetched_messages": 5}}, plan, "en", now)
        self.assertIn("Partly fetched, continues next round", part)
        self.assertNotIn("The fetch failed", part)
        loud = SD.result_card({"mail": {"due": True, "rc": 0, "given_up_threads": 2, "incomplete_threads": 3}},
                              plan, "en", now)
        self.assertIn("3 threads could not be read", loud)
        self.assertIn("جزئياً", SD.result_card({"mail": {"due": True, "rc": 10}}, plan, "ar", now))
        self.assertIn("looked wrong", SD.result_card({"mail": {"due": True, "rc": 11}}, plan, "en", now))

    def test_l1_the_new_counts_survive_into_the_round_log(self):
        from zevbot.dc import autosync
        got = autosync._counts({"incomplete_threads": 2, "given_up_threads": 1, "bad_date_given_up": 3, "secret": 9})
        self.assertEqual(got, {"incomplete_threads": 2, "given_up_threads": 1, "bad_date_given_up": 3})

    def test_l3_the_server_cache_is_written_atomically(self):
        p = self.tmp / "cache.json"
        with mock.patch("zevbot.gmailserver.os.replace", wraps=os.replace) as rp:
            GS.remember("a", "b", p, now=1.0)
        self.assertEqual(rp.call_count, 1)
        self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["a"]["server"], "b")
        self.assertEqual([f.name for f in self.tmp.iterdir() if f.name.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
