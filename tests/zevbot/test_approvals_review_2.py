"""Second review of the approvals fix (six blockers + 7, 8), through the real Pilot. Synthetic passes and people."""
from __future__ import annotations

import re
import unittest

from zevbot.approvals import engine as E
from zevbot.approvals import words as W
from zevbot.dc.corrections import REPLY
from tests.zevbot import test_dc_brain as DB
from tests.zevbot import test_gp_corrections as GC
from tests.zevbot.flow_support import CM, OWNER, RE
from tests.zevbot.test_approvals_review_h1 import CARD, Base

APPROVING = ("no objection", "no objection, approved", "no comments", "no remarks, ok", "no changes",
             "no it's approved", "no, go ahead", "لا مانع", "لا بأس", "لا اعتراض", "لا تعليق", "لا يوجد ملاحظات",
             "no, approve it", "no, sign it", "لا كل شي تمام")
REFERENCES = ("No. 4 is ready", "No. 4 approved", "No. 4 driver has arrived", "No 4 is approved")


class Numbers(unittest.TestCase):
    def test_1_every_number_is_read_as_ok_reads_it(self):
        ar = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
        bad = []
        for n in list(range(1, 2400)) + [9035, 11110]:
            want = W.parse(f"ok {n}").num
            for t in (f"NO {n}", f"reject {n}", f"لا {n}", f"NO TEST-{n}", f"reject GP-{n}", f"لا #{n}",
                      f"NO {str(n).translate(ar)}", f"لا {str(n).translate(ar)}"):
                r = W.parse(t)
                if want != str(n) or r is None or r.num != want:
                    bad.append((t, r and r.num))
        self.assertEqual(bad[:10], [])


class Live(Base):
    mode = "live"

    def at_re(self):
        self.at_cm()
        self.tell("OK 4", who=CM)
        self.assertEqual(self.state_of(), E.AWAIT_RE)

    def follow(self, card, who, lang_reason="wrong truck"):
        """Do what the how-to card says, and nothing else: it ends in a rejection / cancel."""
        self.assertNotIn("+ reason", card)
        self.assertNotIn("مع السبب", card)
        order = "NO " + re.search(r"NO (\d+)", card).group(1)
        self.tell(order, who=who)
        if who == OWNER:
            self.assertEqual(self.state_of(), E.CANCELLED, card)
            return
        self.tell(lang_reason, who=who)
        self.assertEqual(self.state_of(), E.REJECTED, card)


class Blockers(Live):
    def test_2_no_dot_number_is_a_reference_not_an_order(self):
        self.at_cm()
        for swipe in (None, CARD):
            for t in REFERENCES:
                self.tell(t, who=CM, swipe=swipe)
                self.assertEqual(self.state_of(), E.AWAIT_CM, (t, swipe))
                self.assertIsNone(self.rec(4)["awaiting_reason"], (t, swipe))

    def test_3_approving_phrases_never_reject_or_cancel(self):
        for who, stage in ((CM, "at_cm"), (RE, "at_re"), (OWNER, "draft")):
            self.fresh()
            getattr(self, stage)()
            before = self.state_of()
            for t in APPROVING:
                self.tell(t, who=who, swipe=CARD)
                self.assertEqual(self.state_of(), before, (who, t))
                self.assertIsNone(self.rec(4)["awaiting_reason"], (who, t))

    def test_4_after_why_something_else_gets_the_how_card_never_silence(self):
        for who, stage in ((CM, "at_cm"), (RE, "at_re")):
            self.fresh()
            getattr(self, stage)()
            before = self.state_of()
            self.tell("NO 4", who=who)
            for t in ("show me the plate", "give us the new plate", "forward me the licence", "where is the licence?",
                      "send me the driver's licence", "ارسل لي رخصة السائق", "وين الرخصة؟"):
                mark = self.mark()
                got = self.tell(t, who=who)
                self.assertHowNo(got, (who, t))
                self.assertIn(t[:10], " ".join(self.texts(OWNER, mark)), t)
                self.assertEqual(self.state_of(), before, t)
            self.follow(got[0], who)

    def test_6_praise_with_a_but_is_a_rejection(self):
        for t in ("NO 4 the driver name is correct but the plate is wrong", "NO 4 all is fine except the plate",
                  "no 4 the plate is ok, licence expired", "لا 4 صحيح لكن اللوحة غلط"):
            self.fresh()
            self.at_cm()
            self.tell(t, who=CM)
            self.assertEqual(self.state_of(), E.REJECTED, t)

    def test_7_unreadable_stored_cards_ask_which_one(self):
        def boom(*a, **k):
            raise OSError("synthetic")

        self.draft()
        confirms = type("C", (), {"recent": boom})()
        self.p.agent_actions = type("Acts", (), {"confirms": confirms, "mode": "off",
                                                 "quoted_confirm_live": lambda *a: False})()
        got = self.tell("yes")
        self.assertIn("Which one?", " ".join(got))
        self.assertEqual(self.state_of(), E.AWAIT_PROCEED)

    def test_8_no_pass_no_names_the_pass_and_asks_why(self):
        for t in ("NO pass no. 4", "NO pass 4", "no gate pass number 4"):
            self.fresh()
            self.at_cm()
            self.tell(t, who=CM)
            self.assertEqual((self.state_of(), self.rec(4)["awaiting_reason"]), (E.AWAIT_CM, "cm"), t)


class CardsEnd(Live):
    """The how-to card, followed to its end: requester, CM, RE; English and Arabic."""

    def test_follow_every_role_and_language(self):
        for who, stage in ((OWNER, "draft"), (CM, "at_cm"), (RE, "at_re")):
            for t, reason in (("No thanks", "wrong truck"), ("لا شكرا", "اللوحة غلط")):
                with self.subTest(who=who, t=t):
                    self.fresh()
                    getattr(self, stage)()
                    before = self.state_of()
                    got = self.tell(t, who=who, swipe=CARD)
                    self.assertHowNo(got, t)
                    self.assertEqual(self.state_of(), before)       # the sender stops here: nothing happens
                    self.follow(got[0], who, reason)


class AdminCardEnds(Base):
    def test_follow_as_admin(self):
        for t, reason in (("no wrong plate", "wrong truck"), ("لا اللوحة غلط", "اللوحة غلط")):
            with self.subTest(t=t):
                self.fresh()
                self.at_cm()
                got = self.tell(t)
                self.assertHowNo(got, t)
                self.assertNotIn("+ reason", got[0])
                self.assertNotIn("مع السبب", got[0])
                self.tell("NO " + re.search(r"NO (\d+)", got[0]).group(1))
                self.tell(reason)
                self.assertEqual(self.state_of(), E.REJECTED, got)


class FourDigits(Base):
    mode = "live"
    number_start = 1110

    def test_1_a_four_digit_pass_is_the_one_rejected(self):
        for t in ("NO 1110 wrong plate", "لا ١١١٠ اللوحة غلط", "REJECT GP-1110 wrong plate"):
            with self.subTest(t=t):
                self.fresh()
                self.draft_n()
                got = self.tell(t, who=CM)
                self.assertEqual(self.rec(1110)["state"], E.REJECTED, got)

    def draft_n(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.tell("YES")
        self.assertEqual(self.rec(1110)["state"], E.AWAIT_CM)


class SwipedDraftCorrections(GC.CorrCase):
    def swipe_card(self):
        self.p._quote_of = lambda sender, mid: {"is_from_me": True, "text": "Pass TEST-4 ready  Reply YES 4", "id": "q9"}

    def test_5_a_swiped_no_with_a_correction_goes_to_the_draft_desk(self):
        for text, head in (("no, plate is Dubai C 12345", "Updated: plate"),
                           ("no, material is 2 compressors", "Updated: material"),
                           ("no, the driver is Zulu Tester", "Updated: driver")):
            with self.subTest(text=text):
                self.tearDown(), self.doCleanups(), self.setUp()
                self.drafted()
                self.swipe_card()
                m = self.type(text)
                self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
                self.one_event(m, head)


class SwipedDcCorrection(DB.TestCorrectionInThePilot):
    def test_5_a_swiped_no_with_a_dc_correction_goes_to_the_dc_desk(self):
        self.clock.t = DB.ADV_NOW
        self.photo(caption="gate pass, Wood 5 logs")
        self.dc_answer()
        self.p._quote_of = lambda sender, mid: {"is_from_me": True, "text": "📄 Pass: TEST-4", "id": "q9"}
        before = len(self.texts())
        self.say("no, wrong, it was returned on 11 Nov")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(self.texts()[before:], [REPLY["en"]])


for _n in [n for n in vars(DB.TestCorrectionInThePilot) if n.startswith("test_") and n in vars(DB.TestCorrectionInThePilot)]:
    setattr(SwipedDcCorrection, _n, None)                      # its own tests run in test_dc_brain


if __name__ == "__main__":
    unittest.main()
