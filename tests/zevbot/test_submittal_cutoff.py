"""The discrepancy tracker and the bench oracle use the owner's cutoff rule with BOTH candidates at an unruled time
(exact 16:00 Mon-Fri, exact 10:00 Saturday, Sunday outgoing): a MASTER LOGS date equal to either one is no discrepancy.
SYNTHETIC fixtures only. Mon 5 Oct 2026 and Sat 10 Oct 2026 (Dubai)."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from bench import submittals as B
from zevbot.dc.service import ADMIN, DCService
from zevbot.dc.submittals import SubmittalTracker
from tests.zevbot.test_submittals import Dt, R
from tests.fixtures.dc_synthetic import FRESH_SYNC, NOW, make_gmail_index, make_workbook

ROWS = [
    R("0801", "0", "Mon 16:00 exact, logged the next day", Dt(2026, 9, 1), Dt(2026, 10, 6), "B", typ="SD"),
    R("0802", "0", "Sat 10:00 exact, logged Monday", Dt(2026, 9, 1), Dt(2026, 10, 12), "B", typ="SD"),
    R("0803", "0", "Mon 17:00, logged the next day", Dt(2026, 9, 1), Dt(2026, 10, 6), "B", typ="SD"),
    R("0804", "0", "Mon 17:00, logged on the day (wrong)", Dt(2026, 9, 1), Dt(2026, 10, 5), "B", typ="SD"),
    R("0805", "0", "Sat 11:00, logged Monday", Dt(2026, 9, 1), Dt(2026, 10, 12), "B", typ="SD"),
    R("0806", "0", "Mon 16:00 submission, logged the next day", Dt(2026, 10, 6), "", "UR", typ="SD"),
    R("0807", "0", "Mon 16:00 return, logged the day", Dt(2026, 9, 1), Dt(2026, 10, 5), "B", typ="SD"),
    R("0808", "0", "Sunday submission, logged Monday", Dt(2026, 10, 12), "", "UR", typ="SD"),
    R("0809", "0", "Sunday submission, logged Tuesday", Dt(2026, 10, 13), "", "UR", typ="SD"),
    R("0810", "0", "Sunday withdrawal, row sent Monday", Dt(2026, 10, 12), "", "UR", typ="SD"),
]

MAILS = [
    ("m-801", "2026-10-05T16:00:00+04:00", "RE: 0801", ["SD-ZLA-0801"], None,
     {"SD-ZLA-0801": {"rev": "0", "status": "B"}}, "return", "x"),
    ("m-802", "2026-10-10T10:00:00+04:00", "RE: 0802", ["SD-ZLA-0802"], None,
     {"SD-ZLA-0802": {"rev": "0", "status": "B"}}, "return", "x"),
    ("m-803", "2026-10-05T17:00:00+04:00", "RE: 0803", ["SD-ZLA-0803"], None,
     {"SD-ZLA-0803": {"rev": "0", "status": "B"}}, "return", "x"),
    ("m-804", "2026-10-05T17:00:00+04:00", "RE: 0804", ["SD-ZLA-0804"], None,
     {"SD-ZLA-0804": {"rev": "0", "status": "B"}}, "return", "x"),
    ("m-805", "2026-10-10T11:00:00+04:00", "RE: 0805", ["SD-ZLA-0805"], None,
     {"SD-ZLA-0805": {"rev": "0", "status": "B"}}, "return", "x"),
    ("m-806", "2026-10-05T16:00:00+04:00", "0806_00 submission", ["SD-ZLA-0806"], "00", None, "submission", "x"),
    ("m-807", "2026-10-05T16:00:00+04:00", "RE: 0807", ["SD-ZLA-0807"], None,
     {"SD-ZLA-0807": {"rev": "0", "status": "B"}}, "return", "x"),
    ("m-808", "2026-10-11T10:00:00+04:00", "0808_00 submission", ["SD-ZLA-0808"], "00", None, "submission", "x"),
    ("m-809", "2026-10-11T10:00:00+04:00", "0809_00 submission", ["SD-ZLA-0809"], "00", None, "submission", "x"),
    ("m-810", "2026-10-11T10:00:00+04:00", "0810 withdrawn", ["SD-ZLA-0810"], "00", None, "withdrawal", "x"),
]


class TestCutoffBoundaries(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-cutoff-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        wb = make_workbook(self.tmp / "m.xlsx", ROWS)
        self.gi = make_gmail_index(self.tmp / "g.sqlite", FRESH_SYNC, MAILS)
        self.svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(self.gi)}, "dc": {}},
                             clock=lambda: NOW, tmp_dir=str(self.tmp), state_dir=self.tmp / "s")
        self.tr = SubmittalTracker(self.svc)

    def test_tracker_accepts_either_candidate_at_an_unruled_time(self):
        """Exact 16:00 Mon and exact 10:00 Sat: the log may hold the raw day or the moved day, both are no discrepancy.
        The Mon 17:00 mail is a specified time: its log date (Tue) stands, a same-day log (Mon) is still flagged."""
        notes = self.tr.discrepancies(ADMIN, "all", limit=None)["notes"]
        keys = {n["key"] for n in notes}
        self.assertNotIn("SD-ZLA-0801", keys)   # Mon 16:00 exact, log Tue: the moved day is a candidate
        self.assertNotIn("SD-ZLA-0802", keys)   # Sat 10:00 exact, log Mon: the moved day is a candidate
        self.assertNotIn("SD-ZLA-0803", keys)   # Mon 17:00 -> Tue (owner rule), log Tue
        self.assertNotIn("SD-ZLA-0805", keys)   # Sat 11:00 -> Mon (owner rule), log Mon
        flagged = [n for n in notes if n["key"] == "SD-ZLA-0804"]
        self.assertEqual([(n["kind"], n["mail_date"]) for n in flagged], [("return_date_differs", "2026-10-06")])

    def test_check_note_accepts_either_candidate(self):
        """The bench oracle must accept the raw day or the moved day at an unruled time, and nothing else."""
        truth = B.RawTruth(self.svc.master.rows(), self.gi, self.tr.types, self._today())

        def note(key, mid, mail_date, kind="return_date_differs"):
            return {"kind": kind, "key": key, "rev_num": 0, "message_id": mid, "mail_date": mail_date}

        # the mail-date gate accepts both candidates (the note's kind then decides; here the log holds a candidate)
        for day in ("2026-10-05", "2026-10-06"):     # Mon 16:00 exact: raw or moved day
            self.assertNotEqual(B.check_note(note("SD-ZLA-0801", "m-801", day), truth), "mail_date_wrong", day)
        for day in ("2026-10-10", "2026-10-12"):     # Sat 10:00 exact: raw or Monday
            self.assertNotEqual(B.check_note(note("SD-ZLA-0802", "m-802", day), truth), "mail_date_wrong", day)
        self.assertEqual(B.check_note(note("SD-ZLA-0801", "m-801", "2026-10-07"), truth), "mail_date_wrong")
        self.assertEqual(B.check_note(note("SD-ZLA-0803", "m-803", "2026-10-05"), truth), "mail_date_wrong")
        real = next(n for n in self.tr.discrepancies(ADMIN, "all", limit=None)["notes"] if n["key"] == "SD-ZLA-0804")
        self.assertIsNone(B.check_note(real, truth))

    def test_submission_at_1600_logged_next_day_is_no_sent_discrepancy(self):
        """Exact 16:00 submission with a Submitted date the next day: the logged candidate stands."""
        notes = self.tr.discrepancies(ADMIN, "all", limit=None)["notes"]
        self.assertFalse([n for n in notes if n["key"] == "SD-ZLA-0806"])

    def test_sunday_outgoing_submission_accepts_only_candidates(self):
        """Sunday outgoing has both candidates (Sun, Mon): a log on Monday stands, a log on Tuesday is flagged."""
        notes = self.tr.discrepancies(ADMIN, "all", limit=None)["notes"]
        self.assertFalse([n for n in notes if n["key"] == "SD-ZLA-0808"])
        flagged = [(n["kind"], n["mail_date"]) for n in notes if n["key"] == "SD-ZLA-0809"]
        self.assertEqual(flagged, [("sent_date_differs", "2026-10-11")])

    def test_withdrawal_takes_no_logged_date(self):
        """A withdrawal has no logged date to match. Its row's sent date (Mon 12) is after it, so it is a reissue:
        skipped, and no note dated by the log."""
        res = self.tr.discrepancies(ADMIN, "all", limit=None)
        self.assertFalse([n for n in res["notes"] if n["key"] == "SD-ZLA-0810"])
        self.assertEqual(res["counts"]["skipped_reissued_after_withdrawal"], 1)

    def _truth(self):
        return B.RawTruth(self.svc.master.rows(), self.gi, self.tr.types, self._today())

    def test_check_note_moved_day_needs_a_logged_date(self):
        """At an unruled time the moved day is accepted only when a row for that revision holds it."""
        truth = self._truth()
        note = {"kind": "return_date_differs", "key": "SD-ZLA-0807", "rev_num": 0, "message_id": "m-807",
                "mail_date": "2026-10-06"}
        self.assertEqual(B.check_note(note, truth), "mail_date_wrong")   # the log holds Mon 5 only
        self.assertNotEqual(B.check_note({**note, "mail_date": "2026-10-05"}, truth), "mail_date_wrong")

    def _today(self):
        _q, ctx = self.svc._start("", ADMIN, "t")
        return ctx["today"]


if __name__ == "__main__":
    unittest.main()
