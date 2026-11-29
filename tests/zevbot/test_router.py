"""Intent router: code rules first, open request joins, cheap classification only when ambiguous, one-line
question on low confidence, every decision logged (schema in docs/ROUTER.md). Synthetic data only."""
from __future__ import annotations

import unittest

from zevbot import router as RT
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.gp_texts import MATERIAL, MODE, PHOTOS


class TestRules(unittest.TestCase):
    def setUp(self):
        self.r = RT.Router({}, classify=None)

    def intent(self, text, media="", role="owner", open_request=False):
        return self.r.route(text, media, role, open_request=open_request).intent

    def test_approval_words(self):
        for t in ("YES", "NO", "no 12", "APPROVE", "REJECT 4 wrong truck", "OVERRIDE 4",
                  "STATUS", "status 4", "EDIT", "edit 4", "ok", "👍", "نعم", "موافق", "الغاء", "تعديل"):
            self.assertEqual(self.intent(t), RT.APPROVAL_COMMAND, t)
        for t in ("yes 4", "approve 4"):                         # an OK word + one pass number
            self.assertEqual(RT.approval_command(t), "YES", t)
        for t in ("approve all", "yes send 4"):                  # one-word OK rule: not an approval word
            self.assertIsNone(RT.approval_command(t), t)
        self.assertEqual(RT.approval_command("EDIT 4"), "EDIT")
        self.assertEqual(RT.approval_command("status"), "STATUS")
        self.assertEqual(RT.approval_command("OVERRIDE 4"), "OVERRIDE")

    def test_photos_and_pdfs_from_gatepass_roles(self):
        self.assertEqual(self.intent("", "image"), RT.GATEPASS)
        self.assertEqual(self.intent("", "document", role="site"), RT.GATEPASS)
        self.assertEqual(self.intent("", "image", role="director"), RT.CHAT, "no gatepass_prepare: the model")
        self.assertEqual(self.intent("", "audio"), RT.CHAT)

    def test_gate_pass_words_and_plates(self):
        for t in ("gate pass for wood", "Exit pass please", "need a gatepass", "DUBAI-1234 wood 5 logs",
                  "تصريح خروج", "بوابة خشب", "دبي 4533 خشب"):
            self.assertEqual(self.intent(t), RT.GATEPASS, t)
        self.assertEqual(self.intent("gate pass for wood", role="dc"), RT.CHAT, "dc has no gate pass rights")

    def test_submittal_patterns(self):
        for t in ("is quillcell submitted?", "status of the quillcell submittal", "any update on MIR-012",
                  "WIR 45 approved?", "has the lighting been approved", "هل تم تقديم الكويلسيل؟"):
            self.assertEqual(self.intent(t), RT.DC_LOOKUP, t)

    def test_open_request_joins_unless_clearly_other(self):
        self.assertEqual(self.intent("Wood, 5 logs", open_request=True), RT.GATEPASS)
        self.assertEqual(self.intent("خشب 5 قطع", open_request=True), RT.GATEPASS)
        self.assertEqual(self.intent("is quillcell submitted?", open_request=True), RT.DC_LOOKUP)
        self.assertEqual(self.intent("thanks", open_request=True), RT.CHAT)

    def test_ambiguous_without_model_asks(self):
        r = self.r.route("Wood, 5 logs", "", "owner")
        self.assertEqual((r.intent, r.method, r.rule), (RT.ASK, "model_low", "classify_failed"))
        r = self.r.route("Wood, 5 logs", "", "site")
        self.assertEqual(r.intent, RT.CHAT, "site has no DC rights: never asked about submittals")

    def test_classification_and_confidence(self):
        r = RT.Router({}, classify=lambda p: {"intent": "GATEPASS", "confidence": 0.9}).route("Wood, 5 logs", "", "owner")
        self.assertEqual((r.intent, r.method, r.confidence), (RT.GATEPASS, "model", 0.9))
        r = RT.Router({}, classify=lambda p: {"intent": "DC_LOOKUP", "confidence": 0.3}).route("geo", "", "owner")
        self.assertEqual(r.intent, RT.ASK)
        r = RT.Router({}, classify=lambda p: {"intent": "rm -rf", "confidence": 1}).route("x y", "", "owner")
        self.assertEqual(r.intent, RT.ASK, "anything but the three intents is ignored")

    def test_answers_to_the_question(self):
        self.assertEqual(self.r.route("🚚", pending_ask="Wood").intent, RT.GATEPASS)
        self.assertEqual(self.r.route("gate pass", pending_ask="Wood").method, "answer")
        self.assertEqual(self.r.route("📑", pending_ask="Wood").intent, RT.DC_LOOKUP)
        self.assertEqual(self.r.route("submittal", pending_ask="Wood").intent, RT.DC_LOOKUP)

    def test_bench_adapter(self):
        self.assertEqual(RT.classify("", [{"kind": "image", "name": "a.jpg"}], {})["intent"], RT.GATEPASS)
        self.assertEqual(RT.classify("is quillcell submitted?")["intent"], RT.DC_LOOKUP)
        self.assertEqual(RT.classify("Wood, 5 logs", [], {"open_gatepass": True})["method"], "open_request")
        self.assertEqual(RT.classify("Wood, 5 logs")["method"], "ask")
        self.assertEqual(RT.classify("APPROVE", [], {"pending_approval": True})["intent"], RT.APPROVAL_COMMAND)
        self.assertEqual(RT.classify("APPROVE 4", [], {"pending_approval": True})["intent"], RT.APPROVAL_COMMAND)

    def test_model_never_gets_gatepass_prepare(self):
        from zevbot.responder import tools_for_role
        for role in ("owner", "site", "admin"):
            names = [t.rsplit("__", 1)[-1] for t in tools_for_role(role)]
            self.assertNotIn("gatepass_prepare", names, role)
        self.assertIn("dc_lookup", [t.rsplit("__", 1)[-1] for t in tools_for_role("owner")])

    def test_language(self):
        self.assertEqual(RT.lang_of("خشب"), "ar")
        self.assertEqual(RT.lang_of("wood"), "en")
        self.assertEqual(RT.lang_of("5", "ar"), "ar")


class TestJsonCall(unittest.TestCase):
    """zevbot.llm.JsonCall: subscription only, no tools, strict JSON; a paid auth source latches everything off."""

    def setUp(self):
        from zevbot.responder import PAID_LATCH
        PAID_LATCH.clear()
        self.addCleanup(PAID_LATCH.clear)

    def stream(self, key_source, result):
        import json as _json
        return "\n".join([_json.dumps({"type": "system", "subtype": "init", "apiKeySource": key_source}),
                          _json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": result})])

    def call(self, key_source, result):
        from zevbot.llm import JsonCall
        seen = {}

        def runner(cmd, env, timeout, stdin):
            seen.update(cmd=cmd, env=env, stdin=stdin)
            return 0, self.stream(key_source, result)

        j = JsonCall({}, runner=runner, claude_path="claude",
                     auth_check=lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"})
        return j("classify this"), seen

    def test_strict_json_from_subscription(self):
        out, seen = self.call("none", 'Sure: {"intent": "GATEPASS", "confidence": 0.8}')
        self.assertEqual(out, {"intent": "GATEPASS", "confidence": 0.8})
        self.assertIn("--tools", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("--tools") + 1], "")
        self.assertNotIn("ANTHROPIC_API_KEY", seen["env"])
        self.assertEqual(seen["stdin"], "classify this", "the prompt goes on stdin, never argv")

    def test_paid_source_latches(self):
        from zevbot.responder import PAID_LATCH
        out, _ = self.call("ANTHROPIC_API_KEY", '{"intent": "CHAT", "confidence": 1}')
        self.assertIsNone(out)
        self.assertTrue(PAID_LATCH.is_set())

    def test_no_json_is_none(self):
        out, _ = self.call("none", "I think it is a gate pass")
        self.assertIsNone(out)


class TestRouterInPilot(FlowCase):
    def test_submittal_question_during_open_request_is_answered_and_request_stays_open(self):
        self.photo()
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("is quillcell submitted?")
        self.assertEqual(self.model.calls, [(OWNER, "is quillcell submitted?")])
        self.assertEqual(self.texts()[-1], "Synthetic answer.")
        self.assertIsNotNone(self.p.flow.open_request(self.model.sender_key(OWNER)), "request still open")
        self.say("Wood, 5 logs")
        self.assertEqual([f for f, _ in self.transcript() if f], ["TEST-4.pdf"])
        self.assertEqual(len(self.model.calls), 1)

    def test_arabic_submittal_question_during_open_request(self):
        self.photo()
        self.say("هل تم تقديم الكويلسيل؟")
        self.assertEqual(len(self.model.calls), 1)
        self.say("خشب 5 قطع")
        self.assertEqual([f for f, _ in self.transcript() if f], ["TEST-4.pdf"])

    def test_ambiguous_text_classified_by_the_cheap_model(self):
        self.auto_mode = False                         # a gate pass starts only with /gp
        self.llm.answer = {"intent": "GATEPASS", "confidence": 0.92}
        self.say("Wood, 5 logs")
        self.settle()
        self.assertEqual(len(self.llm.prompts), 1)
        self.assertEqual(self.model.calls, [(OWNER, "Wood, 5 logs")], "outside the mode it is not a gate pass")
        self.assertEqual(self.p.flow.open_request(self.model.sender_key(OWNER)), None)

    def test_low_confidence_asks_one_line_and_the_answer_reroutes(self):
        self.auto_mode = False
        self.llm.answer = {"intent": "CHAT", "confidence": 0.2}
        self.say("cuplock")
        self.settle()
        self.assertEqual(self.texts(), ["🚚 Gate pass or 📑 submittal status?"])
        self.say("📑")                                 # answers the question: not held for an album
        self.assertEqual(self.model.calls, [(OWNER, "cuplock")], "the original question goes to the model")

    def test_low_confidence_answer_gate_pass(self):
        self.auto_mode = False
        self.llm.answer = None                         # classification failed
        self.say("Wood 5 logs")
        self.say("gate pass")                          # on its own it starts the gate pass mode
        self.assertEqual(self.texts(), ["🚚 Gate pass or 📑 submittal status?", MODE])
        self.photo(caption="Wood 5 logs")
        self.assertEqual([f for f, _ in self.transcript() if f], ["TEST-4.pdf"])

    def test_chat_goes_to_the_model(self):
        self.say("hello")
        self.assertEqual(self.model.calls, [(OWNER, "hello")])

    def test_every_decision_is_logged_without_text_or_numbers(self):
        self.photo()
        self.say("is quillcell submitted?")
        self.say("Wood, 5 logs")
        self.auto_mode = False                          # the draft ended the mode: the YES is the approvals engine's
        self.say("YES")
        log = self.router_log()
        self.assertEqual([(x["intent"], x["method"]) for x in log],
                         [(RT.GATEPASS, "mode"), (RT.GATEPASS, "rule"), (RT.DC_LOOKUP, "rule"),
                          (RT.GATEPASS, "open_request"), (RT.APPROVAL_COMMAND, "rule")])
        for x in log:
            self.assertEqual(set(x) >= {"v", "ts", "sender", "role", "kind", "intent", "method", "confidence", "rule",
                                        "open_request", "chars", "lang", "outcome"}, True)
            self.assertNotIn("text", x)
            self.assertEqual(len(x["sender"]), 12)
            self.assertNotIn("000000000001", str(x))
        self.assertTrue(log[2]["open_request"])

    def test_site_role_and_second_sender_are_separate(self):
        self.photo()
        self.photo(who=SECOND, caption="gate pass, Steel 3 bars")
        self.assertEqual([f for f, _ in self.transcript(SECOND) if f], ["TEST-4.pdf"])
        self.assertIsNotNone(self.p.flow.open_request(self.model.sender_key(OWNER)))
