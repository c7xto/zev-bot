"""bench.submittals checks for the WhatsApp answers (returns, reply text, digest) on SYNTHETIC fixtures: the tracker
passes, and a made-up, dropped or mislabelled answer is caught."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from bench import submittals as B
from zevbot.dc import submittal_ask as SA
from zevbot.dc.service import ADMIN, DCService
from zevbot.dc.submittals import SubmittalTracker
from tests.zevbot.test_submittal_ask import CLOCK, MAILS, ROWS, SYNC, TODAY
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bench-asks-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.wb = make_workbook(self.tmp / "m.xlsx", ROWS)
        self.gi = make_gmail_index(self.tmp / "g.sqlite", SYNC, MAILS)
        self.cfg = {"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gi)}, "dc": {}}
        self.svc = DCService(self.cfg, clock=lambda: CLOCK, tmp_dir=str(self.tmp), state_dir=self.tmp / "s")
        self.tr = SubmittalTracker(self.svc)
        self.truth = B.RawTruth(self.svc.master.rows(), self.gi, self.tr.types, TODAY)


class TestReturnsCheck(Case):
    def ask(self, text):
        return SA.parse(text, TODAY)

    def test_the_tracker_passes_every_window(self):
        for q in ("what came back today", "what came back this week", "what came back last week",
                  "what was rejected this week", "what was approved this week", "what came back in the last 7 days"):
            a = self.ask(q)
            res = self.tr.returns(ADMIN, B._dt.date.fromisoformat(a.start), B._dt.date.fromisoformat(a.end), a.kind)
            r = B.check_returns(res, self.truth, a)
            self.assertTrue(r["pass"], (q, r))

    def test_dropped_invented_and_mislabelled_items_are_caught(self):
        a = self.ask("what came back this week")
        res = self.tr.returns(ADMIN, B._dt.date.fromisoformat(a.start), B._dt.date.fromisoformat(a.end), a.kind)
        dropped = dict(res, items=res["items"][1:])
        self.assertEqual(B.check_returns(dropped, self.truth, a)["missed"], 1)
        invented = dict(res, items=res["items"] + [dict(res["items"][0], rev_num=7)])
        self.assertFalse(B.check_returns(invented, self.truth, a)["pass"])
        wrong = json.loads(json.dumps(res))
        wrong["items"][0]["code"] = "A" if wrong["items"][0]["code"] != "A" else "D"
        self.assertFalse(B.check_returns(wrong, self.truth, a)["pass"])

    def test_a_return_with_no_decision_is_not_an_expected_rejection(self):
        exp = self.truth.expected_returns(B._dt.date(2026, 11, 9), TODAY)
        self.assertEqual(exp[("MAT-ZLA-0305", 0)], "")                      # returned by mail, no code
        self.assertEqual(exp[("MAT-ZLA-0304", 0)], "D")
        self.assertNotIn(("MAT-ZLA-0306", 0), exp)                          # withdrawn
        self.assertNotIn(("MAT-ZLA-0307", 0), exp)                          # multi-reference mail
        self.assertNotIn(("SD-ZLA-0399", 1), exp)                           # not logged, subject revision


class TestTextCheck(Case):
    def test_catches_each_kind_of_bad_reply(self):
        ok = "*1 item with KESTREL:*\n*MAT-ZLA-0309* Rev 00: 40 days"
        self.assertEqual(B.check_text(ok, self.truth, "en"), [])
        self.assertIn("unlogged_ref", B.check_text("*MAT-ZLA-9999* Rev 00", self.truth, "en"))
        self.assertIn("too_long", B.check_text("x" * 901, self.truth, "en"))
        self.assertIn("long_digits", B.check_text("call 971501234567", self.truth, "en"))
        self.assertIn("language", B.check_text("English reply", self.truth, "ar"))
        self.assertIn("language", B.check_text("رد عربي", self.truth, "en"))

    def test_check_ask_passes_and_flags_a_wrong_kind(self):
        r = B.check_ask(self.tr, self.truth, "what was rejected this week", "en", TODAY, "rejected")
        self.assertTrue(r["pass"], r)
        r = B.check_ask(self.tr, self.truth, "what came back this week", "en", TODAY, "pending")
        self.assertEqual(r["reasons"], ["not_parsed"])
        r = B.check_ask(self.tr, self.truth, "ايش اللي انرفض هذا الاسبوع", "ar", TODAY, "rejected")
        self.assertTrue(r["pass"], r)


class TestDigestCheck(Case):
    def test_digest_check_passes_on_the_fixtures(self):
        (self.tmp / "dg").mkdir()
        r = B.check_digest(self.cfg, str(self.tmp / "dg"), self.truth, TODAY)
        self.assertTrue(r["pass"], r)
        self.assertEqual(r["sent"], 1)


if __name__ == "__main__":
    unittest.main()
