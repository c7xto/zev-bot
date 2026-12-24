"""Two wordings that were wrongly refused (they fell through to the chat model): "cover page ref no MAT-CIV-0048" (the
label of the reference read as a negation / stray words) and "please find the attached BOQ" (read as the sender's mail
formula, never as a request for the BOQ attachment). Table-driven; synthetic refs and mail only, no send."""
from __future__ import annotations

import time
import unittest
import zoneinfo

from zevbot import housestyle as HS
from zevbot import mailfiles as MF
from zevbot import transmittals as TX
from tests.zevbot import test_mail_files as T1


def tx_ask(text, noref=False):
    return TX.parse(text) or TX.parse_request(text, allow_noref=noref)


class TestRefLabel(unittest.TestCase):
    def test_a_ref_no_label_reads_exactly_like_the_plain_ask(self):
        plain = tx_ask("cover page MAT-CIV-0048")
        for text in ("cover page ref no MAT-CIV-0048", "cover page ref. no. MAT-CIV-0048", "cover page ref MAT-CIV-0048",
                     "cover page reference number MAT-CIV-0048", "cover page ref# MAT-CIV-0048",
                     "send me the cover page ref no MAT-CIV-0048"):
            self.assertEqual(tx_ask(text), plain, text)
        rev = tx_ask("cover sheet MAT-LAN-0016 rev 1")
        self.assertEqual(tx_ask("cover sheet reference no MAT-LAN-0016 rev 1"), rev)
        self.assertEqual(tx_ask("cover page ref. no. 48", True), tx_ask("cover page 48", True))   # same as without the label

    def test_negations_statements_and_questions_stay_refused(self):
        for text in ("want no cover page MAT-CIV-0048", "status of ref no MAT-CIV-0048", "is cover page ref no MAT-CIV-0048 ready",
                     "no cover page for MAT-CIV-0048", "cover page ref no MAT-CIV-0048 is wrong",
                     "cover page MAT-CIV-0048 ref no need", "no ref no MAT-CIV-0048 cover page",
                     "cover page ref no no MAT-CIV-0048", "cover page MAT-CIV-0048 no need",
                     "no MAT-CIV-0048 cover page"):
            self.assertIsNone(tx_ask(text), text)


class TestPleaseFindTheAttached(unittest.TestCase):
    NOW = time.time()
    TZ = zoneinfo.ZoneInfo("Asia/Dubai")

    def test_table(self):
        yes = ("please find the attached BOQ", "Please find the attached BOQ excel", "find the attached BOQ",
               "please send the attached BOQ")
        no = ("please find attached the BOQ excel from KESTREL", "please see the attached BOQ", "see attached BOQ",
              "please find attached herewith the BOQ", "the attached BOQ is wrong", "did you find the attached BOQ",
              "status of the attached BOQ", "no attachment in that email from KESTREL")
        for q in yes:
            ask = MF.parse(q, self.NOW, self.TZ)
            self.assertIsNotNone(ask, q)
            self.assertIn("boq", ask.terms, q)
        for q in no:
            self.assertIsNone(MF.parse(q, self.NOW, self.TZ), q)

    def test_other_paths_are_unchanged(self):
        for q in ("status of MAT-LAN-0016", "gate pass for plate 12345", "send me the submittal MAT-LAN-0016 tomorrow",
                  "where is the BOQ"):
            self.assertIsNone(MF.parse(q, self.NOW, self.TZ), q)
        self.assertIsNone(tx_ask("send me the submittal MAT-LAN-0016 tomorrow", True))


class TestPilotReply(T1.MailCase):
    def test_the_attached_boq_is_served_from_mail_never_refused(self):
        out = self.ask("please find the attached BOQ")
        self.assertEqual(self.model.calls, [], "it must not fall through to the chat model")
        msgs = [(o["payload"].get("message") or o["payload"].get("caption") or "") for o in out]
        self.assertTrue(msgs and all(m for m in msgs), out)
        for m in msgs:
            self.assertEqual(HS.problems(m), [], m)
        self.assertTrue(any("BOQ" in m for m in msgs), msgs)           # the attachment, or the pick of the mails with one


if __name__ == "__main__":
    unittest.main()
