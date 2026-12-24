"""The Document Controller persona (zevbot/brain/persona.py) and its wiring. Synthetic data only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import agent as AG, config as C, profile as P, responder as RS
from zevbot.brain import persona as PE
from zevbot.lookup_server import LESSONS_TOOL, LookupCore

ON = {"brain": {"persona": {"enabled": True}, "lessons": {"enabled": True}}}
AUTH = lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"}


def run_responder(extra, role="owner"):
    seen = {}

    def runner(cmd, env, timeout, prompt):
        seen.update(cmd=cmd, prompt=prompt)
        return None
    with tempfile.TemporaryDirectory() as t:
        cfg = C.merge({"roles": {"1@s.whatsapp.net": role}, **extra,
                       "profiles": {"paths": {"profiles": str(Path(t) / "p"), "banned": str(Path(t) / "b")}}})
        RS.Responder(cfg, history=RS.History(Path(t) / "s"), runner=runner, claude_path="claude", auth_check=AUTH,
                     mcp_config=Path(t) / "mcp.json").answer("1@s.whatsapp.net", "what is the rule for the cutoff?")
    return seen


class Flag(unittest.TestCase):
    def test_default_is_off(self):
        self.assertFalse(PE.enabled(C.merge({})))
        self.assertFalse(PE.enabled({"brain": {"persona": {"enabled": "true"}}}))
        self.assertTrue(PE.enabled(ON))

    def test_block_only_for_owner_and_admin(self):
        self.assertTrue(PE.block(ON, "owner") and PE.block(ON, "admin"))
        for role in ("site", "viewer", "approver", "group_readonly"):
            self.assertEqual(PE.block(ON, role), "")
        self.assertEqual(PE.block({}, "owner"), "")

    def test_default_text_when_the_profile_has_none(self):
        with tempfile.TemporaryDirectory() as t:
            prof = mock.Mock(root=Path(t))
            self.assertIn("careful document controller", PE.load(prof))

    def test_profile_text_is_loaded(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "persona.md").write_text("Rule one: zebra.", encoding="utf-8")
            self.assertEqual(PE.load(mock.Mock(root=Path(t))), "Rule one: zebra.")

    def test_demo_profile_has_a_persona(self):
        text = PE.load(P.load_profile("demo"))
        self.assertIn("Harbour View", text)
        self.assertLess(len(text.split()), 1500)

    def test_prompt_says_the_tool_order(self):
        b = PE.block(ON, "owner")
        for word in ("dc_lookup", "vault_search", "lessons_search", "Live data always wins", "<persona>"):
            self.assertIn(word, b)


class Prompt(unittest.TestCase):
    # SHA-256 of build_prompt(role, "status of SD-ABC-0007?", [{"user": "hi", "assistant": "hello"}], 900, vault=...) as
    # main 289bc2e built it, under the demo profile the tests run with (a changed hash means today's prompt changed)
    GOLDEN = {("owner", False): "0170016950fea1afc8eb832af19dd0b94dc33d42716f298adb23a6fb5919d55e",
              ("owner", True): "110b34443fe1067d50f272225295e1dd4a3a3a5a387c50576c71a399e6661a26",
              ("admin", False): "632f42be9e858e1d3de46e6f846e65a052ed0bf4f94cad0f28877e7349040a89",
              ("admin", True): "27019e1bdb644175454122ecdcd87345ab6cfd5b6ef70a6c9537d264c1108d56",
              ("site", False): "050c4f5dbf9b4d8215aacb910bc77986f4916bcdf8ce7d8e7c21a0c6ac347308",
              ("site", True): "050c4f5dbf9b4d8215aacb910bc77986f4916bcdf8ce7d8e7c21a0c6ac347308"}

    def test_flag_off_prompt_is_byte_identical_to_main(self):
        import hashlib
        hist = [{"user": "hi", "assistant": "hello"}]
        for (role, vault), want in self.GOLDEN.items():
            for kw in ({}, {"persona": ""}, {"persona": PE.block({}, role)}):
                got = RS.build_prompt(role, "status of SD-ABC-0007?", hist, 900, vault=vault, **kw)
                self.assertEqual(hashlib.sha256(got.encode()).hexdigest(), want, (role, vault, kw))
                for word in ("<persona>", "lessons_search", "Tool order"):
                    self.assertNotIn(word, got)

    def test_responder_off_sends_the_plain_prompt_and_tools(self):
        seen = run_responder({})
        self.assertNotIn("<persona>", seen["prompt"])
        self.assertNotIn(RS.LESSONS_TOOL, seen["cmd"])
        with mock.patch.object(RS, "build_prompt", wraps=RS.build_prompt) as bp:
            run_responder({})
        self.assertEqual(bp.call_args.kwargs.get("persona"), "")      # the prompt equals the one built without it

    def test_responder_on_adds_the_persona_and_lessons_tool_for_owner(self):
        seen = run_responder(ON)
        self.assertIn("<persona>", seen["prompt"])
        self.assertIn(RS.LESSONS_TOOL, seen["cmd"])

    def test_persona_without_lessons_does_not_allow_the_tool(self):
        seen = run_responder({"brain": {"persona": {"enabled": True}}})
        self.assertIn("<persona>", seen["prompt"])
        self.assertNotIn(RS.LESSONS_TOOL, seen["cmd"])

    def test_viewer_never_gets_it(self):
        seen = run_responder(ON, role="viewer")
        self.assertEqual(seen, {})        # a viewer never reaches the model at all

    def test_agent_prompt_and_tool(self):
        for cfg, on in ((ON, True), ({}, False)):
            seen = {}

            def runner(cmd, env, timeout, prompt):
                seen.update(cmd=cmd, prompt=prompt)
                return None
            AG.Agent(cfg, runner=runner, claude_path="claude", auth_check=AUTH).run(
                AG.AgentContext(message="how do we?", role="owner", today="2026-01-01"))
            self.assertEqual("<persona>" in seen["prompt"], on)
            self.assertEqual(RS.LESSONS_TOOL in seen["cmd"], on)


class Server(unittest.TestCase):
    def test_lessons_tool_is_served_in_agent_mode_when_enabled(self):
        with tempfile.TemporaryDirectory() as t:
            core = LookupCore(Path(t), role="owner", agent_ctx={})
            with mock.patch.object(LookupCore, "_config", return_value=ON):
                names = [x["name"] for x in core.tools()]
                self.assertIn(LESSONS_TOOL["name"], names)
                out = core.call_tool("lessons_search", {"query": "cutoff"})
                self.assertNotIn("isError", out)
            with mock.patch.object(LookupCore, "_config", return_value={}):
                self.assertNotIn(LESSONS_TOOL["name"], [x["name"] for x in core.tools()])


if __name__ == "__main__":
    unittest.main()
