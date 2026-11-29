"""The gate pass vision bench: case building from a synthetic state folder (+ --extra-root), field comparison, grading,
pacing, and that the report holds counts and field names only (no value ever). No live call."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

from bench import gatepass_vision_bench as B
from zevbot.gatepass import smartread as S

SECRET_PLATE, SECRET_DRIVER, SECRET_ITEM = "DUBAI-C-48271", "ZULU YANKEE TESTER", "Quartz Widget Beam"


def jpg(p: Path, colour):
    from PIL import Image
    Image.new("RGB", (80, 60), colour).save(p, "JPEG")


def make_state(root: Path):
    wd, dd = root / "gatepass" / "work" / "req1", root / "gatepass" / "drafts" / "req1"
    wd.mkdir(parents=True)
    dd.mkdir(parents=True)
    jpg(wd / "p1.jpg", (1, 1, 1))
    jpg(wd / "p2.jpg", (2, 2, 2))
    side = {"draft_id": "GP-9001", "pass_type": "material_exit", "driver": SECRET_DRIVER, "plate": SECRET_PLATE,
            "items": [f"{SECRET_ITEM} (3.00m): 47"], "photos": {"page1": "p1.jpg", "page2": ["p2.jpg"], "cards": [],
                                                              "plate_closeups": [], "unused": []}}
    (dd / "GP-9001.json").write_text(json.dumps(side))
    (dd / "GP-9002.json").write_text(json.dumps({**side, "draft_id": "GP-9002"}))     # same photos: one case
    (root / "approvals").mkdir()
    (root / "approvals" / "passes.json").write_text(json.dumps({"passes": {"1": {
        "id": "1", "state": "DONE", "approved": {"cm": {}, "re": {}}, "files": {"draft": "x/GP-9001.pdf"}}}}))


class FakeEngine:
    name = "claude"

    def __init__(self, number="48271", driver=SECRET_DRIVER, item=SECRET_ITEM):
        self.number, self.driver, self.item = number, driver, item

    def read(self, paths, text="", today=None):
        return {"plate": S.normalise_plate("DUBAI", "C", self.number),
                "driver": {"name": self.driver, "source": "licence"},
                "material": [{"item": f"{self.item} (3.00m)", "qty": "47", "unit": ""}]}


class TestCases(unittest.TestCase):
    def test_cases_from_state_dedupe_and_tier(self):
        with tempfile.TemporaryDirectory() as td:
            make_state(Path(td))
            cases = B.build_cases(Path(td))
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["tier"], "issued")
        self.assertIn("list_photo", cases[0]["tags"])
        self.assertEqual(cases[0]["truth"]["plate_number"], "48271")
        self.assertEqual(cases[0]["truth"]["plate_emirate"], "DUBAI")
        self.assertEqual(cases[0]["truth"]["items"][0][1], "47")

    def test_extra_root_adds_cases(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as ex:
            make_state(Path(td))
            c1 = Path(ex) / "caseA"
            c1.mkdir()
            jpg(c1 / "a.jpg", (9, 9, 9))
            (c1 / "truth.json").write_text(json.dumps({"plate": "AJMAN-B-90001", "driver": "A B", "items": ["Excavator: 1"]}))
            (Path(ex) / "no_truth").mkdir()
            jpg(Path(ex) / "no_truth" / "a.jpg", (5, 5, 5))
            cases = B.build_cases(Path(td), [ex])
        self.assertEqual(sorted(c["tier"] for c in cases), ["extra", "issued"])
        extra = next(c for c in cases if c["tier"] == "extra")
        self.assertIn("plant", extra["tags"])

    def test_max_cases(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as ex:
            make_state(Path(td))
            for i in range(5):
                d = Path(ex) / f"c{i}"
                d.mkdir()
                jpg(d / "a.jpg", (i * 30, 4, 4))
                (d / "truth.json").write_text(json.dumps({"plate": "DUBAI-C-1000%d" % i, "items": ["Pipe: 2"]}))
            self.assertEqual(len(B.build_cases(Path(td), [ex], max_cases=3)), 3)


class TestCompareGrade(unittest.TestCase):
    truth = B._truth(SECRET_PLATE, SECRET_DRIVER, [f"{SECRET_ITEM} (3.00m): 47"])

    def got(self, d):
        return B.draft_view({"plate": d["plate"], "driver": d["driver"], "material": d["material"]})

    def test_all_match(self):
        self.assertEqual(set(B.compare(self.truth, self.got(FakeEngine().read([]))).values()), {"match"})

    def test_differ_and_empty(self):
        cmp = B.compare(self.truth, self.got(FakeEngine(number="48272", driver="").read([])))
        self.assertEqual(cmp["plate_number"], "differ")
        self.assertEqual(cmp["driver"], "empty")
        self.assertEqual(cmp["plate_emirate"], "match")

    def test_grade_only_asks_for_differences_and_defaults_to_wrong(self):
        got = self.got(FakeEngine(number="48272").read([]))
        cmp = B.compare(self.truth, got)
        asked = []
        self.assertEqual(B.grade(lambda p: asked.append(p) or {"plate_number": "wrong"}, self.truth, got, cmp),
                         {"plate_number": "wrong"})
        self.assertEqual(len(asked), 1)
        self.assertEqual(B.grade(lambda p: None, self.truth, got, cmp), {"plate_number": "wrong"})
        self.assertEqual(B.grade(lambda p: {"plate_number": "nonsense"}, self.truth, got, cmp), {"plate_number": "wrong"})
        self.assertEqual(B.grade(lambda p: 1 / 0, self.truth, got, cmp), {"plate_number": "wrong"})
        same = B.compare(self.truth, self.got(FakeEngine().read([])))
        self.assertEqual(B.grade(lambda p: self.fail("no call without a difference"), self.truth, got, same), {})


class TestMaterialMeaning(unittest.TestCase):
    def test_grader_is_told_to_judge_material_by_meaning_and_qty_by_numbers(self):
        self.assertIn("by MEANING", B.GRADE_PROMPT)
        self.assertIn('"Excavator" and "Excavator (Hyundai R220LC-7)" are equivalent', B.GRADE_PROMPT)
        self.assertIn("wrong ONLY if the numbers differ", B.GRADE_PROMPT)

    def test_excavator_vs_excavator_with_model_goes_to_the_grader_not_decided_by_name(self):
        truth = B._truth("DUBAI-C-1234", "", ["Excavator: 1"])
        got = {"items": [("excavator hyundai r220lc-7", "1")]}
        cmp = B.compare(truth, got)
        self.assertEqual(cmp["material_items"], "differ")        # not an exact match: the grader decides
        self.assertEqual(cmp["material_qty"], "match")          # the numbers agree
        self.assertEqual(B.grade(lambda p: {"material_items": "equivalent"}, truth, got, cmp),
                         {"material_items": "equivalent"})

    def test_qty_compares_numbers_whatever_the_names(self):
        truth = B._truth("", "", ["Waler beam: 47", "Plywood: 5"])
        self.assertEqual(B.compare(truth, {"items": [("beam", "5"), ("ply", "47")]})["material_qty"], "match")
        self.assertEqual(B.compare(truth, {"items": [("beam", "47"), ("ply", "6")]})["material_qty"], "differ")
        self.assertEqual(B.compare(truth, {"items": []})["material_qty"], "empty")


class TestMaterialSources(unittest.TestCase):
    """Material is scored in two separate groups, neither excluded: text_truth and photo_only."""

    def test_source_per_case_and_caption_stand_in_only_for_typed_material(self):
        typed = B._truth("DUBAI-C-1", "", ["Pipe: 2", "Beam: 3"])
        self.assertEqual(B.tags_of(typed, False)[2], "material_text")
        cases = {"typed": {"tags": B.tags_of(typed, False), "truth": typed},
                 "list": {"tags": B.tags_of(typed, True), "truth": typed},
                 "vehicle": {"tags": B.tags_of(B._truth("DUBAI-C-1", "", ["Excavator: 1"]), False),
                             "truth": B._truth("DUBAI-C-1", "", ["Excavator: 1"])}}
        self.assertEqual({k: B.material_source(c["tags"]) for k, c in cases.items()},
                         {"typed": "text_truth", "list": "text_truth", "vehicle": "photo_only"})
        self.assertEqual(B.caption_of(cases["typed"]), "Pipe: 2\nBeam: 3")
        self.assertEqual(B.caption_of(cases["list"]), "")           # the list photo is the input, no caption
        self.assertEqual(B.caption_of(cases["vehicle"]), "")

    def test_run_engine_hands_the_caption_to_the_engine_and_scores_every_case(self):
        seen = []

        class E:
            def read(self, paths, text="", today=None):
                seen.append(text)
                return None
        truth = B._truth("DUBAI-C-1", "", ["Pipe: 2"])
        cases = [{"paths": [1], "truth": truth, "tags": ["no_list_photo", "non_plant", "material_text"], "caption": "Pipe: 2",
                  "material_source": "text_truth", "tier": "chat"},
                 {"paths": [1], "truth": truth, "tags": ["no_list_photo", "non_plant", "no_material_text"], "caption": "",
                  "material_source": "photo_only", "tier": "chat"}]
        rows = B.run_engine("local", E(), cases, log=lambda m: None)
        self.assertEqual(seen, ["Pipe: 2", ""])
        self.assertTrue(all("material_items" in r["cmp"] for r in rows))        # neither group is left out
        s = B.summarise(cases, rows)
        self.assertEqual(s["by_material_source"]["text_truth"]["cases"], 1)
        self.assertEqual(s["by_material_source"]["photo_only"]["cases"], 1)
        self.assertEqual(s["by_material_source"]["text_truth"]["fields"]["material_items"]["n"], 1)
        self.assertEqual(s["by_material_source"]["photo_only"]["fields"]["material_items"]["n"], 1)
        self.assertEqual(set(s["by_material_source"]["photo_only"]["fields"]), {"material_items", "material_qty"})

    def test_build_cases_sets_source_and_caption_and_report_counts_both_groups(self):
        with tempfile.TemporaryDirectory() as td:
            make_state(Path(td))
            cases = B.build_cases(Path(td))
            self.assertEqual({c["material_source"] for c in cases}, {"text_truth"})      # the synthetic case has a list photo
            rep = json.loads(B.write_report(Path(td), cases, {"x": B.run_engine("x", FakeEngine(), cases, log=lambda m: None)},
                                            False, date(2026, 11, 25)).read_text())
        self.assertEqual((rep["material_text_truth_cases"], rep["material_photo_only_cases"]), (1, 0))


class TestTiersAndTiming(unittest.TestCase):
    def test_summary_has_per_tier_fields_and_timing_by_set_size(self):
        cases = [{"tier": "issued", "tags": ["a"], "paths": [1] * 7}, {"tier": "approved_draft", "tags": ["a"], "paths": [1]}]
        rows = [{"ok": True, "seconds": 100.0, "photos": 7, "cmp": {"plate_number": "match"}, "grade": {}},
                {"ok": True, "seconds": 20.0, "photos": 1, "cmp": {"plate_number": "differ"}, "grade": {"plate_number": "wrong"}}]
        s = B.summarise(cases, rows)
        self.assertEqual(s["by_tier"]["issued"]["fields"]["plate_number"]["accuracy"], 1.0)
        self.assertEqual(s["by_tier"]["approved_draft"]["fields"]["plate_number"]["wrong"], 1)
        self.assertEqual((s["seconds_median_6plus_photos"], s["seconds_median_under_6_photos"]), (100.0, 20.0))

    def test_approved_draft_truth_is_its_own_tier(self):
        with tempfile.TemporaryDirectory() as td:
            c = Path(td) / "c1"
            c.mkdir()
            jpg(c / "a.jpg", (7, 7, 7))
            (c / "truth.json").write_text(json.dumps({"plate": "DUBAI-C-1234", "items": ["Pipe: 2"], "source": "chat",
                                                      "tier": "approved_draft"}))
            self.assertEqual(B.extra_cases(Path(td))[0]["tier"], "approved_draft")


class TestReportHasNoValues(unittest.TestCase):
    def test_report_and_stdout_hold_counts_only(self):
        out = []
        with tempfile.TemporaryDirectory() as td:
            make_state(Path(td))
            cases = B.build_cases(Path(td))
            rows = B.run_engine("claude", FakeEngine(number="48272"), cases, lambda p: {"plate_number": "wrong"},
                                log=out.append)
            path = B.write_report(Path(td), cases, {"claude": rows}, True, date(2026, 11, 25))
            B.print_summary({"claude": rows}, cases, log=out.append)
            text = path.read_text()
            self.assertEqual(path.name, "report_2026-11-25.json")
            self.assertEqual(path.parent, Path(td) / "bench" / "gatepass")
        blob = text + "\n".join(out)
        for secret in (SECRET_PLATE, SECRET_DRIVER, SECRET_ITEM, "48271", "48272", "p1.jpg", "GP-9001", "req1"):
            self.assertNotIn(secret, blob)
        rep = json.loads(text)
        f = rep["engines"]["claude"]["fields"]
        self.assertEqual(f["plate_number"]["wrong"], 1)
        self.assertEqual(f["plate_emirate"]["match"], 1)
        self.assertEqual(f["plate_number"]["accuracy"], 0.0)
        self.assertEqual(rep["engines"]["claude"]["by_tag"]["list_photo"]["plate_number"]["n"], 1)

    def test_a_failed_read_counts_as_empty_everywhere(self):
        class Down:
            def read(self, *a):
                raise RuntimeError("x")
        with tempfile.TemporaryDirectory() as td:
            make_state(Path(td))
            cases = B.build_cases(Path(td))
            rows = B.run_engine("local", Down(), cases, log=lambda m: None)
        self.assertFalse(rows[0]["ok"])
        self.assertEqual(set(rows[0]["cmp"].values()), {"empty"})


class TestPacerAndLive(unittest.TestCase):
    def test_pacer_spaces_calls(self):
        t = [0.0]
        slept = []
        p = B.Pacer(10, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
        f = p.wrap(lambda: "ok")
        f()
        t[0] += 3
        f()
        self.assertEqual(slept, [7.0])

    def test_live_case_reports_booleans_only(self):
        with tempfile.TemporaryDirectory() as td:
            w = Path(td) / "gatepass" / "work" / "reqX"
            w.mkdir(parents=True)
            jpg(w / "a.jpg", (3, 3, 3))
            ts = time.mktime((2026, 11, 25, 9, 32, 0, 0, 0, -1))
            os.utime(w / "a.jpg", (ts, ts))
            jpg(w / "old.jpg", (4, 4, 4))
            old = time.mktime((2026, 11, 19, 9, 0, 0, 0, 0, -1))
            os.utime(w / "old.jpg", (old, old))
            seen = []

            class E:
                def read(self, paths, text, today):
                    seen.append(len(paths))
                    return S.finalize(S.validate({
                        "photos": [], "plate": {"emirate": "DUBAI", "code": "C", "number": "12345", "source": "mulkiya",
                                                "emirate_basis": "card_issue_place"},
                        "vehicle": {"type": "Excavator", "make": "Hyundai", "model": "R220LC-7", "is_plant": True},
                        "driver": {"name": "", "source": "none"}, "material": [], "material_basis": "none",
                        "uncertain": [], "expiry": {"mulkiya": "", "licence": "", "eid": ""}}))
            out = B.live_case(Path(td), "2026-11-25", E(), log=lambda m: None)
            self.assertFalse(B.live_case(Path(td), "2026-01-01", E(), log=lambda m: None)["found"])
        self.assertEqual(seen, [1])
        self.assertEqual(set(out), {"found", "photos", "read", "seconds", "plate_with_emirate", "material_is_excavator"})
        self.assertTrue(out["plate_with_emirate"] and out["material_is_excavator"])


if __name__ == "__main__":
    unittest.main()
