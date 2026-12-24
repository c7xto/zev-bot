"""Leftover findings about approvals (24 Dec), through the real Pilot. Synthetic passes and people."""
from __future__ import annotations

import unittest
from unittest import mock

from zevbot.approvals import engine as E
from zevbot.approvals import stamp as S
from zevbot.codes import ask_kind
from tests.zevbot.flow_support import CM, OWNER, RE
from tests.zevbot.test_approvals_review_2 import Live
from tests.zevbot.test_approvals_review_h1 import Base


class TwoNumbers(Live):
    """One 'NO' names one pass: more of them reject nothing and are all named back."""

    def two(self):
        self.at_cm()
        self.draft_two()

    def draft_two(self):
        self.photo(caption="gate pass, Sand 2 bags")
        self.tell("YES")
        self.assertEqual(self.state_of(5), E.AWAIT_CM)

    def test_listed_numbers_reject_nothing_and_none_is_dropped(self):
        self.two()
        for text in ("NO 4, 5", "NO 4 and 5", "reject 4 & 5 wrong truck", "NO 4, NO 5", "لا 4 و 5", "NO 4, 977"):
            got = self.tell(text, who=CM)
            self.assertEqual((self.state_of(4), self.state_of(5)), (E.AWAIT_CM, E.AWAIT_CM), text)
            self.assertEqual(len(got), 1, (text, got))
            for n in ("4", "977" if "977" in text else "5"):
                self.assertIn(f"NO {n}", got[0], text)

    def test_a_number_in_the_reason_still_rejects(self):
        self.two()
        self.tell("NO 4 2 compressors are missing", who=CM)
        self.assertEqual((self.state_of(4), self.state_of(5)), (E.REJECTED, E.AWAIT_CM))


class RejectWithoutNumber(Base):
    """'REJECT wrong truck' is the approvals' own word: no other open question swallows it."""

    def test_reject_while_a_request_is_open_gets_the_how_card(self):
        self.at_cm()
        self.photo(plate_text="", run=True)              # another request of theirs is open (the plate is asked)
        got = self.tell("REJECT wrong truck", who=OWNER)
        self.assertEqual(self.state_of(), E.AWAIT_CM)
        self.assertTrue(any("NO 4" in t for t in got), got)


    def test_every_rejecting_word_gets_the_how_card(self):
        self.at_cm()
        self.photo(plate_text="", run=True)
        for text in ("Rejected, wrong truck", "declined wrong truck", "مرفوض الشاحنة غلط"):
            got = self.tell(text, who=OWNER)
            self.assertEqual(self.state_of(), E.AWAIT_CM, text)
            self.assertTrue(any("NO 4" in t for t in got), (text, got))


class ApproverWhoIsAlsoOwner(Live):
    """One message per event."""
    def owners(self):
        self.p.approvals.engine.s["owners"] = [OWNER, CM, RE]

    def test_rejection(self):
        self.owners()
        self.at_cm()
        got = self.tell("NO 4", who=CM)
        mark = self.mark()
        self.tell("wrong truck", who=CM)
        self.assertEqual(self.state_of(), E.REJECTED)
        self.assertEqual(len(self.transcript(CM, mark)), 1, self.transcript(CM, mark))

    def test_final_approval(self):
        self.owners()
        self.p.approvals.engine.s["final_to_owners"] = True
        self.at_re()
        mark = self.mark()
        self.tell("OK 4", who=RE)
        self.assertEqual(self.state_of(), E.DONE)
        got = self.transcript(RE, mark)
        self.assertEqual(len(got), 1, got)
        self.assertTrue(got[0][0], got)

    def test_a_blocked_pass(self):
        self.owners()
        self.at_cm()
        with mock.patch.object(S, "stamp_signature", side_effect=S.StampRefused("synthetic")):
            got = self.tell("OK 4", who=CM)
        self.assertEqual(len(got), 1, got)


class PasswordInOrdinaryWords(unittest.TestCase):
    def test_only_a_request_for_a_password_is_refused(self):
        for t in ("gate pass for 1 safe, the password for the safe is lost", "gate pass, old server, remove the password first",
                  "send me the password protected drawing", "send the drawing without password protection",
                  "gate pass for password reader 2 nos", "send the letter about the password policy",
                  "تصريح خروج لجهاز قفل كلمة المرور"):
            self.assertIsNone(ask_kind(t), t)
        for t in ("what is the wifi password", "send me the password", "my password", "forgot password", "password",
                  "password for the router", "give me the CCTV password", "can you share the email password please",
                  "what's the password of the pump panel", "do you know the wifi password", "is there a password for X",
                  "check the password for the portal", "check the mail for the server password", "I forgot Sam's laptop password",
                  "gate pass, and send me the wifi password", "الرجاء البحث عن كلمة المرور", "كلمة المرور", "ارسل لي كلمة السر", "ما هي كلمة المرور للواي فاي"):
            self.assertEqual(ask_kind(t), "password", t)


class PasswordGuardFailsClosed(unittest.TestCase):
    def test_a_gate_pass_opening_or_a_thing_word_does_not_open_it(self):
        for t in ("gate pass, send me the aconex password", "gate pass. what is the aconex password",
                  "gate pass, aconex password", "gate pass, aconex password please", "gate pass, password lost, send it",
                  "تصريح دخول، ما كلمة المرور", "send me the password lock code", "send me the password panel login",
                  "send me the password field value", "aconex password please", "I need the aconex password",
                  "remind me of the aconex password", "can I have the aconex password", "send me the aconex credentials",
                  "ارسل كلمة مرور الواي فاي", "الرقم السري"):
            self.assertEqual(ask_kind(t), "password", t)

    def test_harmless_wording_stays_allowed(self):
        self.assertIsNone(ask_kind("I need a gate pass for a safe, the password for it is lost"))


class ListsOfPassNumbers(Live):
    def test_every_way_of_listing_rejects_nothing(self):
        self.at_cm()
        self.photo(caption="gate pass, Sand 2 bags")
        self.tell("YES")
        for text in ("NO 4 or 5", "NO 4 also 5", "NO 4 then 5", "REJECT 4 wrong truck, 5 no driver",
                     "NO 4 wrong truck\nNO 5 wrong driver", "NO 4 wrong truck and 5 too", "لا 4 أو 5", "NO 4 as well as 5", "NO 4 with 5", "NO 4 wrong truck. 5 no driver",
                     "NO 4 wrong truck - 5 no driver", "NO 4 wrong truck & 5 no driver"):
            got = self.tell(text, who=CM)
            self.assertEqual((self.state_of(4), self.state_of(5)), (E.AWAIT_CM, E.AWAIT_CM), text)
            self.assertEqual(len(got), 1, (text, got))
            self.assertIn("NO 5", got[0], text)

    def test_a_quantity_or_a_date_still_rejects(self):
        self.at_cm()
        self.photo(caption="gate pass, Sand 2 bags")
        self.tell("YES")
        self.tell("NO 4 wrong truck, 12 bags missing on 5/12 and 2 more", who=CM)
        self.assertEqual((self.state_of(4), self.state_of(5)), (E.REJECTED, E.AWAIT_CM))


class TheReasonReachesWhoMustHaveIt(Base):
    """test mode: the owner is CM, RE and the requester, and the only owner"""

    def test_a_blocked_yes_gives_the_reason_once(self):
        self.p.approvals.engine.s["owners"] = [OWNER]
        self.draft()
        mark = self.mark()
        with mock.patch.object(S, "missing_anchors", return_value=["x"]):
            self.tell("YES")
        got = self.texts(start=mark)
        self.assertEqual(len(got), 1, got)
        self.assertIn("signature boxes not found", got[0])

    def test_an_order_refused_at_stamping_gives_the_reason_once(self):
        self.p.approvals.engine.s["owners"] = [OWNER]
        self.at_cm()
        mark = self.mark()
        with mock.patch.object(S, "stamp_signature", side_effect=S.StampRefused("synthetic refusal")):
            self.tell("approve CM 4")
        got = self.texts(start=mark)
        self.assertEqual(len(got), 1, got)
        self.assertIn("synthetic refusal", got[0])


class ArabicOwnerApprover(Live):
    def test_the_failed_stamp_line_is_arabic(self):
        self.p.approvals.engine.s["owners"] = [OWNER, CM]
        self.at_cm()
        self.tell("مرحبا", who=CM)
        with mock.patch.object(S, "stamp_signature", side_effect=S.StampRefused("synthetic")):
            got = self.tell("موافق", who=CM)
        self.assertEqual(len(got), 1, got)
        self.assertIn("تعذر", got[0])


class PasswordGuardOtherWords(unittest.TestCase):
    def test_other_secret_words_are_refused(self):
        for t in ("send me the passcode", "send me the PIN", "what is the pin for the safe", "aconex pw please",
                  "whats the wifi pass", "login details for aconex", "كلمات المرور", "الرمز السري",
                  "send me the login credentials", "portal credentials please", "gate pass, send me the passcode"):
            self.assertEqual(ask_kind(t), "password", t)

    def test_site_words_pass(self):
        for t in ("gate pass for wood", "status of pass 1035", "access pass for the visitor", "gate pass for anchor pins 20",
                  "send me the pin joint detail", "send me the anchor pin drawing", "send me the PW pump room drawing",
                  "need 3 pin plugs", "send me the company credentials letter", "contractor credentials submittal status",
                  "send SD-0001 without password", "gate pass for 2 password locks"):
            self.assertIsNone(ask_kind(t), t)
