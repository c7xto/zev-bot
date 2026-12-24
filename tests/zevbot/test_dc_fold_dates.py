"""The rev-label fold decided per mail and by date (Fable's probe of the brain core). A submission mailed under a rev
above MASTER LOGS' latest belongs to an earlier revision only when a return dated AFTER it answers it (or that
revision was still open at its date); a submission after the answer is a new, open revision. Every answer path must
agree. SYNTHETIC refs and titles only."""
from __future__ import annotations

import datetime as _dt
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import arabic_text as AT
from zevbot.dc import display as DLIST
from zevbot.dc.service import DCService
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

D = _dt.date
REF = "ZZ-TEST-TEC-ZRV-AA-BB-0071"
KEY = "TEC-ZRV-0071"
TITLE = "Zebra probe logs north"
OTHER = ("ZZ-TEST-TEC-ZRV-AA-BB-0072", "0", "Zebra probe logs south", D(2026, 10, 1), "", "UR")


def mail(mid, date, rev, direction, st=None, ref=KEY):
    return (mid, date, f"x_{rev} {direction}", [ref], rev, st, direction, "Synthetic mail.")


BASE = [mail("s0", "2026-07-28T13:10:00+04:00", "00", "submission"),
        mail("r0", "2026-08-29T14:14:00+04:00", "00", "return"),
        mail("s1", "2026-09-08T16:19:00+04:00", "01", "submission"),
        mail("r1", "2026-09-28T16:59:00+04:00", "01", "return"),
        mail("s2", "2026-10-12T10:32:00+04:00", "02", "submission")]
S3 = mail("s3", "2026-10-20T13:54:00+04:00", "03", "submission")       # the slip: the log calls it Rev 02
R2 = mail("r2", "2026-11-11T12:10:00+04:00", "02", "return")
S3B = mail("s3b", "2026-11-13T09:00:00+04:00", "03", "submission")     # a real Rev 3 after the answer
LOG01 = [(REF, "0", TITLE, "", D(2026, 8, 31), "C", D(2026, 7, 28)), ("", "1", "", "", D(2026, 9, 29), "C", D(2026, 9, 9))]
LOG2 = ("", "2", "", D(2026, 10, 19), D(2026, 11, 11), "C", D(2026, 10, 20))
NOW = _dt.datetime(2026, 11, 14, 10, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()
PATHS = (KEY, f"any update on {KEY}", "zebra probe logs")


class Probe(unittest.TestCase):
    def answers(self, rows, mails):
        tmp = Path(tempfile.mkdtemp(prefix="zevbot-dc-fold-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        wb = make_workbook(tmp / "ml.xlsx", rows=rows + [OTHER])
        gi = make_gmail_index(tmp / "gi.sqlite", last_sync="2026-11-14T09:30:00+04:00", mails=mails)
        (tmp / "c").mkdir()
        svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(gi), "dc_discrepancies": str(tmp / "d.sqlite")},
                         "dc": {"consultant_name": "QQ"}}, clock=lambda: NOW, tmp_dir=str(tmp / "c"), state_dir=tmp / "st")
        out = {q: svc.lookup(q, "admin", "s1") for q in PATHS}
        self.svc = svc
        return out

    def assert_agree(self, out, rev, status_word):
        single, update, listed = (out[q] for q in PATHS)
        line = DLIST.list_item(listed["display"], KEY)
        self.assertIn(f"(Rev {rev})", single["display"])
        self.assertIn(f"Rev {rev}:*", update["display"])
        self.assertIn(f"Rev {int(rev):02d} ", line)
        for res in (single, update, listed):
            self.assertNotIn("this answer uses MASTER LOGS only", res["display"])   # never the safe minimum
            self.assertIsNone(res.get("guard"))
        self.assertIn(status_word, line)
        self.assertEqual(self.svc.brain.guard_cases(), [])

    def test_a_exact_slip(self):
        out = self.answers(LOG01 + [LOG2], BASE + [S3, R2])
        self.assert_agree(out, "2", "returned 11 Nov")
        self.assertIn("labelled Rev 03; the consultant returned it as Rev 2", out[KEY]["display"])
        self.assertNotIn("labelled", AT.translate(out[KEY]["display"]))

    def test_b_a_real_rev_3_after_the_answer_is_open_not_swallowed(self):
        out = self.answers(LOG01 + [LOG2], BASE + [S3, R2, S3B])
        self.assert_agree(out, "3", "not returned yet")
        self.assertIn("Submitted:* 13 Nov 2026", out[KEY]["display"])
        self.assertIn("*MASTER LOGS:* missing", out[PATHS[1]]["display"])
        self.assertIn("Rev 03 resubmitted 13 Nov (from email)", out[PATHS[2]]["display"])   # the item says it

    def test_c_a_true_open_rev_n_plus_1(self):
        out = self.answers(LOG01 + [LOG2], BASE + [R2, S3B])
        self.assert_agree(out, "3", "not returned yet")
        self.assertNotIn("labelled", out[KEY]["display"])

    def test_d_master_logs_lags_the_return_mail_is_used(self):
        r2 = mail("r2", "2026-11-11T12:10:00+04:00", "02", "return", {KEY: {"rev": "2", "status": "C"}})
        out = self.answers(LOG01, BASE + [S3, r2])
        self.assert_agree(out, "2", "returned 11 Nov")
        self.assertIn("labelled Rev 03; the consultant returned it as Rev 2", out[KEY]["display"])
        self.assertIn("(email from QQ)", out[PATHS[1]]["display"])
        self.assertIn("Rev 02 returned 11 Nov (from email)", out[PATHS[2]]["display"])

    def test_e_two_slips_before_one_answer(self):
        out = self.answers(LOG01 + [LOG2], BASE + [S3, mail("s4", "2026-10-25T10:00:00+04:00", "04", "submission"), R2])
        self.assert_agree(out, "2", "returned 11 Nov")

    def test_e2_a_slip_then_a_real_rev_4_after_the_answer(self):
        out = self.answers(LOG01 + [LOG2], BASE + [S3, R2, mail("s4", "2026-11-13T10:00:00+04:00", "04", "submission")])
        self.assert_agree(out, "4", "not returned yet")

    def test_f_a_resubmission_later_on_the_return_day_is_open(self):
        out = self.answers(LOG01 + [LOG2], BASE + [R2, mail("s3b", "2026-11-11T15:00:00+04:00", "03", "submission")])
        self.assert_agree(out, "3", "not returned yet")

    def test_f2_a_mail_earlier_on_the_return_day_is_answered_by_it(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 11, 11), "C", "")]
        out = self.answers(rows, BASE + [mail("s3", "2026-11-11T09:00:00+04:00", "03", "submission"), R2])
        self.assert_agree(out, "2", "returned 11 Nov")

    def test_g2_g3_after_the_return_by_dubai_time_is_open(self):
        out = self.answers(LOG01 + [LOG2], BASE + [R2, mail("s3b", "2026-11-11T19:00:00Z", "03", "submission")])
        self.assert_agree(out, "3", "not returned yet")
        rows = LOG01 + [("", "2", "", D(2026, 10, 19), "", "UR", D(2026, 10, 20))]
        out = self.answers(rows, BASE + [mail("r2", "2026-11-11T17:30:00+04:00", "02", "return", {KEY: {"rev": "2", "status": "C"}}),
                                         mail("s3b", "2026-11-12T09:00:00+04:00", "03", "submission")])
        self.assert_agree(out, "3", "not returned yet")

    def test_h2_a_logged_withdrawal_after_the_mail_wins_in_every_path(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 11, 11), "W", "")]
        out = self.answers(rows, BASE + [S3])
        self.assert_agree(out, "2", "withdrawn 11 Nov")
        self.assertIn("labelled Rev 03; MASTER LOGS has it as Rev 2", out[KEY]["display"])

    def test_h3_a_withdrawal_before_the_mail_leaves_it_open(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 10, 15), "W", "")]
        out = self.answers(rows, BASE + [S3])
        self.assert_agree(out, "3", "not returned yet")

    def test_j_an_old_revs_late_return_does_not_answer_the_open_rev(self):
        rows = [(REF, "0", TITLE, "", D(2026, 8, 31), "C", D(2026, 7, 28)), ("", "1", "", "", D(2026, 10, 25), "C", D(2026, 9, 9)),
                ("", "2", "", D(2026, 10, 12), "", "UR", "")]
        out = self.answers(rows, BASE[:3] + [BASE[4], S3])
        self.assert_agree(out, "2", "under review")
        self.assertIn("labelled Rev 03; MASTER LOGS has it as Rev 2", out[KEY]["display"])

    def test_k_and_i2_a_revless_or_multi_ref_return_never_hides_the_open_rev(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 10, 18), "C", "")]
        out = self.answers(rows, BASE + [S3, mail("rx", "2026-11-11T12:10:00+04:00", None, "return")])
        self.assert_agree(out, "3", "returned 11 Nov")
        multi = ("rx", "2026-11-11T12:10:00+04:00", "RE: x_00 return", ["TEC-ZRV-0072", KEY], "00",
                 {"TEC-ZRV-0072": {"rev": "0", "status": "C"}}, "return", "s")
        out = self.answers(rows, BASE + [S3, multi])
        self.assert_agree(out, "3", "not returned yet")         # its table names only the other ref: not attached

    def test_n1_quick_turnaround_real_rev_3_is_open_on_every_path(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 10, 18), "C", "")]
        out = self.answers(rows, BASE + [mail("s3", "2026-10-19T10:00:00+04:00", "03", "submission")])
        self.assert_agree(out, "3", "not returned yet")

    def test_n2_an_older_revs_late_log_return_never_covers_rev_3(self):
        rows = [LOG01[0], ("", "1", "", "", D(2026, 10, 25), "C", D(2026, 9, 9)),
                ("", "2", "", D(2026, 10, 12), D(2026, 10, 18), "C", "")]
        out = self.answers(rows, BASE[:3] + [BASE[4], S3])
        self.assert_agree(out, "3", "not returned yet")

    def test_n13_a_rev_with_its_own_return_is_real(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 11, 11), "C", "")]
        out = self.answers(rows, BASE + [S3, mail("r3", "2026-11-12T12:10:00+04:00", "03", "return")])
        self.assert_agree(out, "3", "returned 12 Nov")

    def test_n5b_n5c_events_after_a_withdrawal_reopen_the_rev(self):
        rows = LOG01 + [("", "2", "", D(2026, 10, 12), D(2026, 10, 15), "W", "")]
        w2 = mail("w2", "2026-10-15T10:00:00+04:00", "02", "withdrawal")
        s2r = mail("s2r", "2026-10-28T10:00:00+04:00", "02", "submission")
        out = self.answers(rows, BASE + [w2, s2r])
        self.assert_agree(out, "2", "resubmitted 28 Oct (from email), not returned yet")
        self.assertIn("MASTER LOGS shows Rev 2 withdrawn on 15 Oct; it was sent again on 28 Oct (email).", out[KEY]["display"])
        out = self.answers(rows, BASE + [w2, s2r, R2])
        self.assert_agree(out, "2", "returned 11 Nov")
        self.assertNotIn("Withdrawn:", out[KEY]["display"])


if __name__ == "__main__":
    unittest.main()
