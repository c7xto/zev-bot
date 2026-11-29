"""bench.scoring.number_check reads the DC number cards (zevbot/dc/numbers.py) correctly: synthetic texts only."""
import unittest

from bench import scoring
from zevbot.dc import numbers as N
from zevbot import housestyle as HS


class TestNumberCheckOnCards(unittest.TestCase):
    def test_one_item_taken_note_after_the_heading(self):
        for lang in ("en", "ar"):
            note = HS.row(HS.ICON_NOTE, "Note" if lang == "en" else "ملاحظة", N.taken_note("WIR-STR-1250", "1250", lang))
            card = "\n".join(["🟡 *Yes, approved as noted 3 Nov*", note, "📄 *Ref:* ZZ-TEST-WIR-STR-AA-BB-1250 (Rev 0)"])
            out = scoring.number_check({"mode": "one", "keys": ["WIR-STR-1250"]}, card)
            self.assertTrue(out["num_taken"], lang)
        self.assertFalse(scoring.number_check({"mode": "one", "keys": ["WIR-STR-1251"]}, card)["num_taken"])

    def test_few_choices_and_no_verdict(self):
        text = N.choices_text("12", [("MS-STR-0012", "Concrete"), ("SD-ARC-0012", "Stair")])
        out = scoring.number_check({"mode": "few", "keys": ["MS-STR-0012", "SD-ARC-0012"]}, text)
        self.assertTrue(out["num_choices"] and out["num_no_verdict"])
        verdict = "🟡 *Yes, approved*\n1. *MS-STR-0012* x\n2. *SD-ARC-0012* y"
        self.assertFalse(scoring.number_check({"mode": "few", "keys": ["MS-STR-0012", "SD-ARC-0012"]}, verdict)["num_no_verdict"])

    def test_ask_is_a_card_without_picks_or_a_status_row(self):
        for lang in ("en", "ar"):
            card = N.ask_text("7", "SD-ARC-0007", lang)
            self.assertTrue(scoring.number_check({"mode": "none"}, card)["num_ask"], lang)
        self.assertFalse(scoring.number_check({"mode": "none"}, "one plain line (for example SD-ARC-0007)")["num_ask"])
        self.assertFalse(scoring.number_check({"mode": "none"}, N.ask_text("7", "SD-ARC-0007") + "\n📌 *Status:* x")["num_ask"])
        self.assertFalse(scoring.number_check({"mode": "none"}, N.choices_text("7", [("A-B-0001", "t")]))["num_ask"])


if __name__ == "__main__":
    unittest.main()
