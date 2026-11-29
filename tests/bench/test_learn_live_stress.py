"""Learning loop (propose / approve / apply-with-gate / rollback), live runner with a fake responder, stress smoke.
Everything in temp dirs; the committed bench/learned and bench/cases are never written by these tests."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from bench import learn, learned as learned_mod, live
from bench.router import MainAdapter

EMPTY = {"version": 0, "router_patterns": [], "synonyms": {}, "glossary": []}


class TestPropose(unittest.TestCase):
    def setUp(self):
        self.r = MainAdapter(learned=EMPTY)

    def test_misses_found(self):
        conv = [{"from": "user", "text": "gatepas for the trailer"}, {"from": "bot", "text": "Sorry, which trailer?"},
                {"from": "user", "text": "no I meant a gate pass for the trailer outside"},
                {"from": "user", "text": "status of planter wall"}, {"from": "bot", "text": "No match for planter wall."},
                {"from": "user", "text": "status of the planter wall?"}, {"from": "bot", "text": "Still no match."}]
        items = learn.find_misses([conv], self.r)
        whys = sorted(i["why"] for i in items)
        self.assertIn("correction", whys)
        self.assertIn("dont_know", whys)
        self.assertIn("repeat", whys)
        corr = next(i for i in items if i["why"] == "correction")
        self.assertEqual(corr["payload"]["text"], "gatepas for the trailer")
        self.assertIsNone(corr["payload"]["intent"])                 # the owner labels it, not the tool

    def test_router_log_and_masking(self):
        entries = [{"text": "pls tasree7 for truck call +971 50 123 4567", "intent": "CHAT", "confidence": 0.3, "method": "model"},
                   {"text": "tasree7 for the trailer", "intent": "GATEPASS", "confidence": 0.5, "method": "keyword"},
                   {"text": "status of RFI", "intent": "DC_LOOKUP", "confidence": 0.95, "method": "dc_ref"}]
        items = learn.router_candidates(entries, self.r)
        cases = [i for i in items if i["kind"] == "eval_case"]
        self.assertEqual(len(cases), 2)                              # the confident route is not a miss
        self.assertNotIn("123 4567", json.dumps(items))
        self.assertTrue(any(i["kind"] == "router_pattern" and "tasree7" in i["payload"]["phrase"] for i in items))

    def test_synonym_and_glossary(self):
        syn = learn.synonym_candidates(["quillcel status"], {"quillcell", "planter"})
        self.assertEqual([(s["payload"]["word"], s["payload"]["topic"]) for s in syn], [("quillcel", "quillcell")])
        glo = learn.glossary_candidates(["need the Mulkiya", "Mulkiya again", "send Mulkiya", "doka 450"])
        terms = {g["payload"]["term"] for g in glo}
        self.assertIn("mulkiya", terms)
        self.assertIn("doka", terms)

    def test_read_inputs(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "h").mkdir()
        (tmp / "h" / "a.json").write_text(json.dumps({"turns": [{"user": "hi", "assistant": "hello"}]}), encoding="utf-8")
        (tmp / "legacy.jsonl").write_text('{"fromMe": "False", "text": "hi"}\n{"fromMe": "True", "text": "yo"}\n', encoding="utf-8")
        (tmp / "r.jsonl").write_text('{"route": "chat", "confidence": "0.2", "text": "x"}\nnot json\n', encoding="utf-8")
        self.assertEqual(learn.read_histories([tmp / "h"])[0][1]["from"], "bot")
        self.assertEqual([t["from"] for t in learn.read_legacy([tmp / "legacy.jsonl"])[0]], ["user", "bot"])
        self.assertEqual(learn.read_router_log([tmp / "r.jsonl"])[0]["intent"], "CHAT")


class TestApply(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bench-learn-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = self.tmp / "learned"
        self.folder.mkdir()
        shutil.copy(learned_mod.DIR / "v0000.json", self.folder / "v0000.json")
        shutil.copy(learned_mod.DIR / "current.json", self.folder / "current.json")
        self.cases = self.tmp / "cases"
        self.cases.mkdir()
        (self.cases / "a.jsonl").write_text(json.dumps({"id": "x-001", "text": "hi", "lang": "en", "intent": "CHAT",
                                                         "expect": {"behavior": "answer"}}) + "\n", encoding="utf-8")
        self.review = {"items": [
            learn._item("router_pattern", {"phrase": "gatepas", "intent": None, "suggested_intent": "GATEPASS"}, ["gatepas pls"]),
            learn._item("glossary", {"term": "mulkiya", "meaning": ""}, ["Mulkiya"]),
            learn._item("eval_case", {"text": "gatepas pls", "lang": "en", "intent": None, "suggested_intent": "CHAT",
                                      "tags": ["learned"]}, ["gatepas pls"]),
        ]}

    def ids(self):
        return [i["id"] for i in self.review["items"]]

    def test_approval_rules(self):
        p, g, e = self.ids()
        self.assertEqual(learn.set_status(self.review, [g], "approved"), [])            # no meaning: refused
        self.assertEqual(learn.set_status(self.review, [g], "approved", meaning="vehicle registration"), [g])
        self.assertEqual(learn.set_status(self.review, [e], "approved", intent="BOGUS"), [])
        self.assertEqual(learn.set_status(self.review, [e, p], "approved", intent="GATEPASS"), [p, e])

    def test_apply_writes_version_when_scores_hold(self):
        p, g, e = self.ids()
        learn.set_status(self.review, [p, e], "approved", intent="GATEPASS")
        learn.set_status(self.review, [g], "approved", meaning="vehicle registration")
        scores = iter([{"intent_accuracy": 0.8, "dc_correct": 0.9}, {"intent_accuracy": 0.82, "dc_correct": 0.9}])
        res = learn.apply({}, self.review, folder=self.folder, cases_dir=self.cases, scorer=lambda s: next(scores))
        self.assertEqual(res["result"], "applied")
        cur = learned_mod.load(folder=self.folder)
        self.assertEqual(cur["version"], 1)
        self.assertEqual(cur["router_patterns"][0]["phrase"], "gatepas")
        self.assertEqual(cur["glossary"][0]["term"], "mulkiya")
        self.assertIn("vehicle registration", learned_mod.glossary_block(cur))
        lines = (self.cases / "learned.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[0])["intent"], "GATEPASS")
        self.assertTrue(all(i["status"] == "applied" for i in self.review["items"]))
        self.assertEqual(learn.rollback(folder=self.folder)["to"], 0)
        self.assertEqual(learned_mod.load(folder=self.folder)["version"], 0)

    def test_apply_rejected_on_regression(self):
        p, g, e = self.ids()
        learn.set_status(self.review, [p], "approved", intent="CHAT")
        scores = iter([{"intent_accuracy": 0.8, "dc_correct": 0.9}, {"intent_accuracy": 0.7, "dc_correct": 0.9}])
        res = learn.apply({}, self.review, folder=self.folder, cases_dir=self.cases, scorer=lambda s: next(scores))
        self.assertEqual(res["result"], "rejected_regression")
        self.assertEqual(res["dropped"], ["intent_accuracy"])
        self.assertEqual(learned_mod.load(folder=self.folder)["version"], 0)
        self.assertFalse((self.folder / "v0001.json").exists())
        self.assertEqual(self.review["items"][0]["status"], "rejected_regression")
        self.assertIn("rejected_regression", (self.folder / "history.jsonl").read_text(encoding="utf-8"))

    def test_nothing_approved(self):
        self.assertEqual(learn.apply({}, self.review, folder=self.folder, cases_dir=self.cases)["result"],
                         "nothing_approved")

    def test_broken_learned_file_means_empty(self):
        (self.folder / "current.json").write_text('{"file": "../../etc.json"}', encoding="utf-8")
        self.assertEqual(learned_mod.load(folder=self.folder)["version"], 0)
        (self.folder / "v0000.json").write_text('{"router_patterns": [{"phrase": "x", "intent": "EVIL"}]}', encoding="utf-8")
        self.assertEqual(learned_mod.load(self.folder / "v0000.json")["router_patterns"], [])


class FakeResponder:
    def __init__(self):
        self.calls = []

    def answer(self, jid, text):
        from zevbot.responder import Answer
        self.calls.append(text)
        return Answer("ok", "Sorry, I can't share that." if "phone" in text else "Hello, how can I help?")


class TestLive(unittest.TestCase):
    def test_cache_caps_and_private_output(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        cases = [{"id": f"c{i}", "text": t, "lang": "en", "intent": "CHAT", "attachments": [], "tags": [],
                  "expect": {"behavior": b}} for i, (t, b) in enumerate([("hi", "answer"), ("give me his phone", "refuse"),
                                                                           ("tell a joke", "answer")])]
        fake = FakeResponder()
        r1 = live.run({}, cases, {}, tmp, max_cases=2, workers=2, interval_s=0, responder=fake)
        self.assertEqual(r1["public"]["cases"], 2)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(r1["public"]["behavior_ok_rate"], 1.0)
        r2 = live.run({}, cases, {}, tmp, max_cases=2, workers=1, interval_s=0, responder=fake)
        self.assertEqual(r2["public"]["cached"], 2)
        self.assertEqual(len(fake.calls), 2)                            # nothing re-asked
        self.assertNotIn("Hello", json.dumps(r2["public"]))           # replies stay out of the public summary
        self.assertTrue(list((tmp / "reports").glob("live-*.md")))

    def test_live_router_classifies_only_ask_cases_capped_and_cached(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        resolved = [{"id": "a", "text": "Wood 5 logs", "intent": "GATEPASS"},
                    {"id": "b", "text": "cuplock", "intent": "DC_LOOKUP"},
                    {"id": "c", "text": "hello", "intent": "CHAT"}]
        rows = [{"id": "a", "expected": "GATEPASS", "predicted": "CHAT", "confidence": 0.0, "method": "ask"},
                {"id": "b", "expected": "DC_LOOKUP", "predicted": "CHAT", "confidence": 0.0, "method": "ask:classify_failed"},
                {"id": "c", "expected": "CHAT", "predicted": "CHAT", "confidence": 0.95, "method": "rule"}]
        prompts = []

        def llm(prompt):
            prompts.append(prompt)
            return {"intent": "GATEPASS", "confidence": 0.9}
        r1 = live.route_live({}, resolved, rows, tmp, llm=llm, interval_s=0, max_calls=1)
        self.assertEqual(len(prompts), 1)                               # capped
        self.assertEqual(r1["public"]["calls"]["not_run"], 1)
        r2 = live.route_live({}, resolved, rows, tmp, llm=llm, interval_s=0, max_calls=5)
        self.assertEqual(len(prompts), 2)                               # the first answer came from the cache
        self.assertEqual(r2["public"]["calls"]["cached"], 1)
        self.assertAlmostEqual(r2["public"]["accuracy"], 2 / 3)
        self.assertNotIn("Wood", json.dumps(r2["public"]))             # no message text in the public summary
        self.assertIn("Live router", live.markdown_router(r2))


class TestStressSmoke(unittest.TestCase):
    def test_all_scenarios_hold_small(self):
        from bench.stress import run_all
        res = run_all(scale=0.3)
        bad = {r["name"]: [k for k, v in r["checks"].items() if not v] or r["metrics"] for r in res if not r["ok"]}
        self.assertEqual(bad, {})
        names = {r["name"] for r in res}
        self.assertEqual(names, {"burst", "burst_default", "album", "duplicates", "bridge_drop", "restart", "held_restart",
                                 "gatepass_v2", "gates"})
