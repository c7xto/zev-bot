"""Driver resolution and registry loading (synthetic registry only)."""
from __future__ import annotations

import json
import unittest

from zevbot.gatepass import registry as R
from zevbot.gatepass.resolve import parse_plate, resolve
from tests.fixtures.gatepass_synthetic import DRIVERS, GatepassEnv


class ResolveCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = GatepassEnv()
        cls.reg = R.load(cls.env.registry_dir, cls.env.cards_dir)

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def found(self, plate=None, name=None, source="text"):
        res = resolve(self.reg, plate, name, plate_source=source)
        self.assertEqual(res["status"], "found", res)
        return res


class TestPlateNormalisation(ResolveCase):
    def test_formats_and_ocr_confusions(self):
        for text in ("DUBAI-Z-90001", "dubai z 90001", "DXB Z 90001", "dxb-z-9OOO1", "Z9OOO1", "z 9OOOl".replace("l", "I"),
                     "DUBAI Z 90OO1", "plate no 90001"):
            self.assertEqual(self.found(text)["driver_key"], "ALPHA TESTER", text)

    def test_parse(self):
        p = parse_plate("SHJ 7 90002")
        self.assertEqual((p.emirate, p.code, p.number), ("SHARJAH", "7", "90002"))
        self.assertEqual(parse_plate("abu dhabi 1OO23").display(), "ABU DHABI-10023")
        self.assertIsNone(parse_plate("no number here"))
        self.assertEqual(parse_plate("٩٠٠٠١").number, "90001")

    def test_emirate_or_code_conflict_is_not_a_match(self):
        res = resolve(self.reg, "SHARJAH Z 90001")
        self.assertEqual(res["status"], "not_found")
        self.assertEqual(res["candidates"][0]["name"], "ALPHA TESTER")       # offered, never taken
        self.assertEqual(resolve(self.reg, "DUBAI A 90001")["status"], "not_found")


class TestByPlate(ResolveCase):
    def test_shared_plate_takes_latest_pass_without_question(self):
        res = self.found("SHARJAH 7 90002")
        self.assertEqual(res["driver_key"], "CHARLIE DEMO")                  # last pass 2026-10-15 > 2026-09-01
        self.assertTrue(res["shared"])
        self.assertIsNone(res["question"])
        self.assertTrue(any("latest pass" in e for e in res["evidence"]))

    def test_shared_plate_with_equal_dates_is_ambiguous(self):
        res = resolve(self.reg, "DUBAI K 90006")
        self.assertEqual(res["status"], "ambiguous")
        self.assertEqual({c["name"] for c in res["candidates"]}, {"INDIA TIE", "JULIET TIE"})
        self.assertTrue(res["question"])

    def test_number_only_matching_two_emirates_is_ambiguous(self):
        res = resolve(self.reg, "90003")
        self.assertEqual(res["status"], "ambiguous")
        self.assertIn("Dubai or Sharjah", res["question"])
        self.assertEqual(self.found("DUBAI 90003")["driver_key"], "DELTA EXAMPLE")

    def test_unknown_plate_not_found_with_closest_candidates(self):
        res = resolve(self.reg, "DUBAI Z 90011")                              # one digit off
        self.assertEqual(res["status"], "not_found")
        self.assertIsNone(res["driver_key"])
        self.assertEqual(res["candidates"][0]["name"], "ALPHA TESTER")
        self.assertIn("one digit off", res["candidates"][0]["why"])
        self.assertEqual(res["missing"], ["driver name"])
        self.assertTrue(all("contact" not in c for c in res["candidates"]))
        self.assertEqual(resolve(self.reg, "77777")["candidates"], [])

    def test_old_plate_is_found_with_a_warning(self):
        res = self.found("DUBAI M 90009")
        self.assertEqual(res["driver_key"], "KILO OLDPLATE")
        self.assertTrue(any("older plate" in w for w in res["warnings"]))


class TestByName(ResolveCase):
    def test_name_alias_and_partial(self):
        self.assertEqual(self.found(name="alpha tester")["driver_key"], "ALPHA TESTER")
        self.assertEqual(self.found(name="Chuck")["driver_key"], "CHARLIE DEMO")
        res = self.found(name="driver foxtrot")
        self.assertEqual(res["driver_key"], "FOXTROT EXPIRED")
        self.assertTrue(res["warnings"])                                     # partial name: say so

    def test_two_drivers_same_alias_is_ambiguous(self):
        res = resolve(self.reg, None, "hotel")
        self.assertEqual(res["status"], "ambiguous")
        self.assertEqual(len(res["candidates"]), 2)

    def test_fuzzy_name_is_a_question_never_a_pick(self):
        res = resolve(self.reg, None, "ALPHA TESTR")
        self.assertEqual(res["status"], "ambiguous")
        self.assertIsNone(res["driver_key"])
        self.assertIn("ALPHA TESTER", res["question"])

    def test_unknown_name(self):
        res = resolve(self.reg, None, "zzz qqq")
        self.assertEqual(res["status"], "not_found")

    def test_nothing_given(self):
        res = resolve(self.reg, None, "")
        self.assertEqual((res["status"], res["missing"]), ("needs_input", ["plate or driver name"]))


class TestPlateAndName(ResolveCase):
    def test_agree(self):
        res = self.found("DXB Z 90001", "alpha tester")
        self.assertIn("the name agrees with the plate", res["evidence"])

    def test_name_picks_within_shared_plate(self):
        self.assertEqual(self.found("SHARJAH 7 90002", "bravo sample")["driver_key"], "BRAVO SAMPLE")
        self.assertEqual(self.found("DUBAI K 90006", "juliet tie")["driver_key"], "JULIET TIE")

    def test_disagree_is_ambiguous(self):
        res = resolve(self.reg, "DUBAI Z 90001", "delta example")
        self.assertEqual(res["status"], "ambiguous")
        self.assertIn("Which driver", res["question"])

    def test_typed_plate_not_on_record_is_used_with_warning(self):
        res = self.found("DUBAI X 12121", "alpha tester")
        self.assertEqual(res["plate"], "DUBAI-X-12121")
        self.assertTrue(any("not on record" in w for w in res["warnings"]))
        res = self.found("DUBAI X 12121", "alpha tester", source="ocr")     # an OCR plate never overrides
        self.assertEqual(res["plate"], "DUBAI-Z-90001")


class TestRegistryLoader(unittest.TestCase):
    def setUp(self):
        self.env = GatepassEnv()

    def tearDown(self):
        self.env.close()

    def write(self, data):
        (self.env.registry_dir / "drivers.json").write_text(json.dumps(data), encoding="utf-8")

    def test_loads_and_indexes(self):
        reg = R.load(self.env.registry_dir, self.env.cards_dir)
        self.assertEqual(len(reg), len(DRIVERS))
        self.assertEqual(len(reg.card_paths("ALPHA TESTER")), 6)
        self.assertEqual(reg.last_pass("ALPHA TESTER"), "2026-10-20")
        self.assertNotIn("ALPHA", repr(reg))
        self.assertIsNone(reg.card_dir("../registry"))

    def test_schema_errors_are_clear_and_carry_no_values(self):
        bad = {"SECRET NAME": {"name": "SECRET NAME", "passes": "three", "contact": 500000009, "aliases": "x"},
               "OTHER": {"plate": "DUBAI-Z-90001"}}
        self.write(bad)
        with self.assertRaises(R.RegistryError) as cm:
            R.load(self.env.registry_dir)
        msg = str(cm.exception)
        for part in ("record 1: 'passes' must be an integer", "'contact' must be a string",
                     "'aliases' must be a list", "record 2: 'name' is required"):
            self.assertIn(part, msg)
        for leak in ("SECRET", "500000009", "three", "90001"):
            self.assertNotIn(leak, msg)

    def test_unreadable_files(self):
        (self.env.registry_dir / "drivers.json").write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(R.RegistryError, "not valid UTF-8 JSON"):
            R.load(self.env.registry_dir)
        self.write([1, 2])
        with self.assertRaisesRegex(R.RegistryError, "must be an object"):
            R.load(self.env.registry_dir)
        (self.env.registry_dir / "drivers.json").unlink()
        with self.assertRaisesRegex(R.RegistryError, "file not found"):
            R.load(self.env.registry_dir)

    def test_history_schema(self):
        (self.env.registry_dir / "history_passes.json").write_text(json.dumps([{"imgs": "7"}]), encoding="utf-8")
        with self.assertRaisesRegex(R.RegistryError, "row 1: 'imgs' must be an integer"):
            R.load(self.env.registry_dir)


if __name__ == "__main__":
    unittest.main()
