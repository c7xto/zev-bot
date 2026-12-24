"""DC: the latest event of a reference is decided by date, and MASTER LOGS is the primary record.

A resubmission mailed under a higher rev label than MASTER LOGS holds (a numbering slip in the subject), answered by a
return dated after it, belongs to the logged revision of that return; it is not an open "not returned yet" revision.
SYNTHETIC fixtures only (invented refs, titles and mails)."""
from __future__ import annotations

import datetime as _dt
import re

from zevbot.dc import arabic_text as AT
from zevbot.dc import display as DLIST
from tests.zevbot.test_dc_lookup import DCCase
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

D = _dt.date
REF = "ZZ-TEST-TEC-ZRV-AA-BB-0091"
TITLE = "Zebra crossing logs north"
# MASTER LOGS: rev 0 and rev 1 returned C, rev 2 received by the consultant 20 Oct and returned 11 Nov, C
LOG = [(REF, "0", TITLE, "", D(2026, 8, 31), "C", D(2026, 7, 28)),
       ("", "1", "", "", D(2026, 9, 29), "C", D(2026, 9, 9)),
       ("", "2", "", "", D(2026, 11, 11), "C", D(2026, 10, 20)),
       ("ZZ-TEST-TEC-ZRV-AA-BB-0092", "0", "Zebra crossing logs south", D(2026, 10, 1), "", "UR")]
NOW = _dt.datetime(2026, 11, 14, 10, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()


def mail(mid, date, rev, direction):
    subj = f"{'RE: ' if direction == 'return' else ''}{REF}_{rev} {direction}"
    return (mid, date, subj, ["TEC-ZRV-0091"], rev, None, direction, "Synthetic mail.")


MAILS = [mail("s0", "2026-07-28T13:10:00+04:00", "00", "submission"),
         mail("r0", "2026-08-29T14:14:00+04:00", "00", "return"),
         mail("s1", "2026-09-08T16:19:00+04:00", "01", "submission"),
         mail("r1", "2026-09-28T16:59:00+04:00", "01", "return"),
         mail("s2", "2026-10-12T10:32:00+04:00", "02", "submission"),
         mail("s3", "2026-10-20T13:54:00+04:00", "03", "submission"),    # the slip: the log calls it Rev 02
         mail("r2", "2026-11-11T12:10:00+04:00", "02", "return")]


class RevLatestCase(DCCase):
    rows = LOG
    mails = MAILS

    def setUp(self):
        super().setUp()
        self.wb = make_workbook(self.tmp / "ml_rev.xlsx", rows=self.rows)
        self.gi = make_gmail_index(self.tmp / "gi_rev.sqlite", last_sync="2026-11-14T09:30:00+04:00", mails=self.mails)
        self.clock.t = NOW
        self.svc = self.service(dc={"consultant_name": "QQ"})


class TestMislabelledResubmission(RevLatestCase):
    def test_single_answer_reports_the_logged_rev_return_and_code(self):
        res = self.ask("TEC-ZRV-0091")
        text = res["display"]
        self.assertIn("(Rev 2)", text)
        self.assertNotIn("Rev 3", text)
        self.assertNotIn("Rev 03", text.replace("labelled Rev 03", ""))
        self.assertIn("*Returned:* 11 Nov 2026", text)
        self.assertIn("Revise & resubmit", text)
        self.assertNotIn("not returned yet", text.lower())
        self.assertNotIn("does not have this revision", text)
        self.assertEqual(res["matches"][0]["rev"], "2")
        self.assertEqual(res["matches"][0]["returned"], "2026-11-11")

    def test_one_note_line_names_the_label_slip(self):
        text = self.ask("TEC-ZRV-0091")["display"]
        note = "Email of 20 Oct was labelled Rev 03; the consultant returned it as Rev 2."
        self.assertEqual(text.count(note), 1, text)

    def test_update_mode_says_returned_not_missing(self):
        text = self.ask("any update on TEC-ZRV-0091")["display"]
        self.assertIn("TEC-ZRV-AA-BB-0091 Rev 2:*", text)
        self.assertIn("*Latest:* Revise & resubmit (Code C) on 11 Nov 2026", text)
        self.assertIn("*MASTER LOGS:* no submission date", text)          # the log has only the received date
        self.assertNotIn("Email shows it was sent", text)                # one note line: the slip note
        self.assertNotIn("not returned yet", text.lower())
        self.assertNotIn("*MASTER LOGS:* missing", text)
        self.assertNotIn("does not have this revision", text)
        self.assertEqual(text.count("labelled Rev 03"), 1, text)

    def test_list_answer_agrees_with_the_single_answer(self):
        text = self.ask("zebra crossing logs")["display"]
        line = DLIST.list_item(text, "TEC-ZRV-0091")
        self.assertIn("Rev 02 returned 11 Nov, revise & resubmit", line, text)
        self.assertNotIn("not updated yet", text)
        self.assertNotIn("Rev 03", text)

    def test_the_timeline_has_no_rev_03(self):
        res = self.ask("history of TEC-ZRV-0091")
        revs = [r["rev"] for r in res.get("revisions") or []]
        self.assertNotIn("3", revs, res["display"])

    def test_arabic_note_line(self):
        ar = AT.line("Email of 20 Oct was labelled Rev 03; the consultant returned it as Rev 2.")
        self.assertTrue(AT.has_arabic(ar), ar)
        self.assertIn("20 Oct", ar)
        self.assertIn("03", ar)
        self.assertIn("2", ar)
        ar_full = AT.translate(self.ask("TEC-ZRV-0091")["display"])
        self.assertNotIn("labelled", ar_full)


class TestGenuinelyOpenResubmission(RevLatestCase):
    """Email Rev 03 mailed AFTER the last return, nothing returned since: it is open and MASTER LOGS lacks it."""
    mails = MAILS + [mail("s3b", "2026-11-13T09:00:00+04:00", "03", "submission")]
    mails = [m for m in mails if m[0] != "s3"]

    def test_still_not_returned_and_missing_from_master_logs(self):
        text = self.ask("any update on TEC-ZRV-0091")["display"]
        self.assertIn("Rev 3:*", text)
        self.assertIn("not returned yet", text.lower())
        self.assertIn("*MASTER LOGS:* missing", text)
        self.assertIn("MASTER LOGS does not have this revision", text)
        self.assertNotIn("labelled", text)

    def test_list_still_flags_master_logs_behind(self):
        text = self.ask("zebra crossing logs")["display"]
        self.assertIn("• *Status:* Rev 03 resubmitted 13 Nov (from email), not returned yet", text)   # the item says it


class TestReturnMailAnswersIt(RevLatestCase):
    """MASTER LOGS still has rev 2 open, but the consultant's return mail of rev 2 is dated after the 'Rev 03' mail."""
    rows = LOG[:2] + [("", "2", "", "", "", "UR", D(2026, 10, 20))]
    mails = MAILS[:-1] + [("r2", "2026-11-11T12:10:00+04:00", f"RE: {REF}_02 return", ["TEC-ZRV-0091"], "02",
                           {"TEC-ZRV-0091": {"rev": "2", "status": "C"}}, "return", "Synthetic mail.")]

    def test_the_return_mail_answers_the_mislabelled_submission(self):
        text = self.ask("any update on TEC-ZRV-0091")["display"]
        self.assertIn("TEC-ZRV-AA-BB-0091 Rev 2:*", text)
        self.assertIn("*Latest:* Revise & resubmit (Code C) on 11 Nov 2026", text)
        self.assertIn("*MASTER LOGS:* no submission or return", text)     # rev 2 open in the log; one note line
        self.assertNotIn("does not have this revision", text)
        self.assertEqual(text.count("labelled Rev 03"), 1, text)
