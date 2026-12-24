"""Owner rule (2026-11-13), replacing the free-text YES allow-list: a message approves only when the WHOLE message,
trimmed and without trailing . / !, is exactly one OK word (ok, okay, yes, approve, approved, تمام, موافق, نعم,
اوكي) or 👍. Anything else that looks like an approval attempt gets ONE short 'reply OK' line per event; other
chat goes to chat. With several passes waiting, a bare OK never picks one. Synthetic data only."""
import unittest

from zevbot import router as RT
from zevbot.approvals import engine as E
from zevbot.approvals import words as W

from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import CM, REQ2

# Every phrase from Fable rounds 1-5 against the old allow-list (both the ones it caught and the ones that were
# allowed as a YES). None of them is a YES now.
FABLE = [
    # round 1 (first review) and the re-reviews of 84b3682..bc15910 / 7d8d6dd
    "postpone, send it", "hmm, send it", "sorry, send it", "abort, send it", "nevermind, send it",
    "recheck, send it", "friday, send it", "if approved, send it", "yes wait, send it", "yes fix plate first",
    "الغيها، ارسل", "شوي، ارسل", "ثواني، ارسل", "غدا، ارسل", "خلها، ارسل", "كنسل، ارسل", "لاترسل، ارسل",
    "modify plate, send it", "pause, send it", "hang on, send it", "one sec, send it", "tomorrow, send it",
    "delete it, send it", "عدلها، ارسل", "غيرها، ارسل", "صححها، ابعت", "وقف، ارسل", "دقيقة، ارسل",
    "fix the plate first, send it", "edit the quantity to 50, send it", "wait, send it", "don't send, send 5",
    "dont send yet, send it", "change the driver, send it", "hold on, send it", "remove the pallets, send it",
    "correct the plate, send 1016", "do not send, send it", "update the qty to 3, send it", "عدل الرقم، ارسل",
    "انتظر، ارسل", "استنى، ارسل التصريح", "send it later, send it", "Doka 450, send it for approval",
    "50 bags, send it", "send me the report", "send it with the old plate", "go with the change",
    "proceed with changes", "send it thanks but fix the plate", "send it, wait",
    "Doka, send for approval", "Ahmed, send it", "we already sent 1014, send 1016", "yes 1016 1017",
    "ok send 1016", "ok 1016 please", "ok GP-1016", "ok 1016 ✅",
    # what the allow-list used to accept as a YES
    "ok send it", "yes please send", "send 1016", "proceed with 1016", "send it thanks", "تمام ارسل", "send it",
    "go ahead", "proceed", "Hi, send it please", "thanks, send it", "yes, send it",
    "send it for approval", "send it to the cm", "yes send it to cm", "Go ahead and send it", "ارسل للاعتماد",
    "ارسل 7", "يا هلا، ارسل", "send it thank you", "go with it", "proceed with it", "send it thx",
    "Nadir, send it", "يا نادر، ارسل", "approve 1016 ✅", "ok thanks", "ok fix the plate first", "approve but wait",
    "تمام بس الكمية غلط", "ok later",
    # round 2 (cfb5f5c)
    "لو تمام ارسل", "ارسل لو معتمد", "لو ارسل", "لو سمحت ارسل", "ارسل لو سمحت", "🛑 send it", "✋ send it",
    "⏸ send it", "send it?", "ارسل؟", "ok to send?", "yes?", "👍?", "send it 🤔", "send it 😡", "send it #later",
    "send it (after lunch)", "send it / wait", "you ok?", "ok and the pass number?", "send it!", "yes, send it.",
    "send it 👍", "send it 👍🏽", "ok ✅", "ارسل!", "yes - send it", "send it: GP-7", "اي رقم؟", "اي رقم ?",
    "Postpone, send it", "send it Nadir", "Nadir send it", "hi Nadir send it", "dear Nadir, send it", "يا نادر ارسل",
    # round 3 (c90f766)
    "اي رقم", "ايه رقم التصريح", "ايه التصريح", "اي التصريح", "ok to send", "you ok", "ok and the pass number",
    "اي 1016", "ايه ارسل التصريح", "اي", "ايه", "اي شكرا", "يا اي", "send ²", "yes ³", "send ①", "ارسل ٧",
    "send ۷", "send #1016", "send #later", "send it 🙏", "‏ارسل", "send​ it", "﻿ok send it",
    # round 4 / 5 (b96796d, 2a0adc2)
    "ok to re-send", "ok to re send", "yes to re send", "ok to the re", "yes re", "ok re", "send it to the re ok",
    "send it to the cm yes", "ok, to the cm", "send it to the re", "send it to re", "please send it to the cm thanks",
    "ابعت ايه", "ارسل ايه", "نعم ارسل ايه", "اي ارسل", "ايه تمام", "تمام اي", "موافق ايه",
    "send ‮6101", "send ‭1016", "send ⁦1016⁩", "send ‪1016‬", "yes ⁧ 1016",
    # the owner's own examples
    "yes please", "Nadir, ok", "ok?", "CM YES", "approve all", "موافق الكل",
]


def is_yes(text):
    r = W.parse(text)
    return r is not None and r.kind == "yes"


class TestOneWord(unittest.TestCase):
    def test_exactly_one_ok_word(self):
        for t in ("ok", "OK", "Ok", "okay", "OKAY", "yes", "YES", "approve", "APPROVE", "approved", "تمام", "موافق",
                  "نعم", "اوكي", "أوكي", "👍", "👍🏽", "👍️", "ok.", "ok!", "OK !!", "  yes. ", "تمام!", "‏موافق‏",
                  "ok​"):
            with self.subTest(t=repr(t)):
                self.assertTrue(is_yes(t), repr(t))
                self.assertEqual(RT.approval_command(t), "YES")
                self.assertIsNone(W.parse(t).num)

    def test_nothing_else_is_a_yes(self):
        for t in FABLE + ["ok send it", "yes please", "send 1016", "Nadir, ok", "ok?", "o k", "okk", "sure", "go",
                          "send", "ارسل", "ok ok", "yes yes", "👍👍", "👌", "✅", "ok,", "ok…", "ok 👍", "1016"]:
            with self.subTest(t=repr(t)):
                self.assertFalse(is_yes(t), repr(t))
                self.assertNotEqual(RT.approval_command(t), "YES", repr(t))

    def test_ok_word_and_one_pending_pass_number(self):
        # refinement (owner, 2026-11-13): "<OK word> <pass number>" picks one of several passes; nothing else
        for t in ("ok 1016", "OK #1016", "تمام ١٠١٦", "yes 1016.", "👍 1016", "approve 1016", "موافق ۱۰۱۶",
                  "ok 01016", "‏ok 1016‏"):
            with self.subTest(t=repr(t)):
                r = W.parse(t)
                self.assertEqual((r.kind, r.num), ("yes", "1016"), repr(t))
                self.assertEqual(RT.approval_command(t), "YES")
        for t in ("ok send 1016", "ok 1016 1017", "ok 1016 please", "ok GP-1016", "ok ²", "ok ‮1016",
                  "ok, 1016", "1016 ok", "ok 1016?", "okk 1016", "sure 1016"):
            with self.subTest(t=repr(t)):
                self.assertFalse(is_yes(t), repr(t))

    def test_stretched_ok_words_still_approve(self):
        for t in ("okkk", "OKKKK", "تمااام", "yesss", "نعمممم"):
            with self.subTest(t=t):
                self.assertTrue(is_yes(t), t)

    def test_bidi_and_control_characters_are_rejected(self):
        for t in ("ok‮", "‮ok", "yes⁦", "ok؜", "ok\x00", "ok\x07", "⁨تمام⁩"):
            with self.subTest(t=repr(t)):
                self.assertFalse(is_yes(t), repr(t))
        self.assertTrue(is_yes("‏ok‎"))                     # RLM / LRM / zero-width are dropped first

    def test_requester_go_ahead_never_uses_approver_only_words(self):
        for t in ("ok", "yes", "تمام", "نعم", "اوكي", "👍", "okay"):
            self.assertTrue(W.parse(t).requester_ok, t)
        for t in ("approve", "approved", "موافق"):
            self.assertFalse(W.parse(t).requester_ok, t)
            self.assertTrue(W.parse(t).approver_ok, t)

    def test_what_counts_as_an_attempt(self):
        for t, nums in (("send it", ()), ("approve 1016", ()), ("GP-1016", ()), ("#1016", ()), ("1016", ["1016"]),
                        ("👍 later", ()), ("موافق الكل", ())):
            self.assertTrue(W.approval_like(t, nums), t)
        for t, nums in (("Wood, 7 logs", ["4"]), ("plate SHARJAH 7 90002", ["4"]), ("good morning", ()),
                        ("the truck left at 4", ["5"])):
            self.assertFalse(W.approval_like(t, nums), t)    # an edit / plate / chat with a number is not one

    def test_rejections_are_unchanged(self):
        r = W.parse("no 1016 wrong plate")
        self.assertEqual((r.kind, r.num, r.reason), ("no", "1016", "wrong plate"))
        r = W.parse("REJECT 5 driver not on the list")
        self.assertEqual((r.kind, r.word, r.num, r.reason), ("no", "reject", "5", "driver not on the list"))
        for t in ("no", "لا", "👎", "cancel", "رفض", "مش موافق", "not ok"):
            self.assertEqual(W.parse(t).kind, "no", t)
        self.assertIsNone(W.parse("لا مشكلة"))
        self.assertEqual(RT.approval_command("no 5"), "NO")


class TestHint(Base):
    HINT = "❓ To send GP-{n}, reply OK (or EDIT to change it)"

    def test_fable_phrases_never_send_a_pass(self):
        n, _ = self.new(0)
        hints = 0
        for i, t in enumerate(FABLE):
            if W.parse(t) is not None:                    # a few start with a no word: rejections, tested above
                continue
            with self.subTest(t=repr(t)):
                c, a = self.send(REQ2, t, 1 + i / 100)
                self.assertEqual(self.state(n), E.AWAIT_PROCEED, repr(t))
                self.assertEqual(c, W.approval_like(t), repr(t))
                self.assertTrue(all(x["text"] == self.HINT.format(n=n) for x in a), (t, a))
                hints += len(a)
        self.assertEqual(hints, 1, "one 'reply OK' line per event, never on every message")
        self.send(REQ2, "ok", 3)
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_hint_in_arabic_for_an_arabic_writer(self):
        n, _ = self.new(0, lang="ar")
        c, a = self.send(REQ2, "تمام ارسل", 1)
        self.assertTrue(c)
        self.assertEqual([x["text"] for x in a], [f"❓ لإرسال GP-{n}، أرسل OK (أو EDIT للتعديل)"])

    def test_unrelated_chat_goes_to_chat(self):
        self.new(0)
        c, a = self.send(REQ2, "how is the weather at the site", 1)
        self.assertFalse(c)
        self.assertEqual(a, [])

    def test_a_new_event_gets_a_new_hint(self):
        n, _ = self.new(0)
        self.assertEqual(len(self.send(REQ2, "send it", 1)[1]), 1)
        self.assertEqual(self.send(REQ2, "send it please", 2)[1], [])
        self.send(REQ2, "ok", 3)                          # -> CM: the CM's own event
        c, a = self.send(CM, f"approve {n} please", 4)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual([x["text"] for x in a], [f"❓ To approve gate pass {n}, reply OK"])
        self.assertEqual(self.send(CM, f"ok send {n}", 5)[1], [], "once per pending request per approver")
        self.send(CM, "OK", 6)
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_arabic_approver_hint_is_formal_and_carries_the_number(self):
        n, _ = self.new(0)
        self.send(REQ2, "ok", 1)
        c, a = self.send(CM, f"موافق على {n}", 2)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual(len(a), 1)
        t = a[0]["text"]
        self.assertIn(f"رقم {n}", t)
        self.assertIn("OK", t)
        self.assertNotIn("يا ", t)
        self.assertNotIn("❓", t)

    def test_send_word_with_nothing_waiting_is_chat(self):
        c, a = self.send(REQ2, "send me the report", 1)
        self.assertFalse(c)
        self.assertEqual(a, [])

    def test_approval_attempt_after_a_no_is_not_the_reason(self):
        n, _ = self.new(0)
        self.send(REQ2, "ok", 1)
        self.send(CM, f"no {n}", 2)                            # asked why
        c, a = self.send(CM, "go", 3)                     # a bare approval word: not the reason
        self.assertEqual(self.state(n), E.AWAIT_CM, "a bare 'go' must not become the rejection reason")
        self.assertIn("OK", a[0]["text"])
        self.send(CM, "موافق", 4)
        self.assertEqual(self.state(n), E.AWAIT_RE)


class TestNoThenAttempt(Base):
    """Fable review of ff54e8a: after 'no' and the why-question, 'send it' was stored as the reason (REJECTED)."""
    def _asked_why(self):
        n, _ = self.new(0)
        self.send(REQ2, "ok", 1)
        self.send(CM, f"no {n}", 2)
        return n

    def test_a_bare_approval_word_after_a_no_is_not_the_reason(self):
        # Fable on 0f95831: inside the why-question only a bare word (the OK form) is not a reason
        n = self._asked_why()
        c, a = self.send(CM, "send", 3)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_CM, "a bare 'send' must not reject the pass")
        self.assertEqual(len(a), 1)
        self.assertIn("OK", a[0]["text"])
        c, a = self.send(CM, "sure!", 4)                  # again: quiet, still not a reason
        self.assertEqual((self.state(n), a), (E.AWAIT_CM, []))
        self.send(CM, "تمااام", 5)
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_a_real_reason_still_rejects(self):
        for reason in ("wrong plate", "ok but the plate is wrong", "GP-{n} wrong driver", "send correct plate",
                       "driver must go to security first", "GP-{n} driver missing", "send it"):
            with self.subTest(reason=reason):
                self.setUp()
                n = self._asked_why()
                self.send(CM, reason.format(n=n), 3)
                self.assertEqual(self.state(n), E.REJECTED, reason)
                self.assertIn(reason.format(n=n).split()[-1], str(self.rec(n)), "the text is kept as the reason")


class TestSeveralPending(Base):
    def test_bare_ok_never_picks_one_of_several_requester_passes(self):
        n1, _ = self.new(0)
        n2, _ = self.new(0)
        c, a = self.send(REQ2, "ok", 1)
        self.assertTrue(c)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_PROCEED, E.AWAIT_PROCEED))
        self.assertEqual([x["text"] for x in a],
                         [f"❓ Several passes waiting: GP-{n1}, GP-{n2}. Reply OK and the pass number, e.g. "
                          f"OK {n1}"])

    def test_bare_ok_never_picks_one_of_several_approver_passes(self):
        n1, _ = self.new(0)
        n2, _ = self.new(0, req="000000000001@s.whatsapp.net", key="req2")
        self.send(REQ2, "ok", 1)
        self.send("000000000001@s.whatsapp.net", "ok", 1)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))
        c, a = self.send(CM, "OK", 2)
        self.assertTrue(c)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))
        self.assertIn(n1, a[0]["text"])
        self.assertIn(n2, a[0]["text"])
        self.assertIn("OK", a[0]["text"])

    def _two_with_cm(self):
        n1, _ = self.new(0)
        n2, _ = self.new(0, req="000000000001@s.whatsapp.net", key="req2")
        self.send(REQ2, "ok", 1)
        self.send("000000000001@s.whatsapp.net", "ok", 1)
        return n1, n2

    def test_ok_with_a_number_approves_only_that_pass(self):
        n1, n2 = self._two_with_cm()
        c, a = self.send(CM, f"ok {n2}", 2)
        self.assertTrue(c)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_RE))
        c, a = self.send(CM, "تمام " + n1.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")), 3)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_RE, E.AWAIT_RE))

    def test_ok_with_a_number_not_pending_gets_the_no_pending_line(self):
        n1, n2 = self._two_with_cm()
        c, a = self.send(CM, "ok 9999", 2)
        self.assertTrue(c)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))
        # the CM is a configured Arabic approver: the formal Arabic form of "No pending gate pass 9999. Reply OK ..."
        self.assertEqual([x["text"] for x in a], ["مهندس سامر، لا يوجد تصريح رقم 9999 بانتظار اعتمادكم. للموافقة يرجى "
                                                  "الرد بكلمة OK على رسالة التصريح."])
        self.send(CM, f"ok {n1}", 3)
        c, a = self.send(CM, f"ok #{n1}", 4)              # signed already: says so, signs nothing else
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_RE, E.AWAIT_CM))
        self.assertEqual(len(a), 1)

    def test_ok_send_with_a_number_does_not_approve(self):
        n1, n2 = self._two_with_cm()
        c, a = self.send(CM, f"ok send {n1}", 2)
        self.assertTrue(c)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))
        self.assertEqual(len(a), 1)
        self.assertIn("OK", a[0]["text"])

    def test_requester_ok_with_a_number_sends_only_that_draft(self):
        n1, _ = self.new(0)
        n2, _ = self.new(0)
        self.send(REQ2, f"ok {n2}", 1)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_PROCEED, E.AWAIT_CM))
        c, a = self.send(REQ2, "ok 9999", 2)
        self.assertTrue(c)
        self.assertEqual(self.state(n1), E.AWAIT_PROCEED)
        self.assertEqual([x["text"] for x in a], ["❓ No pending gate pass 9999. Reply OK to the gate pass message."])

    def test_bare_ok_pick_line_once_per_pending_set(self):
        n1, n2 = self._two_with_cm()
        sent = [self.send(CM, "OK", 2 + i / 10)[1] for i in range(3)]
        self.assertEqual([len(a) for a in sent], [1, 0, 0], "three OKs: one list line, never three")
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))
        self.assertEqual(self.send(CM, "ok send it", 3)[1], [], "the attempt hint shares the same once")
        n3, _ = self.new(4, req="000000000002@s.whatsapp.net", key="req3")
        self.send("000000000002@s.whatsapp.net", "ok", 4)   # a new pass joins: the set changed, one new line
        a = self.send(CM, "OK", 5)[1]
        self.assertEqual(len(a), 1)
        self.assertIn(n3, a[0]["text"])
        self.assertEqual(self.send(CM, "OK", 6)[1], [])
        self.send(CM, f"ok {n2}", 7)
        self.assertEqual(self.state(n2), E.AWAIT_RE)

    def test_a_replayed_bare_ok_gets_no_list_line(self):
        n1, n2 = self._two_with_cm()                     # both asked of the CM at m=1
        c, a = self.send(CM, "OK", 2, ts=self.rec(n1)["sent"]["cm"] - 30)   # history replayed after a reconnect
        self.assertEqual(a, [], "an OK older than the asks gets no list line")
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))
        self.assertEqual(len(self.send(CM, "OK", 3)[1]), 1, "a fresh OK still gets it once")

    def test_a_no_with_a_number_still_targets_that_pass(self):
        n1, _ = self.new(0)
        n2, _ = self.new(0)
        self.send(REQ2, f"no {n2}", 1)
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_PROCEED, E.CANCELLED))


class TestDoubleOkGuard(Base):
    def test_requesters_own_ok_twice_does_not_approve_the_cm_stage(self):
        n, _ = self.new(0, req=CM, key="req1")           # the CM raised the pass themself
        self.send(CM, "ok", 1)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        c, a = self.send(CM, "ok", 1.2)                   # a double tap within 60 s
        self.assertEqual(self.state(n), E.AWAIT_CM)


if __name__ == "__main__":
    unittest.main()
