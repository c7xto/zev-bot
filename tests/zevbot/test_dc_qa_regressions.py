"""The DC-related regressions of the submittal QA run (claude/submittal-qa), flipped from
expectedFailure to passing now that they are fixed: QA-10 (speed: one connection per request), QA-11 (the date source is
honest), QA-12..14 (the DC lists against the owner's style). Synthetic data only: the suite's ZZ-TEST register."""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
from unittest import mock

from tests.zevbot import test_submittals as TS


class TestListPerformance(TS.Case):
    """QA-10: 'what came back today' / 'rejected' / 'approved' took 8 s on the real log (N+1: one resolver pass and
    four sqlite connections per reference, zevbot/dc/submittals.py _mails -> service._email_events -> gmail.events)."""

    def test_qa10_returns_does_not_open_a_connection_per_reference(self):
        opened = []
        real = sqlite3.connect

        def counting(*a, **k):
            opened.append(1)
            return real(*a, **k)
        with mock.patch("zevbot.dc.gmail.sqlite3.connect", counting):
            self.tr.returns("admin", dt.date(2026, 10, 1), dt.date(2026, 11, 9))
        n_refs = len({r[0] for r in TS.ROWS if r[0]})
        self.assertLess(len(opened), n_refs, f"{len(opened)} connections for {n_refs} references")
        self.assertLessEqual(len(opened), 2)

    def test_qa10_a_list_answer_reads_the_mail_in_one_connection(self):
        self.svc.lookup("material submittals under review", "admin", "qa-speed")      # warm the parsed index
        opened = []
        real = sqlite3.connect

        def counting(*a, **k):
            opened.append(1)
            return real(*a, **k)
        with mock.patch("zevbot.dc.gmail.sqlite3.connect", counting):
            self.svc.lookup("LIST", "admin", "qa-speed")
            self.svc.lookup("material submittals approved", "admin", "qa-speed2")
        self.assertLessEqual(len(opened), 12, f"{len(opened)} connections for two list answers")   # a handful, never one per reference

    def test_qa10_the_batched_events_equal_the_one_by_one_events(self):
        keys = ["MAT-ZLA-0204", "SD-ZLA-0210", "MAT-ZLA-0213", "MAT-ZLA-9999", "MAT-ZTW-00031"]
        many = self.svc.gmail.events_many(keys, directions=("submission", "return", "withdrawal"))
        for k in keys:
            self.assertEqual(many[k], self.svc.gmail.events(k, directions=("submission", "return", "withdrawal")), k)
        self.assertTrue(many["MAT-ZLA-0204"][0])
        self.assertEqual(many["MAT-ZLA-9999"], ([], 0))


class TestDcCardFacts(TS.Case):
    """QA-11: the DC card's 'Returned' date comes from the mail when it disagrees with MASTER LOGS. The owner keeps that
    precedence (decision, 19 Nov); the card is honest about it: the row says '(from email)'."""

    def test_qa11_card_dates_are_the_logs_or_a_note_says_otherwise(self):
        res = self.svc.lookup("status of SD-ZLA-0216", "admin", "qa")       # log: returned 10 Oct; mail dated 12 Oct
        text = res.get("display") or ""
        rows = [ln for ln in text.splitlines() if "*Returned:*" in ln]
        # the owner keeps the mail's date (12 Oct); the row says where it came from, or shows the log's own date
        self.assertIn(rows, (["📅 *Returned:* 12 Oct 2026 (from email)"], ["📅 *Returned:* 10 Oct 2026"]), text)

    def test_qa11_a_date_the_log_holds_carries_no_note(self):
        res = self.svc.lookup("status of SD-ZLA-0210", "admin", "qa")       # log and mail agree on 10 Oct
        self.assertNotIn("(from email)", res["display"])

    def test_qa11_a_date_only_the_mail_holds_is_marked(self):
        res = self.svc.lookup("status of MAT-ZLA-0214", "admin", "qa")      # returned by mail this morning, not logged
        self.assertRegex(res["display"], r"\*Returned:\* 9 Nov 2026 \(from email\)")


class TestStyleOfDcLists(TS.Case):
    """QA-12..14: DC list / LIST / counts messages against the owner's style (bold heading with an emoji first, a list
    one item per line, an italic next-step footer)."""

    def test_qa12_the_all_list_goes_down_one_item_per_line(self):
        self.svc.lookup("material submittals under review", "admin", "qa-list")
        text = self.svc.lookup("LIST", "admin", "qa-list").get("display") or ""
        side = [ln for ln in text.splitlines() if len(re.findall(r"\b[A-Z]{2,4}-[A-Z]{2,4}-\d{4}\b", ln)) > 1]
        self.assertEqual(side, [], "several references side by side on one line")

    def test_qa13_every_dc_reply_starts_with_a_bold_heading_with_an_emoji(self):
        for q in ("what is pending", "status of MAT-ZLA-0201"):
            first = (self.svc.lookup(q, "admin", "qa-h").get("display") or "").splitlines()[0]
            self.assertRegex(first, r"^\S{1,4} \*[^*]+\*$|^\*[^*]+\*\s*\S{1,4}$", first)
            self.assertRegex(first, r"^\S{1,4} \*[^*]+\*$", "the heading is first, the emoji before it")

    def test_qa14_next_step_footers_are_italic(self):
        text = self.svc.lookup("material submittals under review", "admin", "qa-f").get("display") or ""
        self.assertRegex(text.splitlines()[-1], r"^_.+_$")
