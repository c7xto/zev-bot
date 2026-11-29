"""bench.submittals scorer on SYNTHETIC fixtures: the tracker passes, and a made-up note is caught."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from bench import submittals as B
from zevbot.dc.service import ADMIN, DCService
from zevbot.dc.submittals import SubmittalTracker
from tests.zevbot.test_submittals import MAILS, ROWS, Dt, R
from tests.fixtures.dc_synthetic import FRESH_SYNC, NOW, make_gmail_index, make_workbook


class TestSubmittalsBench(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bench-sub-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        wb = make_workbook(self.tmp / "m.xlsx", ROWS)
        gi = make_gmail_index(self.tmp / "g.sqlite", FRESH_SYNC, MAILS)
        self.cfg = {"paths": {"master_logs": str(wb), "gmail_index": str(gi)}, "dc": {}}
        svc = DCService(self.cfg, clock=lambda: NOW, tmp_dir=str(self.tmp), state_dir=self.tmp / "s")
        self.tr = SubmittalTracker(svc)
        _q, ctx = svc._start("", ADMIN, "t")
        self.truth = B.RawTruth(svc.master.rows(), gi, self.tr.types, ctx["today"])

    def test_tracker_passes_every_check(self):
        for days in (0, 14, 30):
            r = B.check_pending(self.tr.pending(ADMIN, days, limit=None), self.truth, days)
            self.assertTrue(r["pass"], (days, r))
        for sev in ("high", "all"):
            r = B.check_notes(self.tr.discrepancies(ADMIN, sev, limit=None), self.truth, sev)
            self.assertTrue(r["pass"], (sev, r))

    def test_a_sunday_consultant_return_agrees_with_the_tracker(self):
        """A Sunday INCOMING return moves to Monday (owner rule): the bench oracle passes the direction too."""
        rows = ROWS + [R("0712", "0", "Sunday return not logged", Dt(2026, 10, 1), "", "UR")]
        mails = MAILS + [("m-712", "2026-10-18T11:00:00+04:00", "RE: 0712", ["MAT-ZLA-0712"], None,
                          {"MAT-ZLA-0712": {"rev": "0", "status": "B"}}, "return", "x")]       # Sunday 18 Oct
        wb = make_workbook(self.tmp / "m3.xlsx", rows)
        gi = make_gmail_index(self.tmp / "g3.sqlite", FRESH_SYNC, mails)
        svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(gi)}, "dc": {}}, clock=lambda: NOW,
                        tmp_dir=str(self.tmp), state_dir=self.tmp / "s3")
        tr = SubmittalTracker(svc)
        _q, ctx = svc._start("", ADMIN, "t")
        truth = B.RawTruth(svc.master.rows(), gi, tr.types, ctx["today"])
        notes = tr.discrepancies(ADMIN, "all", limit=None)
        sun = next(n for n in notes["notes"] if n["key"] == "MAT-ZLA-0712")
        self.assertEqual(sun["mail_date"], "2026-10-19")                 # Monday, not Sunday
        self.assertIsNone(B.check_note(sun, truth))
        self.assertTrue(B.check_notes(notes, truth, "all")["pass"])
        self.assertTrue(B.check_pending(tr.pending(ADMIN, 14, limit=None), truth, 14)["pass"])

    def test_made_up_notes_are_hallucinations(self):
        res = self.tr.discrepancies(ADMIN, "all", limit=None)
        good = next(n for n in res["notes"] if n["kind"] == "return_not_logged")
        sub = next(n for n in res["notes"] if n["kind"] == "rev_named_in_mail")
        fakes = [{**good, "rev_num": 3}, {**good, "key": "MAT-ZLA-0201"}, {**good, "message_id": "nope"},
                 {**good, "mail_date": "2026-01-01"}, {**sub, "kind": "rev_not_logged"}]
        for f in fakes:
            self.assertIsNotNone(B.check_note(f, self.truth), f)

    def test_a_subject_revision_taking_an_item_off_is_caught(self):
        """The bd8fe7b bug (a subject "_03" removed an open Rev 2 from pending) must fail the bench."""
        res = self.tr.pending(ADMIN, 14, limit=None)
        item = next(i for i in res["items"] if i["key"] == "MAT-ZLA-0201")
        res["items"].remove(item)
        res["mail_ahead"].append({"ref": item["ref"], "rev": item["rev"], "mail": {
            "kind": "newer_rev", "rev_num": 1, "date": "2026-10-20", "message_id": "m-204"}})
        r = B.check_pending(res, self.truth, 14)
        self.assertFalse(r["pass"])
        fake = {"kind": "newer_rev", "rev_num": 1, "date": "2026-11-05", "message_id": "m-211"}
        self.assertEqual(B.check_ahead(fake, "SD-ZLA-0211", 0, self.truth.standing("SD-ZLA-0211"), self.truth),
                         "ahead_subject_rev")
        wrong_dir = {"kind": "returned", "rev_num": 0, "date": "2026-10-15", "message_id": "m-213"}
        self.assertEqual(B.check_ahead(wrong_dir, "MAT-ZLA-0213", 0, self.truth.standing("MAT-ZLA-0213"),
                                       self.truth), "ahead_wrong_direction_or_rev")
        wrong_date = {"kind": "returned", "rev_num": 0, "date": "2026-10-21", "message_id": "m-204"}
        self.assertEqual(B.check_ahead(wrong_date, "MAT-ZLA-0204", 0, self.truth.standing("MAT-ZLA-0204"),
                                       self.truth), "ahead_date_wrong")

    def test_a_withdrawal_note_after_a_reissue_is_caught(self):
        """The follow-up to 1383896: a withdrawal note for an item reissued after the withdrawal (owner rule:
        the latest replaces the withdrawn one) must fail the bench."""
        rows = ROWS + [R("0240", "0", "Reissued after withdrawal", Dt(2026, 10, 20), "", "UR"),
                       R("0241", "0", "Reissued by mail only", Dt(2026, 10, 1), "", "UR")]
        mails = MAILS + [("m-240w", "2026-10-10T10:30:00+04:00", "0240 withdrawn", ["MAT-ZLA-0240"], "00", None,
                          "withdrawal", "x"),
                         ("m-241w", "2026-10-12T10:00:00+04:00", "0241 withdrawn", ["MAT-ZLA-0241"], "00", None,
                          "withdrawal", "x"),
                         ("m-241s", "2026-10-15T10:00:00+04:00", "0241 resubmission", ["MAT-ZLA-0241"], "00", None,
                          "submission", "x")]
        wb = make_workbook(self.tmp / "m2.xlsx", rows)
        gi = make_gmail_index(self.tmp / "g2.sqlite", FRESH_SYNC, mails)
        svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(gi)}, "dc": {}}, clock=lambda: NOW,
                        tmp_dir=str(self.tmp), state_dir=self.tmp / "s2")
        _q, ctx = svc._start("", ADMIN, "t")
        truth = B.RawTruth(svc.master.rows(), gi, self.tr.types, ctx["today"])
        real = next(n for n in SubmittalTracker(svc).discrepancies(ADMIN, "all", limit=None)["notes"]
                    if n["kind"] == "withdrawal_not_logged")          # the plain case (0213) is backed
        self.assertIsNone(B.check_note(real, truth))
        fake = {**real, "key": "MAT-ZLA-0240", "ref": "ZZ-TEST-MAT-ZLA-AA-BB-0240", "message_id": "m-240w",
                "mail_date": "2026-10-12"}  # Sat 10:30 -> Mon (exactly 10:00 is unruled)
        self.assertEqual(B.check_note(fake, truth), "reissued_after_withdrawal")
        ahead = {"kind": "withdrawn", "rev_num": 0, "date": "2026-10-12", "message_id": "m-241w"}
        self.assertEqual(B.check_ahead(ahead, "MAT-ZLA-0241", 0, truth.standing("MAT-ZLA-0241"), truth),
                         "ahead_reissued_after_withdrawal")

    def test_a_dropped_item_is_missed(self):
        res = self.tr.pending(ADMIN, 14, limit=None)
        res["items"] = res["items"][1:]
        r = B.check_pending(res, self.truth, 14)
        self.assertEqual((r["missed"], r["pass"]), (1, False))


if __name__ == "__main__":
    unittest.main()
