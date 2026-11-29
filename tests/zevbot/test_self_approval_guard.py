"""Separation of duties (live report on 4e4b38f): the requester who also holds the CM / RE role sent YES, got
'sent to the CM', sent a second YES 12 s later and that was taken as the CM approval of their own pass. A YES from
the requester counts at the next stage only when it is clearly aimed at it: 'CM YES' / 'approve <n>', or more than
60 s after that stage was asked. And an owner who overrides their own pass gets one line, not two.
Synthetic data only."""
import unittest

from zevbot import router as RT
from zevbot.approvals import engine as E
from zevbot.approvals import words as W

from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import CM, RE, REQ, REQ2, at


HELD = ("ℹ️ Your APPROVE for GP-{n} came within a minute of your CM approval, so it wasn't counted. "
        "Send APPROVE again to sign as RE.")
HELD_AR = ("ℹ️ موافقتك على GP-{n} وصلت خلال دقيقة من موافقتك كمدير المشروع، فلم تُحتسب. "
           "أرسل APPROVE (أو موافق) مرة أخرى للتوقيع كمهندس مقيم.")


def s(sec):
    """minutes for Base.send from seconds after minute 1 (the requester's first YES)"""
    return 1 + sec / 60


class OwnerRequesterIsCM(Base):
    env_over = {"cm_jid": REQ}          # REQ is an owner (fixture) and now also the CM

    def _sent(self):
        n, _ = self.new(0, req=REQ)
        c, a = self.send(REQ, "YES", 1)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        return n

    def test_second_yes_within_a_minute_is_not_the_cm_approval(self):
        n = self._sent()
        c, a = self.send(REQ, "YES", s(12))
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertFalse(self.rec(n)["approved"].get("cm"))
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0]["to"], REQ)
        self.assertEqual(a[0]["text"], f"ℹ️ GP-{n} is already with the CM")
        self.assertIn("self_approval_held", [e["event"] for e in self.e.store.events(n)])

    def test_bare_ok_within_a_minute_is_held_too(self):
        n = self._sent()
        self.send(REQ, "ok", s(20))
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_yes_after_a_minute_is_the_cm_approval(self):
        n = self._sent()
        self.send(REQ, "YES", s(61))
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_approve_with_the_number_is_aimed(self):
        n = self._sent()
        self.send(REQ, "approve", s(12))
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_bare_approve_is_aimed(self):
        """'APPROVE' is an approver-only word: it never repeats the requester's YES (owner's test-mode phone flow)"""
        n = self._sent()
        self.send(REQ, "APPROVE", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_role_prefix_is_not_an_ok(self):
        """'CM YES' aims were removed with the one-word OK rule (2026-11-13): a bare APPROVE is the aimed form."""
        for text in ("CM YES", "cm yes", "yes cm", "CM approve", "CM: YES"):
            with self.subTest(text=text):
                n = self._sent()
                self.send(REQ, text, s(12))
                self.assertEqual(self.state(n), E.AWAIT_CM, text)

    def test_re_yes_is_not_aimed_at_the_cm_stage(self):
        n = self._sent()
        c, a = self.send(REQ, "RE YES", s(12))
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_another_cm_is_not_affected(self):
        n = self._sent()
        self.send(CM, "yes", s(5))                  # the other CM id: not the requester, signs at once
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_override_of_own_pass_is_one_cleared_line(self):
        n, _ = self.new(0, req=REQ, meta={"plate": "X", "expired": ["vehicle_registration"]})
        self.send(REQ, "yes", 1)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        c, a = self.send(REQ, f"OVERRIDE {n}", 2)
        self.assertTrue(self.rec(n)["override"])
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0]["to"], REQ)
        self.assertEqual(a[0]["text"], f"✅ GP-{n}: owner allowed it. Reply YES to send it.")
        self.send(REQ, "yes", 3)
        self.assertEqual(self.state(n), E.AWAIT_CM)


class FableReReview(Base):
    """Fable re-review of b3060c0 (MEDIUM): an aimed parse that finds no approver stage hid the requester's own
    go-ahead; a message stamped ahead of the clock skipped the 60 s window."""
    env_over = {"cm_jid": REQ}

    def test_send_cm_while_waiting_for_the_go_ahead_gets_the_reply_ok_line(self):
        for text in ("send cm", "go cm", "proceed, cm", "yes cm"):
            with self.subTest(text=text):
                self.setUp()                                   # one pass only, as in the report
                n, _ = self.new(0, req=REQ)
                c, a = self.send(REQ, text, 1)
                self.assertTrue(c, text)
                self.assertEqual(self.state(n), E.AWAIT_PROCEED, text)
                self.assertEqual([x["text"] for x in a], [f"❓ To send GP-{n}, reply OK (or EDIT to change it)"])
                self.send(REQ, "yes", 1.5)
                self.assertEqual(self.state(n), E.AWAIT_CM, text)

    def test_send_cm_with_an_older_pass_at_the_cm_stage_sends_the_new_one(self):
        old, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)                               # the older pass is with the CM (asked 0 s ago)
        n, _ = self.new(1, req=REQ)
        self.send(REQ, "yes", s(10))                           # the older one is held (their own, 10 s)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual(self.state(old), E.AWAIT_CM)

    def test_a_timestamp_ahead_of_the_clock_does_not_skip_the_window(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        c, a = self.send(REQ, "YES", s(5), ts=at(s(5)) + 90)      # phone clock 90 s fast
        self.assertEqual(self.state(n), E.AWAIT_CM)


class OwnerRequesterIsRE(Base):
    env_over = {"re_jid": REQ}

    def test_yes_right_after_the_cm_signed_is_not_the_re_approval(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(CM, "approve", 2)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(REQ, "yes", 2 + 10 / 60)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual(a[0]["text"], f"ℹ️ GP-{n} is already with the RE")
        self.send(REQ, "APPROVE", 2 + 20 / 60)                 # an approver-only word is aimed
        self.assertEqual(self.state(n), E.DONE)


class OwnerRequesterIsCMAndRE(Base):
    """The double-tap guard switched ON (approvals.self_approval_window_s 60): the old behaviour, never silent."""
    env_over = {"cm_jid": REQ, "re_jid": REQ, "self_approval_window_s": 60}

    def test_double_tapped_approve_does_not_sign_both_stages(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(REQ, "APPROVE", s(8))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([x["text"] for x in a], [HELD.format(n=n)])     # what happened and what to do
        self.send(REQ, "APPROVE", s(70))                        # 60 s after their CM signature
        self.assertEqual(self.state(n), E.DONE)

    def test_a_repeat_inside_the_minute_is_answered_again(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        c, a = self.send(REQ, "APPROVE", s(8))
        self.assertEqual([x["text"] for x in a], [HELD.format(n=n)])
        c, a = self.send(REQ, "APPROVE", s(15))                 # still inside the minute: held, and told again
        self.assertTrue(c)
        self.assertEqual([x["text"] for x in a], [HELD.format(n=n)])     # never a silent drop
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(REQ, "APPROVE", s(66))                 # after the minute: signs as RE
        self.assertEqual(self.state(n), E.DONE)

    def test_arabic(self):
        n, _ = self.new(0, req=REQ, lang="ar")
        self.send(REQ, "نعم", 1)
        self.send(REQ, "موافق", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(REQ, "موافق", s(9))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([x["text"] for x in a], [HELD_AR.format(n=n)])

    def test_no_message_time_keeps_the_already_line(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        for m in (300, 301):                  # hours later, delivered without a message time (link.py passes None)
            c, a = self.e.handle(REQ, "APPROVE", f"nt{m}", None, now=at(m))
            self.assertEqual(self.state(n), E.AWAIT_RE)
            texts = [x["text"] for x in a]    # (a due reminder may ride along)
            self.assertIn(f"ℹ️ GP-{n} is already with the RE", texts, m)
            self.assertFalse(any("within a minute" in t for t in texts), m)

    def test_a_plain_yes_held_at_the_re_stage_keeps_the_already_line(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        c, a = self.send(REQ, "yes", s(9))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([x["text"] for x in a], [f"ℹ️ GP-{n} is already with the RE"])


    def test_approve_with_the_number_twice_does_not_sign_both_stages(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(REQ, "approve", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.send(REQ, "approve", s(7))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.send(REQ, "approve", s(70))
        self.assertEqual(self.state(n), E.DONE)


class StaffPassOwnerIsCMAndRE(Base):
    """Staff raise the pass, one person holds both the CM and RE stages, the guard ON (60 s): a double tap never signs
    both, and every held tap is answered."""
    env_over = {"cm_jid": REQ, "re_jid": REQ, "self_approval_window_s": 60}

    def _at_cm_signed(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.send(REQ, "APPROVE", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        return n

    def test_two_approves_3_s_apart_are_held_with_the_line(self):
        n = self._at_cm_signed()
        c, a = self.send(REQ, "APPROVE", s(8))
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([(x["to"], x["text"]) for x in a], [(REQ, HELD.format(n=n))])   # to the approver
        c, a = self.send(REQ, "APPROVE", s(12))                 # a repeat inside the minute: held, told again
        self.assertTrue(c)
        self.assertEqual([(x["to"], x["text"]) for x in a], [(REQ, HELD.format(n=n))])
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.send(REQ, "APPROVE", s(70))                        # after 60 s: signs as RE
        self.assertEqual(self.state(n), E.DONE)

    def test_any_ok_word_and_the_number_are_held_too(self):
        n = self._at_cm_signed()
        for i, t in enumerate(("ok", f"approve {n}", "yes")):
            self.send(REQ, t, s(8 + i))
            self.assertEqual(self.state(n), E.AWAIT_RE, t)

    def test_no_message_time_never_signs_and_gets_no_double_tap_line(self):
        n = self._at_cm_signed()
        c, a = self.e.handle(REQ, "APPROVE", "nt1", None, now=at(s(9)))   # (an undated message never signs: _old)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertFalse(any("within a minute" in x["text"] for x in a))
        self.assertNotIn("double_tap", self.e.store.get(n).get("hinted") or {})


class DoubleTapGuardOffByDefault(Base):
    """approvals.self_approval_window_s defaults to 0 (owner, 20 Nov: 'why is it not responding'): one person who is
    CM and RE signs RE with the APPROVE right after their CM signature, and never gets the double-tap line."""
    env_over = {"cm_jid": REQ, "re_jid": REQ}

    def test_the_default_is_off(self):
        self.assertEqual(self.e.double_tap_s, 0)

    def test_staff_pass_cm_then_immediate_approve_signs_cm_and_re(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(REQ, "APPROVE", s(8))
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.DONE)
        self.assertTrue(self.rec(n)["approved"].get("cm") and self.rec(n)["approved"].get("re"))
        self.assertFalse(any("within a minute" in x["text"] for x in a))
        self.assertNotIn("double_tap_held", [e["event"] for e in self.e.store.events(n)])

    def test_staff_pass_a_plain_ok_right_after_signs_re_too(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        self.send(REQ, "ok", s(7))
        self.assertEqual(self.state(n), E.DONE)

    def test_own_pass_cm_then_immediate_approve_signs_re(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(REQ, "APPROVE", s(8))
        self.assertEqual(self.state(n), E.DONE)
        self.assertFalse(any("within a minute" in x["text"] for x in a))

    def test_arabic_own_pass(self):
        n, _ = self.new(0, req=REQ, lang="ar")
        self.send(REQ, "نعم", 1)
        self.send(REQ, "موافق", s(5))
        self.send(REQ, "موافق", s(9))
        self.assertEqual(self.state(n), E.DONE)

    def test_separation_of_duties_is_kept_a_quick_plain_yes_is_not_the_cm_approval(self):
        n, _ = self.new(0, req=REQ)
        self.send(REQ, "YES", 1)
        c, a = self.send(REQ, "YES", s(12))                     # the requester's own go-ahead repeated
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual([x["text"] for x in a], [f"ℹ️ GP-{n} is already with the CM"])

    def test_a_bad_value_is_off(self):
        from zevbot.approvals.settings import settings
        for v in ("x", None, -5):
            self.assertEqual(settings({"approvals": {"self_approval_window_s": v}})["self_approval_window_s"], 0, v)
        self.assertEqual(settings({"approvals": {"self_approval_window_s": "60"}})["self_approval_window_s"], 60)


class TapWrittenBeforeTheREAsk(Base):
    """Opus review of a0d9297: the second APPROVE is written after the CM signature but before the RE stage was
    asked (rec.sent.re is when the first tap was PROCESSED, now > msg_ts). Guard off: it is the RE signature."""
    env_over = {"cm_jid": REQ, "re_jid": REQ}

    def race(self, req):
        n, _ = self.new(0, req=req)
        self.send(req, "YES", 1)
        t0 = at(2)
        self.e.handle(REQ, "APPROVE", f"a1{req}", t0, now=t0 + 2)          # CM signs at t0, processed at t0 + 2
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.e.handle(REQ, "APPROVE", f"a2{req}", t0 + 1, now=t0 + 2.5)   # written before sent.re
        return n, c, a

    def test_own_pass_counts_as_re(self):
        n, c, a = self.race(REQ)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.DONE)
        self.assertTrue(a)
        self.assertNotIn("ignored_old_message", [e["event"] for e in self.e.store.events(n)])

    def test_staff_pass_counts_as_re(self):
        n, c, a = self.race(REQ2)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.DONE)
        self.assertTrue(self.rec(n)["approved"]["re"])
        self.assertEqual(self.rec(n)["approved"]["cm"]["by"], REQ)

    def test_a_tap_written_before_the_cm_signature_is_not_the_re_signature(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        t0 = at(2)
        self.e.handle(REQ, "APPROVE", "b1", t0, now=t0 + 2)
        c, a = self.e.handle(REQ, "APPROVE", "b2", t0 - 1, now=t0 + 3)      # older than the CM signature itself
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual(len(a), 1)                                         # but never silent
        self.assertIn("written before", a[0]["text"])


class TapWrittenBeforeTheREAskGuardOn(TapWrittenBeforeTheREAsk):
    """The same race with the guard ON (60 s): held, with the line, never silent."""
    env_over = {"cm_jid": REQ, "re_jid": REQ, "self_approval_window_s": 60}

    def test_own_pass_counts_as_re(self):
        n, c, a = self.race(REQ)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([x["text"] for x in a], [HELD.format(n=n)])

    def test_staff_pass_counts_as_re(self):
        n, c, a = self.race(REQ2)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([x["text"] for x in a], [HELD.format(n=n)])


    def test_a_tap_written_before_the_cm_signature_is_not_the_re_signature(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        t0 = at(2)
        self.e.handle(REQ, "APPROVE", "b1", t0, now=t0 + 2)
        c, a = self.e.handle(REQ, "APPROVE", "b2", t0 - 1, now=t0 + 3)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([x["text"] for x in a], [HELD.format(n=n)])     # inside the window: the held line


class OldMessagesToASeparateApprover(Base):
    def test_an_re_reply_written_before_the_ask_gets_a_line(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(CM, "APPROVE", 2)
        c, a = self.send(RE, "APPROVE", 3, ts=at(1.5))
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual([(x["to"], "written before" in x["text"] or "قبل" in x["text"]) for x in a], [(RE, True)])

    def test_an_undated_reply_asks_to_send_again(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        c, a = self.e.handle(CM, "APPROVE", "u1", None, now=at(2))
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual([x["to"] for x in a], [CM])

    def test_the_same_message_id_again_is_a_true_duplicate(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(CM, "APPROVE", 2, ts=at(0.5), mid="dup1")
        c, a = self.send(CM, "APPROVE", 3, ts=at(0.5), mid="dup1")
        self.assertEqual(a, [])


class HeldTextUsesTheWindow(Base):
    env_over = {"cm_jid": REQ, "re_jid": REQ, "self_approval_window_s": 30}

    def test_thirty_seconds(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(REQ, "APPROVE", s(5))
        c, a = self.send(REQ, "APPROVE", s(8))
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertIn("within 30 seconds of your CM approval", a[0]["text"])
        self.send(REQ, "APPROVE", s(40))                                    # outside 30 s: signs as RE
        self.assertEqual(self.state(n), E.DONE)

    def test_arabic(self):
        n, _ = self.new(0, req=REQ, lang="ar")
        self.send(REQ, "نعم", 1)
        self.send(REQ, "موافق", s(5))
        c, a = self.send(REQ, "موافق", s(9))
        self.assertIn("خلال 30 ثانية", a[0]["text"])

    def test_window_words(self):
        from zevbot.approvals import texts as TX
        self.assertEqual([TX.window(x) for x in (60, 30, 120)], ["a minute", "30 seconds", "2 minutes"])
        self.assertEqual([TX.window(x, "ar") for x in (60, 30, 120)], ["دقيقة", "30 ثانية", "2 دقائق"])


class SeparateCMAndRE(Base):
    def test_re_signs_3_s_after_the_cm(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(CM, "APPROVE", s(5))
        self.send(RE, "APPROVE", s(8))
        self.assertEqual(self.state(n), E.DONE)


class PureRequester(Base):
    def test_duplicate_yes_gets_the_already_note(self):
        n, _ = self.new(0)
        self.send(REQ2, "YES", 1)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        c, a = self.send(REQ2, "YES", s(12))
        self.assertTrue(c)
        self.assertEqual([x["text"] for x in a], [f"ℹ️ GP-{n} is already with the CM"])
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_yes_long_after_is_chat(self):
        self.new(0)
        self.send(REQ2, "YES", 1)
        c, a = self.send(REQ2, "YES", 5)             # nothing waiting on them: chat (batch 2)
        self.assertFalse(c)
        self.assertEqual(a, [])

    def test_owner_override_for_someone_else_is_unchanged(self):
        n, _ = self.new(0, meta={"plate": "X", "expired": ["vehicle_registration"]})
        self.send(REQ2, "yes", 1)
        c, a = self.send(REQ, f"OVERRIDE {n}", 2)
        self.assertEqual(sorted(x["to"] for x in a), sorted([REQ, REQ2]))
        self.assertTrue(any("override recorded" in x["text"] for x in a if x["to"] == REQ))


class AimedWords(unittest.TestCase):
    def test_role_aims_are_gone(self):
        self.assertFalse(hasattr(W, "role_aim"))
        for t in ("CM YES", "yes RE", "CM: approve 1016"):
            self.assertIsNone(RT.approval_command(t), t)
        self.assertIsNone(RT.approval_command("CM is on site today"))   # role word, no reply after it


if __name__ == "__main__":
    unittest.main()


class NoSilentOldMessages(Base):
    """The last silent paths (owner: no silence): an old message while a reject reason is awaited, and an old
    requester message, each get one line; the same message id again stays a quiet true duplicate."""

    def test_old_requester_message_gets_a_line(self):
        n, _ = self.new(10)
        c, a = self.send(REQ2, "yes", 11, ts=at(5), mid="r-old")          # written before the draft was ready
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.assertEqual([(x["to"], x["text"]) for x in a],
                         [(REQ2, f"ℹ️ That message was sent before GP-{n} was ready. "
                                 "Reply now if you still want to act on it.")])
        c, a = self.send(REQ2, "yes", 12, ts=at(5), mid="r-old")          # the same message id: quiet
        self.assertEqual(a, [])
        self.send(REQ2, "yes", 13)                                         # a real YES still sends it
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_undated_requester_message_asks_again(self):
        n, _ = self.new(10)
        c, a = self.e.handle(REQ2, "yes", "r-nt", None, now=at(11))
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.assertEqual([x["text"] for x in a], [f"❓ Send your reply for GP-{n} again"])

    def test_arabic_requester_line(self):
        n, _ = self.new(10, lang="ar")
        c, a = self.send(REQ2, "نعم", 11, ts=at(5))
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.assertIn("أُرسلت قبل تجهيز", a[0]["text"])

    def test_an_old_no_gets_the_same_neutral_line_and_cancels_nothing(self):
        n, _ = self.new(10)
        c, a = self.send(REQ2, "no", 11, ts=at(5))
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.assertEqual([x["text"] for x in a],
                         [f"ℹ️ That message was sent before GP-{n} was ready. Reply now if you still want to act on it."])
        self.assertNotIn("OK", a[0]["text"])

    def test_old_message_while_the_reason_is_awaited_gets_a_line(self):
        n, _ = self.new(0, req=REQ2)
        self.send(REQ2, "YES", 1)
        self.send(CM, "no", 2)
        self.assertEqual(self.rec(n)["awaiting_reason"], "cm")
        c, a = self.send(CM, "wrong plate", 3, ts=at(0.5), mid="why-old")   # written before the CM was asked
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual(self.rec(n)["awaiting_reason"], "cm")
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0]["to"], CM)
        self.assertIn(f"GP-{n}", a[0]["text"])
        c, a = self.send(CM, "wrong plate", 4, ts=at(0.5), mid="why-old")   # the same message id: quiet
        self.assertEqual(a, [])
        self.send(CM, "wrong plate", 5)                                     # the real reason rejects
        self.assertEqual(self.state(n), E.REJECTED)
