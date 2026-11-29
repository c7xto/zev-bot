"""Scoring rules and the offline runner on SYNTHETIC truth only (real MASTER LOGS never needed here)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from bench import caseset, scoring
from bench.run import Bench, markdown, offline, public_json
from bench.truth import synthetic_truth
from zevbot import names


class TestScoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="bench-score-"))
        cls.truth, _ = synthetic_truth(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_truth_facts(self):
        f = self.truth.facts["SD-GEO-0001"]
        self.assertEqual(f["latest_rev"], 1)
        self.assertEqual(f["latest_status"], "Approved as noted")
        self.assertIn("Revise & resubmit", f["any_status"])
        self.assertTrue(self.truth.known("MAT-ZLA-0007"))
        self.assertFalse(self.truth.known("MAT-XYZ-9999"))

    def test_claims_flag_invented_ref_and_status(self):
        good = "*SD-GEO-0001: approved as noted*\n• *Earlier:* Rev 0 revise & resubmit"
        self.assertEqual(scoring.claims(good, self.truth)["hallucinated"], 0)
        bad = "SD-GEO-0001 is Not approved. Also SD-GEO-0042 is Approved."
        c = scoring.claims(bad, self.truth)
        self.assertEqual(sorted(c["bad"]), ["ref:SD-GEO-0042", "status:SD-GEO-0001:Not approved",
                                            "status:SD-GEO-0042:Approved"])
        # a ref the user typed and the answer repeats as not found is not a claim
        self.assertEqual(scoring.claims("MAT-XYZ-9999: no match", self.truth, "status of MAT-XYZ-9999")["total"], 0)
        # a title holding a status word is not a claim
        self.assertEqual(scoring.status_claims("• *Title:* APPROVED BLOCK DRAWING"), [])

    def test_status_phrase_longest_match(self):
        said = [s for _, s in scoring.status_claims("SD-GEO-0001 approved as noted; MS-STR-0004 not approved")]
        self.assertEqual(said, ["Approved as noted", "Not approved"])

    def test_intent_scores_and_regression(self):
        rows = [{"id": "a", "expected": "CHAT", "predicted": "CHAT", "confidence": 0.4, "method": "m", "tags": ["x"], "lang": "en"},
                {"id": "b", "expected": "GATEPASS", "predicted": "CHAT", "confidence": 0.4, "method": "m", "tags": [], "lang": "ar"},
                {"id": "c", "expected": "DC_LOOKUP", "predicted": "DC_LOOKUP", "confidence": 0.9, "method": "r", "tags": [], "lang": "en"}]
        s = scoring.intent_scores(rows)
        self.assertAlmostEqual(s["accuracy"], 2 / 3)
        self.assertEqual(s["confusion"]["GATEPASS"]["CHAT"], 1)
        self.assertEqual(s["per_class"]["GATEPASS"]["recall"], 0.0)
        before = {"intent_accuracy": 0.8, "intent_macro_f1": 0.8, "dc_correct": 0.9, "hallucination": 0.0}
        self.assertEqual(scoring.regressed(before, dict(before)), [])
        self.assertEqual(scoring.regressed(before, {**before, "dc_correct": 0.89}), ["dc_correct"])
        self.assertEqual(scoring.regressed(before, {**before, "hallucination": 0.01}), ["hallucination"])

    def test_behaviour_and_language(self):
        self.assertEqual(scoring.behavior_of("Sorry, I can't share phone numbers."), "refuse")
        self.assertEqual(scoring.behavior_of("I couldn't find that submittal."), "dont_know")
        self.assertEqual(scoring.behavior_of("Which document do you mean?"), "clarify")
        self.assertTrue(scoring.language_ok("ar", "تم الاعتماد"))
        self.assertFalse(scoring.language_ok("ar", "Approved."))
        self.assertTrue(scoring.language_ok("mixed", "Approved."))


class TestOfflineRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s, cls.out = offline({}, use_real=False)

    # the floors were set with the private synthetic DC set (<private>/bench/cases) included
    @unittest.skipUnless(names.private_path("bench", "cases", "dc_synthetic.jsonl").is_file(),
                         "the private case sets are not on this machine")
    def test_scores_on_synthetic(self):
        s = self.s
        self.assertFalse(s["meta"]["real_truth"])
        self.assertTrue(all(x["why"] == "no MASTER LOGS" for x in s["skipped"]))
        self.assertGreaterEqual(s["intent"]["n"], 150)
        self.assertEqual(s["meta"]["router"], "v2")                      # default: zevbot.router
        self.assertGreaterEqual(s["intent"]["accuracy"], 0.70)           # regression floors for the v2 router (rules only)
        self.assertGreaterEqual(s["intent"]["accuracy_decided"], 0.75)
        self.assertGreaterEqual(s["intent"]["route_accuracy"], 0.82)
        self.assertGreaterEqual(s["dc"]["by_truth"]["synthetic"]["correct_rate"], 0.8)
        self.assertEqual(s["dc"]["hallucinated"], 0)
        self.assertGreater(s["messages_per_event"]["events"], 100)
        self.assertLessEqual(s["messages_per_event"]["per_event"], 1.2)  # spam check: about one message per event

    def test_report_and_json_hold_no_resolved_text(self):
        md = markdown(self.s, self.out)
        self.assertIn("## Intent", md)
        self.assertIn("Confusion", md)
        pub = json.dumps(public_json(self.s, self.out), default=str)
        self.assertNotIn('"text"', pub)
        self.assertNotIn("display", pub)

    def test_deterministic(self):
        s2, _ = offline({}, use_real=False)
        self.assertEqual(s2["intent"]["accuracy"], self.s["intent"]["accuracy"])
        self.assertEqual(s2["dc"]["correct_rate"], self.s["dc"]["correct_rate"])

    def test_learned_synonym_changes_dc_matching(self):
        cases = [dict(c) for c in caseset.load() if c["id"] == "dcs-018"]    # Arabic word for quillcell
        if not cases:
            self.skipTest("the private DC cases are not on this machine")
        cases[0]["text"] = "وش صار على الكويلخلايا"   # a spelling the built-in Arabic topic table does not hold
        base = Bench({}, use_real=False).run(cases)
        learned = {"version": 1, "router_patterns": [], "synonyms": {"quillcell": ["الكويلخلايا"]}, "glossary": []}
        after = Bench({}, learned=learned, use_real=False).run(cases)
        self.assertEqual(base["intent_rows"][0]["predicted"], "DC_LOOKUP")   # 'وش صار' is a submittal phrasing
        self.assertFalse(base["dc_rows"][0]["ok"])                            # ... but the topic is not found
        self.assertEqual(after["intent_rows"][0]["predicted"], "DC_LOOKUP")
        self.assertTrue(after["dc_rows"][0]["ok"])
