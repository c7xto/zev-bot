"""Chat model setting (responder.model -> --model) and the config-built identity facts in the persona prompt."""
from __future__ import annotations

import unittest

from zevbot import responder as RS
from tests.zevbot.helpers import OWNER
from tests.zevbot.test_reply_language_and_bare_yes import AR_Q, AR_REPLY, EN_REPLY, SeqRunner
from tests.zevbot.test_responder_pilot import FakeRunner, ResponderCase, stream_out


def model_of(cmd):
    return cmd[cmd.index("--model") + 1]


class ModelFlag(ResponderCase):
    def test_default_is_sonnet(self):
        runner = FakeRunner((0, stream_out("ok")))
        self.responder(runner).answer(OWNER, "hello")
        self.assertEqual(model_of(runner.calls[0]["cmd"]), "sonnet")

    def test_taken_from_config(self):
        for val in ("haiku", "opus", "claude-sonnet-4-5"):
            runner = FakeRunner((0, stream_out("ok")))
            self.responder(runner, responder={"model": val}).answer(OWNER, "hello")
            self.assertEqual(model_of(runner.calls[0]["cmd"]), val)

    def test_invalid_value_falls_back_with_a_log_line(self):
        for bad in ("gpt-4", "sonnet; rm -rf /", "", 5, "claude-", "--model x"):
            logs = []
            self.assertEqual(RS.chat_model({"responder": {"model": bad}}, logs.append), "sonnet", repr(bad))
            self.assertEqual(logs, ["responder: invalid responder.model, using sonnet"])
        self.assertEqual(RS.chat_model({}), "sonnet")

    def test_language_retry_call_uses_the_same_model(self):
        runner = SeqRunner((0, stream_out(EN_REPLY)), (0, stream_out(AR_REPLY)))
        self.responder(runner, responder={"model": "haiku"}).answer(OWNER, AR_Q)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual([model_of(c["cmd"]) for c in runner.calls], ["haiku", "haiku"])

    def test_identity_is_in_both_prompts(self):
        runner = SeqRunner((0, stream_out(EN_REPLY)), (0, stream_out(AR_REPLY)))
        self.responder(runner).answer(OWNER, AR_Q)
        for c in runner.calls:
            self.assertIn("Replies: Claude Sonnet by Anthropic", c["stdin"])


class IdentityFacts(unittest.TestCase):
    CFG = {"local_brain": {"enabled": True, "model": "qwen3.5:4b"}, "brain": {"vault": {"enabled": True}},
           "voice": {"enabled": True, "model": "small"}}

    def test_follows_config(self):
        t = RS.identity_facts(self.CFG, "sonnet")
        self.assertIn("Replies: Claude Sonnet by Anthropic, through the owner's subscription", t)
        self.assertIn("Local brain: Qwen 3.5 4B on the office PC", t)
        self.assertIn("reads messages the fixed rules cannot place, before Claude is asked", t)
        self.assertIn("reads gate-pass material lists", t)
        self.assertNotIn("every message", t)
        self.assertIn("Knowledge vault: on", t)
        self.assertIn("Voice: faster-whisper (small)", t)
        self.assertIn("never say the local model is not part of Zev Bot", t)

    def test_vault_and_local_off_and_other_models(self):
        cfg = {"local_brain": {"enabled": False, "model": "qwen3.5:4b"}, "brain": {"vault": {"enabled": False}}}
        t = RS.identity_facts(cfg, "opus")
        self.assertIn("Claude Opus", t)
        self.assertIn("Local brain: off", t)
        self.assertNotIn("Qwen", t)
        self.assertIn("Knowledge vault: off", t)
        self.assertIn("Voice: off", t)
        t2 = RS.identity_facts({"local_brain": {"enabled": True, "model": "llama3:8b"}, "voice": {"enabled": True,
                                "engine": "whisper-x"}}, "claude-sonnet-4-5")
        self.assertIn("Claude (claude-sonnet-4-5)", t2)
        self.assertIn("llama3:8b on the office PC", t2)
        self.assertIn("Voice: whisper-x", t2)

    def test_qwen_question_prompt_carries_qwen_when_local_brain_enabled(self):
        enabled = RS.build_prompt("owner", "which model are you, are you qwen?", [], 800,
                                  identity=RS.identity_facts(self.CFG, "sonnet"))
        self.assertIn("Qwen 3.5 4B", enabled)
        self.assertIn("<message>\nwhich model are you, are you qwen?", enabled)
        self.assertIn("bold heading card with labelled rows", enabled)
        off = RS.build_prompt("owner", "are you qwen?", [], 800,
                              identity=RS.identity_facts({"local_brain": {"enabled": False}}, "sonnet"))
        self.assertNotIn("Qwen", off)
        self.assertIn("Local brain: off", off)


if __name__ == "__main__":
    unittest.main()
