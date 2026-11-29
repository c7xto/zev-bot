"""The legacy bot's carried-over gate pass rules as pure functions (synthetic inputs)."""
from __future__ import annotations

import datetime as _dt
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.gatepass import rules
from tests.fixtures.gatepass_synthetic import card_image, truck_photo

TODAY = _dt.date(2026, 11, 9)


class TestPassType(unittest.TestCase):
    def test_material_words(self):
        for t in ("gate pass please", "material pass for the truck", "exit pass", "Material Exit Pass", "GATEPASS"):
            self.assertEqual(rules.detect_pass_type(t), rules.MATERIAL_EXIT, t)

    def test_access_words_only_with_nothing_leaving(self):
        for t in ("access pass for new driver", "site access", "please register this driver", "gate access pass"):
            self.assertEqual(rules.detect_pass_type(t), rules.GATE_ACCESS, t)
            self.assertEqual(rules.detect_pass_type(t, items_leaving=True), rules.MATERIAL_EXIT, t)

    def test_default_is_material_exit(self):
        self.assertEqual(rules.detect_pass_type(""), rules.MATERIAL_EXIT)
        self.assertEqual(rules.detect_pass_type("truck photos attached"), rules.MATERIAL_EXIT)


class TestQuantities(unittest.TestCase):
    def test_house_style_numbers_never_change(self):
        self.assertEqual(rules.format_items([{"name": "ledger 1.7", "quantity": "680"}]), ["Ledger (1.70m): 680"])
        self.assertEqual(rules.format_item("cuplock 2.5", "88"), "Cuplock (2.50m): 88")
        self.assertEqual(rules.format_item("standard 2.5", "700"), "Standard (2.5m): 700")
        self.assertEqual(rules.format_item("ledger 1.756", "3"), "Ledger (1.756m): 3")      # never rounded
        self.assertEqual(rules.format_item("5 power floats"), "5 Power floats")
        self.assertEqual(rules.format_item("polythene sheet", "2 rolls"), "Polythene sheet: 2 rolls")
        self.assertEqual(rules.format_item("doka", "1,000"), "Doka: 1,000")

    def test_missing_quantity_is_name_only(self):
        for q in (None, "", "  ", "-", "?", "n/a", "not stated", "quantity not stated", "Not mentioned", "unknown"):
            self.assertEqual(rules.format_item("scrap rebar", q), "Scrap rebar", repr(q))
        self.assertEqual(rules.format_items([{"name": "forklift"}, {"name": "blocks", "quantity": "40"}]),
                         ["1) Forklift", "2) Blocks: 40"])

    def test_never_quantity_not_stated(self):
        for name in ("Scrap rebar (quantity not stated)", "Scrap rebar - qty not given", "Scrap rebar, quantity unknown",
                     "Scrap rebar (no quantity given)", "Scrap rebar without quantity", "Scrap rebar quantity missing"):
            out = rules.format_item(name)
            self.assertEqual(out, "Scrap rebar", name)
            self.assertFalse(rules.contains_banned(out))
        self.assertTrue(rules.contains_banned("Item: quantity not stated"))
        self.assertTrue(rules.contains_banned("الكمية غير مذكورة"))
        self.assertFalse(rules.contains_banned("Ledger (1.70m): 680"))
        self.assertEqual(rules.format_items([{"name": "(quantity not stated)"}]), [])

    def test_no_count_is_ever_invented(self):
        out = " ".join(rules.format_items([{"name": "scrap rebar"}, {"name": "forklift", "quantity": None}]))
        for bad in ("1 No", "1 truck load", "1 load", ": 1"):
            self.assertNotIn(bad, out)


class TestExpiry(unittest.TestCase):
    def test_findings(self):
        f = rules.expiry_findings({"dl": "01/01/2026", "vl": "20/11/2026", "eid": "2030-01-01", "mulkiya": "bad"}, TODAY)
        kinds = {(x["doc"], x["kind"]) for x in f}
        self.assertEqual(kinds, {("licence", "expired"), ("vehicle_registration", "soon"),
                                 ("vehicle_registration", "unreadable")})

    def test_warn_policy(self):
        w, blocked = rules.expiry_decision(rules.expiry_findings({"dl": "03/08/2026"}, TODAY), "warn")
        self.assertFalse(blocked)
        self.assertEqual(w, ["WARNING: driving licence expired on 3 Aug 2026"])

    def test_block_policy_only_for_licence_and_registration(self):
        _, blocked = rules.expiry_decision(rules.expiry_findings({"vl": "01/09/2026"}, TODAY), "block")
        self.assertTrue(blocked)
        w, blocked = rules.expiry_decision(rules.expiry_findings({"eid": "01/09/2026"}, TODAY), "block")
        self.assertFalse(blocked)
        self.assertEqual(w, ["WARNING: Emirates ID expired on 1 Sep 2026"])
        _, blocked = rules.expiry_decision(rules.expiry_findings({"dl": "20/11/2026"}, TODAY), "block")
        self.assertFalse(blocked)                                         # expiring soon is a note, not a block


class TestMissingLine(unittest.TestCase):
    def test_one_short_line_at_most_three(self):
        line = rules.missing_line(["plate or driver name", "material items", "vehicle type", "photos", "material items"])
        self.assertEqual(line, "🚚 Which plate or driver?\n📦 What material and quantity?\n🚛 Which vehicle type?")
        self.assertEqual(rules.missing_line(["material items"]), "📦 What material and quantity?")
        self.assertEqual(rules.missing_line([]), "")


class TestPhotos(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gp_rules_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sharp_bright_beats_blurry_dark_and_plate_bonus(self):
        truck_photo(self.tmp / "s.jpg", (1200, 900), sharp=True)
        truck_photo(self.tmp / "b.jpg", (1200, 900), sharp=False, brightness=0.3)
        self.assertGreater(rules.photo_score(self.tmp / "s.jpg"), rules.photo_score(self.tmp / "b.jpg"))
        self.assertAlmostEqual(rules.photo_score(self.tmp / "b.jpg", True) - rules.photo_score(self.tmp / "b.jpg"), 15, 1)

    def test_photo_score_does_not_touch_the_file(self):
        card_image(self.tmp / "c.jpg", "X")
        before = (rules.sha256_file(self.tmp / "c.jpg"), (self.tmp / "c.jpg").stat().st_mtime_ns)
        rules.photo_score(self.tmp / "c.jpg")
        self.assertEqual(before, (rules.sha256_file(self.tmp / "c.jpg"), (self.tmp / "c.jpg").stat().st_mtime_ns))

    def test_plan(self):
        ph = [{"id": "a", "sha256": "1", "score": 40}, {"id": "b", "sha256": "2", "score": 80},
              {"id": "b2", "sha256": "2", "score": 80}, {"id": "card", "sha256": "3", "score": 99, "card": True},
              {"id": "c", "sha256": "4", "score": 10}, {"id": "d", "sha256": "5", "score": 20},
              {"id": "e", "sha256": "6", "score": 30}]
        plan = rules.plan_photos(ph)
        self.assertEqual(plan["page1"], "b")                              # best truck+load photo on page 1
        self.assertEqual(plan["page2"], ["a", "e", "d"])                  # the rest on page 2 (3 slots)
        self.assertEqual(plan["unused"], ["c"])
        self.assertEqual(plan["duplicates"], ["b2"])                      # same picture appears once
        self.assertEqual(plan["cards"], ["card"])                         # a card photo is never the truck photo
        self.assertEqual(rules.plan_photos(ph, preferred="e")["page1"], "e")
        self.assertIsNone(rules.plan_photos([])["page1"])


if __name__ == "__main__":
    unittest.main()
