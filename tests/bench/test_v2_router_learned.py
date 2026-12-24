"""The bench's v2 adapter (zevbot.router) and the learned-data wiring inside zevbot.router. Temp dirs only."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot import router as RT
from bench.router import INTENTS, V2Adapter, load_router

EMPTY = {"version": 0, "router_patterns": [], "synonyms": {}, "glossary": []}


class TestV2Adapter(unittest.TestCase):
    def test_default_router_is_v2(self):
        self.assertEqual(load_router().name, "v2")
        self.assertEqual(load_router("main-old").name, "main-old")

    def test_interface_and_rules(self):
        r = V2Adapter(EMPTY)
        res = r.classify("gate pass for the truck", [], {})
        self.assertEqual(set(res), {"intent", "confidence", "method"})
        self.assertEqual(res["intent"], "GATEPASS")
        self.assertTrue(res["method"].startswith("rule:"))
        self.assertEqual(r.classify("", [{"kind": "image"}], {})["intent"], "GATEPASS")
        self.assertEqual(r.classify("YES 1015", [], {"pending_approval": True})["intent"], "APPROVAL_COMMAND")
        self.assertEqual(r.classify("Steel cutter", [], {"open_gatepass": True})["intent"], "GATEPASS")
        ask = r.classify("Steel cutter", [], {})
        self.assertEqual((ask["intent"], ask["method"].split(":")[0]), ("CHAT", "ask"))
        for text in ("Hi", "status of MIR-001", "تصريح خروج"):
            self.assertIn(r.classify(text)["intent"], INTENTS)


class TestLearnedInRouter(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="router-learned-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        RT._LEARNED_CACHE.clear()
        self.addCleanup(RT._LEARNED_CACHE.clear)

    def write(self, snap: dict, name: str = "v0001.json"):
        (self.tmp / name).write_text(json.dumps(snap), encoding="utf-8")
        (self.tmp / "current.json").write_text(json.dumps({"version": snap.get("version", 1), "file": name}),
                                               encoding="utf-8")

    def snap(self, **kw):
        d = {"version": 1, "router_patterns": [], "synonyms": {}, "glossary": []}
        d.update(kw)
        return d

    def test_patterns_and_synonyms_from_folder(self):
        self.write(self.snap(router_patterns=[{"phrase": "gatepas", "intent": "GATEPASS"},
                                              {"phrase": "yalla approve", "intent": "APPROVAL_COMMAND"}],
                             synonyms={"quillcell": ["الكويلسل", "quillcel"]}))
        r = RT.Router({"router": {"learned_dir": str(self.tmp)}})
        self.assertEqual(r.route("gatepas for the trailer", "", "owner").rule, "learned")
        self.assertEqual(r.route("gatepas for the trailer", "", "director").intent, "CHAT")   # no gate pass rights
        # approval phrases are never learned: approvals stay code-only
        self.assertNotEqual(r.route("yalla approve", "", "owner").intent, "APPROVAL_COMMAND")
        s = r.route("الكويلسل", "", "owner")
        self.assertEqual((s.intent, s.rule), ("DC_LOOKUP", "learned_synonym"))
        # an open gate pass request keeps a material name ('quillcel 75 rolls')
        self.assertEqual(r.route("quillcel 75 rolls", "", "owner", open_request=True).intent, "GATEPASS")

    def test_off_broken_and_explicit(self):
        self.write(self.snap(router_patterns=[{"phrase": "gatepas", "intent": "GATEPASS"}]))
        self.assertNotEqual(RT.Router({"router": {"learned_dir": str(self.tmp), "learned": False}})
                            .route("gatepas", "", "owner").rule, "learned")
        (self.tmp / "current.json").write_text('{"file": "../x.json"}', encoding="utf-8")
        self.assertEqual(RT.load_learned(self.tmp)["router_patterns"], [])
        (self.tmp / "current.json").write_text("not json", encoding="utf-8")
        self.assertEqual(RT.load_learned(self.tmp)["synonyms"], [])
        r = RT.Router({}, learned=self.snap(router_patterns=[{"phrase": "tasree7", "intent": "GATEPASS"},
                                                             {"phrase": "bad", "intent": "EVIL"}]))
        self.assertEqual(r.route("tasree7 pls", "", "owner").rule, "learned")
        self.assertEqual(len(r.learned()["router_patterns"]), 1)

    def test_committed_snapshot_is_empty_so_routing_is_unchanged(self):
        self.assertEqual(RT.load_learned()["router_patterns"], [])
