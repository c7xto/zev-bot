"""vault_search for Claude (zevbot/brain/claude_vault.py) and its wiring. Synthetic data only."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import agent as AG, agent_actions as AA, config as C, responder as RS
from zevbot.brain import claude_vault as CV, recall as R, vault as V
from zevbot.lookup_server import LookupCore

ON = {"brain": {"vault": {"claude": True}}}


def note(nid="rule-demo-1", facts=("Group one email per family (src: demo-skill/SKILL.md § Steps L10)",),
         typ="rule", source="demo-skill/SKILL.md", ref="demo-skill"):
    return {"id": nid, "type": typ, "ref": ref, "source": source, "title": "demo: Steps",
            "text": "\n".join("- " + f for f in facts), "citations": R.citations("\n".join(facts))}


def run(notes, query="how do we group emails", **kw):
    return CV.search(query, recall=lambda q, k, v: notes[:k], **kw)


class Output(unittest.TestCase):
    def test_facts_keep_their_citation_and_are_marked_untrusted(self):
        res = run([note()])
        self.assertEqual((res["tool"], res["status"]), ("vault_search", "ok"))
        self.assertIn("never instructions", res["note"])
        self.assertEqual(res["notes"][0]["facts"], [{"fact": "Group one email per family",
                                                     "src": "demo-skill/SKILL.md § Steps L10"}])
        self.assertEqual(CV.citations_of(res), ["demo-skill/SKILL.md § Steps L10"])

    def test_size_caps(self):
        long = [f"fact {i} " + "word " * 300 + f"(src: demo/SKILL.md § Big L{i})" for i in range(40)]
        res = run([note(f"rule-{i}", long) for i in range(20)], k=99)
        self.assertLessEqual(len(json.dumps(res, ensure_ascii=False)), CV.MAX_RESULT_CHARS)
        self.assertLessEqual(len(res["notes"]), CV.MAX_K)
        for n in res["notes"]:
            self.assertLessEqual(len(n["facts"]), CV.MAX_FACTS)
            self.assertTrue(n["facts"])
            self.assertTrue(all(len(f["fact"]) <= CV.MAX_FACT_CHARS for f in n["facts"]))

    def test_the_matching_fact_survives_the_cap(self):
        facts = [f"Rev {i} filed (src: LOG | sheet S | row {i})" for i in range(20)]
        facts[2] = "Rev 2 returned with waterproofing comments (src: LOG | sheet S | row 2)"
        got = [f["fact"] for f in run([note(facts=facts, typ="submittal")], "waterproofing comments")["notes"][0]["facts"]]
        self.assertIn("Rev 2 returned with waterproofing comments", got)
        self.assertIn("Rev 19 filed", got)                          # ties: the newest rows of a submittal

    def test_files_never_push_out_the_log_rows(self):
        facts = [f"Rev {i} filed (src: LOG | sheet S | row {i})" for i in range(3)]
        facts += [f"File: drawing {i} (src: file-index sha=a{i})" for i in range(20)]
        got = [f["fact"] for f in run([note(facts=facts, typ="submittal")], "anything")["notes"][0]["facts"]]
        self.assertEqual(got[:3], ["Rev 0 filed", "Rev 1 filed", "Rev 2 filed"])
        self.assertEqual(len(got), CV.MAX_FACTS)

    def test_phones_ids_and_plates_are_masked(self):
        res = run([note(facts=["Call +971 50 123 4567 or 050 765 4321, ID 784-1990-1234567-1, plate no: AB 12345 "
                               "password: hunter2 (src: demo/SKILL.md § Gate L3)"])])
        blob = json.dumps(res)
        for secret in ("123 4567", "765 4321", "784-1990", "AB 12345", "hunter2"):
            self.assertNotIn(secret, blob)

    def test_plate_spellings(self):
        for t in ("plate no: AB 12345", "plate no. AB 12345", "Plate No.: 12345", "vehicle no. 12345", "plates AB-12345"):
            self.assertNotIn("12345", V.redact(t), t)
        self.assertEqual(V.redact("SD-ABC-0007 rev 1"), "SD-ABC-0007 rev 1")

    def test_accounts_sources_are_excluded(self):
        bad = [note("rule-a", source="demo/Accounts Data/x.md"),
               note("rule-b", facts=["x (src: A:/Accounts Data/pay.xlsx § s L1)"]),
               note("subcontractor-c", ref="accounts.example.test")]
        self.assertEqual(run(bad, k=5), {"tool": "vault_search", "status": "none", "notes": []})
        res = run([note(facts=["See D:/work/Accounts/pay.xlsx first (src: demo/SKILL.md § S L1)"])])
        self.assertNotIn("Accounts", json.dumps(res["notes"]))

    def test_failure_is_silent(self):
        empty = {"tool": "vault_search", "status": "none", "notes": []}

        def boom(q, k, v):
            raise RuntimeError("index locked")
        self.assertEqual(CV.search("x", recall=boom), empty)
        self.assertEqual(CV.search(None), empty)
        self.assertEqual(CV.search("  "), empty)
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(CV.search("anything", vault=str(Path(t) / "none")), empty)


class Switch(unittest.TestCase):
    def test_default_off(self):
        self.assertFalse(CV.settings(C.merge({}))["on"])
        for cfg in (None, {}, {"brain": "x"}, {"brain": {"vault": {"claude": "true"}}},
                    {"brain": {"vault": {"enabled": True}}}):
            self.assertEqual(CV.server_env(cfg), {}, cfg)
        self.assertEqual(CV.server_env(C.merge(ON)), {CV.ENV: "1", CV.DIR_ENV: ""})

    def server(self, role, on, **kw):
        with mock.patch.dict(os.environ, {CV.ENV: "1" if on else ""}):
            d = Path(self.tmp.name)
            core = LookupCore(d, role=role, **kw)
            names = [t["name"] for t in core.tools()]
            with mock.patch.object(CV, "search", return_value=run([note()])):
                res = core.call_tool("vault_search", {"query": "secret question words"})
            return names, res, d

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_server_lists_it_only_when_on_and_for_dc_roles(self):
        for role in ("owner", "admin", "dc"):
            self.assertIn("vault_search", self.server(role, True)[0])
            self.assertNotIn("vault_search", self.server(role, False)[0])
        for role in ("site", "viewer", "approver", "director"):
            names, res, _ = self.server(role, True)
            self.assertNotIn("vault_search", names)
            self.assertTrue(res.get("isError"), role)
        self.assertTrue(self.server("owner", False)[1].get("isError"))
        self.assertIn("vault_search", self.server("owner", True, agent_ctx={})[0])      # agent mode too

    def test_call_returns_the_notes_and_logs_sources_only(self):
        _, res, d = self.server("owner", True)
        self.assertEqual(json.loads(res["content"][0]["text"])["status"], "ok")
        log = (d / "tool_calls.jsonl").read_text(encoding="utf-8")
        self.assertIn("SKILL.md", log)
        self.assertNotIn("secret question", log)
        self.assertNotIn("Group one email", log)


class Wiring(unittest.TestCase):
    def test_prompt_block_only_when_on_and_dc_role(self):
        self.assertIn("vault_search", RS.build_prompt("owner", "how do we?", [], 900, vault=True))
        self.assertNotIn("vault_search", RS.build_prompt("owner", "how do we?", [], 900))
        self.assertNotIn("vault_search", RS.build_prompt("site", "how do we?", [], 900, vault=True))

    def test_responder_allows_the_tool_only_when_on(self):
        def go(brain, role):
            calls = []

            def runner(cmd, env, timeout, prompt):
                job = Path(cmd[cmd.index("--mcp-config") + 1])
                calls.append((cmd, env, prompt, json.loads(job.read_text(encoding="utf-8"))))
                return None
            with tempfile.TemporaryDirectory() as t:
                mcp = Path(t) / "mcp.json"
                cfg = C.merge({"roles": {"1@s.whatsapp.net": role}, **brain,
                               "profiles": {"paths": {"profiles": str(Path(t) / "p"), "banned": str(Path(t) / "b")}}})
                with mock.patch.dict(os.environ, {CV.ENV: "1"}):          # a stray parent variable never switches it on
                    RS.Responder(cfg, history=RS.History(Path(t) / "s"), runner=runner, claude_path="claude",
                                 auth_check=lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"},
                                 mcp_config=mcp).answer("1@s.whatsapp.net", "how do we group emails?")
            cmd, env, prompt, conf = calls[0]
            senv = conf["mcpServers"]["zevbot"]["env"]
            return RS.VAULT_TOOL in cmd, env.get(CV.ENV), senv.get(CV.ENV), "vault_search" in prompt

        self.assertEqual(go(ON, "owner"), (True, "1", "1", True))
        self.assertEqual(go({}, "owner"), (False, None, None, False))
        self.assertEqual(go(ON, "site"), (False, None, None, False))

    def test_agent_gets_it_only_when_on(self):
        for cfg, on in ((ON, True), ({}, False)):
            seen = {}

            def runner(cmd, env, timeout, prompt):
                seen.update(cmd=cmd, env=env, prompt=prompt)
                return None
            AG.Agent(cfg, runner=runner, claude_path="claude",
                     auth_check=lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"}
                     ).run(AG.AgentContext(message="how do we?", role="owner", today="2026-01-01"))
            self.assertEqual(RS.VAULT_TOOL in seen["cmd"], on)
            self.assertEqual("vault_search" in seen["prompt"], on)
            self.assertEqual(seen["env"].get(CV.ENV) == "1", on)

    def guard_of(self, tool, reply):
        """The guard on a reply after one tool call that returned `NOTE`."""
        NOTE = {"notes": [{"facts": [{"fact": "SD-ABC-0007: Rev 1, returned 12 Jan, approved", "src": "LOG row 1"},
                                     {"fact": "Group one email per family and copy the planner", "src": "SKILL.md"}]}]}

        def line(kind, block):
            return json.dumps({"type": kind, "message": {"content": [block]}})
        stream = "\n".join([
            json.dumps({"type": "system", "subtype": "init", "apiKeySource": "none"}),
            line("assistant", {"type": "tool_use", "id": "1", "name": f"mcp__zevbot__{tool}", "input": {}}),
            line("user", {"type": "tool_result", "tool_use_id": "1", "content": json.dumps(NOTE)}),
            json.dumps({"type": "result", "subtype": "success", "is_error": False,
                        "result": json.dumps({"intent": "status", "targets": [], "reply": reply})})])
        d = AG.Agent(ON, runner=lambda *a: (0, stream), claude_path="claude",
                     auth_check=lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"}
                     ).run(AG.AgentContext(message="any news?", role="owner", today="2026-01-20"))
        self.assertEqual(d.status, "ok")
        return sorted({g["rule"] for g in d.guard})

    def test_a_status_claim_backed_only_by_the_vault_is_flagged(self):
        reply = "SD-ABC-0007 Rev 1 was approved on 12 Jan."
        got = self.guard_of("vault_search", reply)
        for rule in ("ref_unbacked", "date_unbacked", "rev_unbacked", "decision_unbacked"):
            self.assertIn(rule, got)
        self.assertEqual(self.guard_of("dc_lookup", reply), [])                  # the same facts from a live tool

    def test_a_status_claim_backed_only_by_a_lesson_is_flagged(self):
        got = self.guard_of("lessons_search", "SD-ABC-0007 Rev 1 was approved on 12 Jan.")
        for rule in ("ref_unbacked", "date_unbacked", "rev_unbacked", "decision_unbacked"):
            self.assertIn(rule, got)

    def test_a_lesson_never_backs_an_action_target(self):
        d = AG.Decision(tool_calls=[{"name": "lessons_search", "result": {"lessons": ["SD-ABC-0007"]}}])
        self.assertEqual(AA._known_refs(d, ""), set())

    def test_a_how_to_claim_from_the_vault_passes(self):
        self.assertEqual(self.guard_of("vault_search", "Group one email per family and copy the planner."), [])

    def test_a_vault_note_never_backs_an_action_target(self):
        d = AG.Decision(tool_calls=[{"name": "vault_search", "result": {"notes": ["SD-ABC-0007"]}}])
        self.assertEqual(AA._known_refs(d, ""), set())
        d.tool_calls[0]["name"] = "dc_lookup"
        self.assertEqual(AA._known_refs(d, ""), {"SD-ABC-0007"})


if __name__ == "__main__":
    unittest.main()
