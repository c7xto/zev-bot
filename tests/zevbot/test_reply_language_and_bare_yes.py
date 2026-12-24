"""Owner's spec 'reply in the sender's language' (an Arabic question never gets an English answer: one regeneration)
and 'a bare ok / yes with nothing waiting is chat, not an approval'. Synthetic data only."""
import unittest

from zevbot import router as RT
from zevbot.approvals import engine as E
from zevbot.responder import reply_language_mismatch, style_card, text_script

from tests.zevbot.helpers import OWNER
from tests.zevbot.test_approvals_sim import Base
from tests.zevbot.test_responder_pilot import ResponderCase, stream_out
from tests.fixtures.approvals_synthetic import CM, REQ2

AR_Q = "وش صار على الكويلسل"
EN_REPLY = "Quillcell submittal: *HVP-TEST-SD-0001* Rev 1, approved (B) on 3 Nov."
AR_REPLY = "تقديم الكويلسل: *HVP-TEST-SD-0001* Rev 1، معتمد (B) بتاريخ 3 نوفمبر."


def card(reply, question=AR_Q):
    """The responder lays free-form model text out as a house-style card (19 Nov); the words stay the model's."""
    return style_card(reply, question, 1000)


class SeqRunner:
    """Returns the given results in order (the last one repeats); records every call."""

    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, cmd, env, timeout, stdin_text=None):
        self.calls.append({"cmd": cmd, "stdin": stdin_text})
        return self.results[min(len(self.calls), len(self.results)) - 1]


class TestScript(unittest.TestCase):
    def test_question_script(self):
        self.assertEqual(text_script(AR_Q), "ar")
        self.assertEqual(text_script("status of HVP-TEST-SD-0001"), "en")
        self.assertEqual(text_script("حالة HVP-TEST-SD-0001 rev 2"), "ar")   # refs are not English words
        self.assertEqual(text_script("👍 12"), "none")

    def test_mismatch(self):
        self.assertEqual(reply_language_mismatch(AR_Q, EN_REPLY), "ar")
        self.assertIsNone(reply_language_mismatch(AR_Q, AR_REPLY))
        self.assertIsNone(reply_language_mismatch(AR_Q, "*HVP-TEST-SD-0001* B 03-11"))   # nothing to judge
        self.assertIsNone(reply_language_mismatch("status?", EN_REPLY))
        self.assertEqual(reply_language_mismatch("status of quillcell?", AR_REPLY), "en")
        self.assertIsNone(reply_language_mismatch("شو status of quillcell", EN_REPLY + " تمام"))  # mixed question


class TestArabicAnswer(ResponderCase):
    def test_english_reply_to_arabic_question_is_regenerated_once_in_arabic(self):
        runner = SeqRunner((0, stream_out(EN_REPLY)), (0, stream_out(AR_REPLY)))
        r = self.responder(runner)
        ans = r.answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(AR_REPLY)))
        self.assertEqual(len(runner.calls), 2)
        second = runner.calls[1]["stdin"]
        self.assertIn("in Arabic", second)
        self.assertIn("<draft>", second)
        self.assertIn(EN_REPLY, second)                     # same facts: the draft is data for the rewrite
        self.assertNotIn("<draft>", runner.calls[0]["stdin"])
        hist = r.history.load(OWNER)
        self.assertEqual([h.get("assistant") or h.get("reply") for h in hist][-1:], [card(AR_REPLY)])

    def test_never_more_than_one_retry_and_the_first_answer_is_kept(self):
        runner = SeqRunner((0, stream_out(EN_REPLY)), (0, stream_out("Still English, sorry.")))
        ans = self.responder(runner).answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(EN_REPLY)))
        self.assertEqual(len(runner.calls), 2)

    def test_failed_retry_keeps_the_first_answer(self):
        runner = SeqRunner((0, stream_out(EN_REPLY)), None)          # the second call times out
        ans = self.responder(runner).answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(EN_REPLY)))

    def test_matching_language_is_one_call(self):
        for q, a in ((AR_Q, AR_REPLY), ("any news on quillcell?", EN_REPLY)):
            runner = SeqRunner((0, stream_out(a)))
            self.assertEqual(self.responder(runner).answer(OWNER, q).reply, card(a, q))
            self.assertEqual(len(runner.calls), 1, q)

    def test_paid_auth_on_the_retry_is_refused(self):
        runner = SeqRunner((0, stream_out(EN_REPLY)), (0, stream_out(AR_REPLY, key_source="ANTHROPIC_API_KEY")))
        self.assertEqual(self.responder(runner).answer(OWNER, AR_Q).status, "paid_auth_detected")


class TestRetryInsideTheJobBudget(ResponderCase):
    """Fable re-review (MEDIUM): the language retry got a whole second timeout while the pilot waits for one (plus
    its grace), so a slow first call + the retry became job_timeout and the valid first reply was lost."""

    def _runner(self, *steps):
        calls = []

        def run(cmd, env, timeout, stdin_text=None):
            secs, out = steps[min(len(calls), len(steps) - 1)]
            calls.append(timeout)
            self.clock.t += secs
            return out
        return run, calls

    def test_retry_gets_only_what_is_left(self):
        run, calls = self._runner((60, (0, stream_out(EN_REPLY))), (5, (0, stream_out(AR_REPLY))))
        r = self.responder(run, claude_timeout_s=90)
        ans = r.answer(OWNER, AR_Q)
        self.assertEqual(ans.reply, card(AR_REPLY))
        self.assertEqual(calls[0], 90)
        self.assertLessEqual(calls[1], 30)

    def test_no_time_left_keeps_the_first_reply_without_a_retry(self):
        run, calls = self._runner((85, (0, stream_out(EN_REPLY))), (5, (0, stream_out(AR_REPLY))))
        ans = self.responder(run, claude_timeout_s=90).answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(EN_REPLY)))
        self.assertEqual(len(calls), 1)


class TestBareYesRouting(unittest.TestCase):
    def setUp(self):
        self.r = RT.Router({})

    def test_bare_ok_with_nothing_waiting_is_chat(self):
        for t in ("ok", "yes", "Yes", "👍", "تمام"):
            r = self.r.route(t, "", "owner", pending_approval=False)
            self.assertEqual((r.intent, r.rule), (RT.CHAT, "yes_nothing_waiting"), t)

    def test_still_an_approval_when_something_waits_or_a_number_is_given(self):
        self.assertEqual(self.r.route("ok", "", "owner").intent, RT.APPROVAL_COMMAND)        # unknown: engine decides
        self.assertEqual(self.r.route("yes 1001", "", "owner", pending_approval=True).intent, RT.APPROVAL_COMMAND)
        self.assertEqual(self.r.route("ok", "", "owner", open_request=True, pending_approval=False).intent,
                         RT.APPROVAL_COMMAND)                                                 # the open request's ok
        self.assertEqual(self.r.route("no", "", "owner", pending_approval=False).intent, RT.APPROVAL_COMMAND)

    def test_bench_adapter_uses_the_context(self):
        self.assertEqual(self.r.classify_message("yes", context={})["intent"], RT.CHAT)
        self.assertEqual(self.r.classify_message("yes", context={"pending_approval": True})["intent"],
                         RT.APPROVAL_COMMAND)


class TestBareYesEngine(Base):
    def _signed(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2)
        return n

    def test_late_ok_from_someone_who_chats_is_not_consumed(self):
        self._signed()
        consumed, acts = self.send(CM, "ok", 30, role="site")     # an approver who also chats with the bot
        self.assertFalse(consumed)
        self.assertEqual(acts, [])

    def test_late_ok_from_a_pure_approver_still_gets_already_signed(self):
        n = self._signed()
        consumed, acts = self.send(CM, "ok", 30)
        self.assertTrue(consumed)
        self.assertIn(n, acts[0]["text"])
        self.assertEqual(self.state(n), E.AWAIT_RE)


class TestDCQueryFromThisMessage(unittest.TestCase):
    """Live report on 4e4b38f: an Arabic quillcell question after a shop-drawing question was searched as
    'Quillcell SD' (a word from the earlier turn). The prompt tells the model to build the query from this message."""

    def test_rule_is_in_the_dc_prompt(self):
        from zevbot.responder import build_prompt
        p = build_prompt("admin", AR_Q, [{"user": "status of the lighting shop drawing", "assistant": "..."}], 600)
        self.assertIn("Build the dc_lookup query from THIS message only", p)
        self.assertIn("never carry a word from an earlier turn", p)

    def test_rule_is_not_given_without_dc_rights(self):
        from zevbot.responder import build_prompt
        self.assertNotIn("dc_lookup query from THIS message", build_prompt("viewer", "hi", [], 600))
