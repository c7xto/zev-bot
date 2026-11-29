"""Fable review of 294459d: "(from email)" only where the mail gave the date, the guard checks that note, the data-age
note is never glued to a bullet, the LIST fallback page is the smallest. Synthetic data only."""
from __future__ import annotations

import datetime as dt
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import answers as A
from zevbot.dc import display as D
from zevbot.dc import guard as G
from zevbot.dc.service import DCService
from tests.zevbot import test_submittals as TS
from tests.fixtures.dc_synthetic import NOW, make_gmail_index, make_workbook

Dt = dt.date
ROWS = [
    TS.R("0501", "0", "Withdrawn with a submission mail", Dt(2026, 10, 1), Dt(2026, 10, 10), "W"),
    TS.R("0502", "0", "Withdrawn on the logged day", Dt(2026, 10, 1), Dt(2026, 10, 14), "W"),
    TS.R("0503", "0", "Withdrawn a day after the log", Dt(2026, 10, 1), Dt(2026, 10, 13), "W"),
]
MAILS = [
    ("m-501", "2026-10-01T10:00:00+04:00", "0501 submission", ["MAT-ZLA-0501"], "00", None, "submission", "x"),
    ("m-502", "2026-10-14T10:00:00+04:00", "0502 withdrawn", ["MAT-ZLA-0502"], "00", None, "withdrawal", "x"),
    ("m-503", "2026-10-14T10:00:00+04:00", "0503 withdrawn", ["MAT-ZLA-0503"], "00", None, "withdrawal", "x"),
]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-rv-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "copies").mkdir()
        wb = make_workbook(self.tmp / "ml.xlsx", ROWS)
        gi = make_gmail_index(self.tmp / "gi.sqlite", mails=MAILS)
        self.svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(gi),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}, "dc": {}},
                             clock=lambda: NOW, tmp_dir=str(self.tmp / "copies"), state_dir=self.tmp / "st")

    def card(self, q):
        return self.svc.lookup(q, "admin", "rv")["display"]


class TestFromEmailWithdrawn(Case):
    def test_a_logged_withdrawal_with_only_a_submission_mail_has_no_note(self):
        text = self.card("status of MAT-ZLA-0501")
        self.assertIn("📅 *Withdrawn:* 10 Oct 2026\n", text + "\n")
        self.assertNotIn("(from email)", text)

    def test_log_and_withdrawal_mail_on_the_same_day_have_no_note(self):
        text = self.card("status of MAT-ZLA-0502")
        self.assertIn("📅 *Withdrawn:* 14 Oct 2026\n", text + "\n")
        self.assertNotIn("(from email)", text)

    def test_a_withdrawal_mail_on_another_day_is_marked(self):
        text = self.card("status of MAT-ZLA-0503")                  # log 13 Oct, mail 14 Oct: the mail's date is shown
        self.assertRegex(text, r"\*Withdrawn:\* 14 Oct 2026 \(from email\)")

    def test_from_email_on_records(self):
        rec = {"withdrawn": "2026-10-10", "withdrawn_email": None, "log": {"returned": "2026-10-10"}}
        self.assertFalse(D.from_email(rec, "withdrawn"))
        rec = {"withdrawn": "2026-10-14", "withdrawn_email": dt.datetime(2026, 10, 14, 6), "log": {"returned": "2026-10-14"}}
        self.assertFalse(D.from_email(rec, "withdrawn"))
        rec = {"withdrawn": "2026-10-14", "withdrawn_email": dt.datetime(2026, 10, 14, 6), "log": {"returned": ""}}
        self.assertTrue(D.from_email(rec, "withdrawn"))


class TestGuardPointsAtTheNote(Case):
    def test_a_from_email_note_the_resolver_does_not_back_is_flagged(self):
        res = self.svc.lookup("status of MAT-ZLA-0502", "admin", "g1")
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        resolved = {"MAT-ZLA-0502": self.svc._resolved("MAT-ZLA-0502", ctx)}
        refs = self.svc._ref_keys(ctx)
        self.assertEqual(G.check(res, resolved, refs), [])
        bad = {**res, "display": res["display"].replace("📅 *Withdrawn:* 14 Oct 2026", "📅 *Withdrawn:* 14 Oct 2026 (from email)")}
        self.assertEqual([v["rule"] for v in G.check(bad, resolved, refs)], ["from_email_unbacked"])

    def test_a_list_item_note_is_checked_on_its_own_block(self):
        self.svc.lookup("withdrawn", "admin", "g2")
        res = self.svc.lookup("withdrawn", "admin", "g3")
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        keys = [m["ref"] for m in res.get("matches") or []]
        resolved = {self.svc._ref_keys(ctx)[r]: self.svc._resolved(self.svc._ref_keys(ctx)[r], ctx) for r in keys}
        self.assertEqual(G.check(res, resolved, self.svc._ref_keys(ctx)), [])


class TestNoteAndPages(unittest.TestCase):
    def test_the_data_age_note_is_not_glued_to_the_last_bullet(self):
        card = "\n".join(["🔎 *X — 1 item*", "", "• *MAT-A-0001:* t", "• *Status:* Submitted 1 Oct", "", "_Footer._"])
        out = D.add_note(card, "Note: MASTER LOGS was last saved 40 h ago.").split("\n")
        i = out.index("ℹ️ *Note:* MASTER LOGS was last saved 40 h ago.")
        self.assertEqual(out[i - 1], "")                           # a blank line above, after the last bullet
        self.assertEqual(out[i + 1:], ["", "_Footer._"])
        rows = "\n".join(["📊 *X*", "📌 *Status:* a", "", "_Footer._"])
        self.assertEqual(D.add_note(rows, "n").split("\n")[-3:], ["ℹ️ *Note:* n", "", "_Footer._"])

    def test_list_page_falls_back_to_the_smallest_page(self):
        recs = [{"key": f"MAT-ZZZ-{i:04d}", "ref_type": "MAT"} for i in range(40)]
        text, shown = A.full_list_page(recs, limit=20)           # nothing fits: one item, not thirty
        self.assertEqual(shown, 1)
        self.assertEqual(len(re.findall(r"^• MAT", text, re.M)), 1)


if __name__ == "__main__":
    unittest.main()
