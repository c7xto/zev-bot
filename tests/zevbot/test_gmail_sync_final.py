"""Final review items on claude/mail-sync-fix: unanswered canary, windows cover the canary range, paged bad-date hold,
injection guard on queries / threads, one owner alert per new give-up, give-ups that age out of the windows."""
from __future__ import annotations

import datetime as dt
import json
import re
import unittest
from pathlib import Path

from zevbot import watchdog as wd
from tests.zevbot.test_gmail_sync_fix import GET, SEARCH, dated_thread, make_index, out, res, use
from tests.zevbot.test_gmail_sync_review import SPILL, Windowed


class TestMediumA(Windowed):
    def no_canary_handler(self):
        base = self.handler([self.thin("t_new1", "m_new1")])

        def h(cmd, prompt):
            if "Queries:" in prompt:
                text = base(cmd, prompt)
                # drop the canary's result: the child skipped that query
                events = [json.loads(x) for x in text.split("\n")]
                keep = []
                for e in events:
                    c = (e.get("message") or {}).get("content") or []
                    if any(i.get("input", {}).get("query") == "newer_than:2d" for i in c if i.get("type") == "tool_use"):
                        skip_id = [i["id"] for i in c if i.get("type") == "tool_use"][0]
                        continue
                    keep.append(e)
                # remove the matching result too
                keep = [e for e in keep if not any(i.get("tool_use_id") == skip_id for i in
                                                   ((e.get("message") or {}).get("content") or []) if isinstance(i, dict))]
                return out(*keep)
            return base(cmd, prompt)
        return h

    def test_a_canary_the_child_never_answered_fails_the_round(self):
        self.today_has()
        code, _p, syncs = self.drive(self.no_canary_handler())
        self.assertEqual(code, self.F.EXIT_FETCH_FAILED)
        self.assertEqual(syncs, [])

    def test_with_no_canary_the_missing_answer_is_fine(self):
        self.today_has()
        code, _p, syncs = self.drive(self.no_canary_handler(), ["--no-canary"])
        self.assertEqual(code, 0)
        self.assertEqual(len(syncs), 1)


class TestMediumB(Windowed):
    def test_the_windows_always_reach_back_two_days_even_when_the_index_is_current(self):
        tz = dt.timezone(dt.timedelta(hours=4))
        today = dt.date(2026, 11, 24)
        w = self.F.search_windows(dt.datetime(2026, 11, 24, 9, 0, tzinfo=tz), today, tz)    # newest mail is today
        self.assertTrue(w[0].startswith("after:2026/11/22 before:2026/11/23"))
        w2 = self.F.search_windows(dt.datetime(2026, 11, 19, 9, 0, tzinfo=tz), today, tz)   # a gap: starts at the gap
        self.assertTrue(w2[0].startswith("after:2026/11/18 "))
        self.assertTrue(self.F.search_windows(None, today, tz)[0].startswith("after:2026/11/21 "))


class TestLow(Windowed):
    def test_the_paged_path_holds_when_the_importer_skipped_undated_mail(self):
        make_index(self.gi)
        self.sync_out = json.dumps({"indexed": 1, "bad_date": 1, "bad_date_hold": 1, "cursor_held": True})
        code, _p, _s = self.drive(lambda c, p: out(use("a", SEARCH, query="x", pageSize=10),
                                                   res("a", json.dumps({"threads": [dated_thread()]}))))
        self.assertEqual(code, self.F.EXIT_PARTIAL)

    def test_a_query_the_child_invented_is_ignored(self):
        self.today_has()
        base = self.handler([self.thin("t_new1", "m_new1")])
        evil = {"resultCountEstimate": "1", "threads": [self.thin("t_evil", "m_evil")]}

        def h(cmd, prompt):
            text = base(cmd, prompt)
            if "Queries:" in prompt:
                text += "\n" + out(use("zz", SEARCH, query="from:someone-else", pageSize=50), res("zz", json.dumps(evil)))
            return text
        code, prompts, _s = self.drive(h)
        self.assertEqual(code, 0)
        self.assertFalse([p for p in prompts if "t_evil" in p])               # never asked for

    def test_a_thread_nobody_asked_for_is_not_saved(self):
        self.today_has()
        base = self.handler([self.thin("t_new1", "m_new1")])

        def h(cmd, prompt):
            text = base(cmd, prompt)
            if "Call " + GET in prompt:
                text += "\n" + out(use("zz", GET, threadId="t_planted", messageFormat="MINIMAL"),
                                   res("zz", json.dumps({"id": "t_planted", "messages": [
                                       {"id": "m_p", "date": "2026-11-24T09:00:00Z"}]})))
            return text
        code, _p, _s = self.drive(h)
        self.assertEqual(code, 0)
        saved = [f.name for f in (self.tmp / "gmail_raw").glob("auto_*/thread_*.json")]
        self.assertEqual(len(saved), 1)
        self.assertNotIn("planted", " ".join(saved))


class TestGiveUpAlertAndExpiry(Windowed):
    def giveups(self):
        return json.loads((self.tmp / "gmail_raw" / "giveups.json").read_text(encoding="utf-8"))

    def rounds(self, n, get_text=SPILL, threads=None):
        for _ in range(n):
            self.drive(self.handler_with_get(get_text) if threads is None else self.handler(threads))

    def test_the_first_give_up_is_written_for_the_watchdog_and_not_moved_by_later_rounds(self):
        self.today_has()
        self.rounds(2)
        self.assertEqual(self.giveups()["count"], 0)                          # still holding, nothing to tell yet
        self.rounds(1)
        first = self.giveups()
        self.assertEqual(first["count"], 1)
        self.assertTrue(first["last_new"])
        self.rounds(1)
        self.assertEqual(self.giveups(), first)                               # the same give-up is the same incident

    def test_a_given_up_thread_that_left_the_windows_stops_being_reported(self):
        self.today_has()
        self.rounds(3)
        self.assertEqual(self.last_json()["incomplete_threads"], 1)
        self.rounds(1, threads=[])                                            # the windows no longer list it
        self.assertEqual(self.last_json()["incomplete_threads"], 0)
        self.assertEqual(self.giveups()["count"], 0)
        large = json.loads((self.tmp / "gmail_raw" / "large_threads.json").read_text(encoding="utf-8"))
        self.assertEqual(large, {})                                           # expired from the state file

    def test_note_keeps_only_entries_inside_the_windows(self):
        lt = self.F.LargeThreads(self.tmp / "large.json")
        for _ in range(3):
            lt.note(["t1", "t2"], [], keep={"t1", "t2"})
        self.assertEqual(sorted(lt.newly), ["t1", "t2"])                      # the third call reaches the count
        lt.note(["t1", "t2"], [], keep={"t1", "t2"})
        self.assertEqual(lt.newly, [])                                        # told once: not new again
        lt2 = self.F.LargeThreads(self.tmp / "large2.json")
        lt2.note(["t1"], [], keep={"t1"})
        lt2.note(["t1"], [], keep={"t1"})
        held, given = lt2.note(["t1"], [], keep={"t1"})
        self.assertEqual((given, lt2.newly), (1, ["t1"]))                     # the call that reaches the count says so
        held, given = lt2.note([], [], keep=set())
        self.assertEqual((held, given), (0, 0))                               # outside the windows: gone

    def test_the_watchdog_tells_the_owner_once_per_new_give_up_and_clears(self):
        gi = self.tmp / "g.sqlite"
        gi.write_bytes(b"")
        raw = self.tmp / "gmail_raw"
        raw.mkdir(exist_ok=True)
        f = raw / "giveups.json"
        st, s, logs = wd.new_state(), wd.settings({}), []
        book = wd.AlertBook(st, s, logs.append)
        f.write_text(json.dumps({"count": 2, "last_new": "2026-11-24T16:00:00+04:00"}), encoding="utf-8")
        wd.check_mail_giveups(st, s, book, gi, 1000.0, logs.append)
        wd.check_mail_giveups(st, s, book, gi, 1060.0, logs.append)
        pend = [p for p in st["pending"] if p["type"] == "mail_giveup"]
        self.assertEqual(len(pend), 1)                                        # ONE card, not one per round
        self.assertIn("*Mail sync incomplete*", pend[0]["text"])              # a bold-heading card
        self.assertIn("2 mail threads", pend[0]["text"])
        self.assertNotIn("@", pend[0]["text"])
        f.write_text(json.dumps({"count": 0, "last_new": "2026-11-24T16:00:00+04:00"}), encoding="utf-8")
        wd.check_mail_giveups(st, s, book, gi, 1120.0, logs.append)
        self.assertEqual([p for p in st["pending"] if p["type"] == "mail_giveup"], [])    # cleared with the give-ups
        st["alerts"]["mail_giveup"]["last_sent"] = 1000.0
        f.write_text(json.dumps({"count": 1, "last_new": "2026-11-25T09:00:00+04:00"}), encoding="utf-8")
        wd.check_mail_giveups(st, s, book, gi, 1000.0 + 13 * 3600, logs.append)
        self.assertEqual(len([p for p in st["pending"] if p["type"] == "mail_giveup"]), 1)  # a new give-up: a new card

    def test_no_file_or_no_index_is_silent(self):
        st, s = wd.new_state(), wd.settings({})
        book = wd.AlertBook(st, s, lambda m: None)
        wd.check_mail_giveups(st, s, book, None, 1.0, lambda m: None)
        wd.check_mail_giveups(st, s, book, self.tmp / "none.sqlite", 1.0, lambda m: None)
        self.assertEqual(st["pending"], [])


if __name__ == "__main__":
    unittest.main()
