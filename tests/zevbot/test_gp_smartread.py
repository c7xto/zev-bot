"""The smart read (branch 1, not wired): strict Draft schema, validation / normalisation, the plant rule, the OCR cross-check,
the cache, the engines, and the multi-photo stream-json call. Synthetic images and canned JSON only; no live call."""
from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from zevbot import llm
from zevbot.llm import JsonCall
from zevbot.gatepass import smartread as S

AUTH_OK = lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"}   # noqa: E731
TODAY = date(2026, 11, 25)


def jpg(path: Path, size=(2400, 1200), colour=(120, 90, 60)) -> Path:
    from PIL import Image
    Image.new("RGB", size, colour).save(path, "JPEG")
    return path


def draft_json(**over) -> dict:
    d = {"photos": [{"index": 1, "kind": "truck", "faces": []}, {"index": 2, "kind": "mulkiya", "faces": ["vl_front"]}],
         "plate": {"emirate": "DUBAI", "code": "C", "number": "12345", "source": "mulkiya", "emirate_basis": "card_issue_place"},
         "vehicle": {"type": "Excavator", "make": "Hyundai", "model": "R220LC-7", "is_plant": True},
         "driver": {"name": "Alpha Bravo Tester", "source": "licence"},
         "material": [], "material_basis": "none", "uncertain": [], "expiry": {"mulkiya": "28/06/2027", "licence": "", "eid": ""}}
    d.update(over)
    return d


def stream(result: dict, key_source="none") -> str:
    ev = [{"type": "system", "subtype": "init", "apiKeySource": key_source},
          {"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(result)}]
    return "\n".join(json.dumps(e) for e in ev)


class TestValidate(unittest.TestCase):
    def test_a_good_answer_is_normalised(self):
        d = S.validate(draft_json())
        self.assertEqual(d["plate"]["display"], "DUBAI-C-12345")
        self.assertEqual(d["driver"], {"name": "ALPHA BRAVO TESTER", "source": "licence"})
        self.assertEqual(d["expiry"]["mulkiya"], "28/06/2027")
        self.assertEqual(d["material"], [])
        self.assertEqual(d["material_basis"], "none")

    def test_not_the_schema_is_none(self):
        self.assertIsNone(S.validate(None))
        self.assertIsNone(S.validate({}))
        bad = draft_json()
        del bad["plate"]
        self.assertIsNone(S.validate(bad))
        self.assertIsNone(S.validate(draft_json(material_basis="because")))
        self.assertIsNone(S.validate(draft_json(photos=[{"index": 1, "kind": "lorry", "faces": []}])))
        self.assertIsNone(S.validate(draft_json(vehicle={"type": "x", "make": "", "model": "", "is_plant": "yes"})))
        self.assertIsNone(S.validate(draft_json(material=["steel"])))
        self.assertIsNone(S.validate(draft_json(plate={"emirate": "MARS", "code": "", "number": "123", "source": "none",
                                                       "emirate_basis": "unknown"})))

    def test_plate_goes_through_parse_plate(self):
        d = S.validate(draft_json(plate={"emirate": "RAS AL KHAIMAH", "code": "a", "number": "9OOO1", "source": "truck_photo",
                                         "emirate_basis": "plate_design"}))
        self.assertEqual(d["plate"]["number"], "90001")                       # O/0 slip folded
        self.assertEqual(d["plate"]["emirate"], "RAK")
        self.assertEqual(d["plate"]["display"], "RAK-A-90001")

    def test_a_number_that_is_not_digits_is_emptied_and_noted(self):
        d = S.validate(draft_json(plate={"emirate": "DUBAI", "code": "C", "number": "12 PINK", "source": "truck_photo",
                                         "emirate_basis": "plate_design"}))
        self.assertEqual(d["plate"]["number"], "")
        self.assertIn("plate_number_unreadable", d["uncertain"])
        self.assertEqual(S.missing(d), ["material", "plate"])

    def test_missing_emirate_is_flagged_not_blocked(self):
        d = S.validate(draft_json(plate={"emirate": "", "code": "", "number": "55158", "source": "mulkiya",
                                         "emirate_basis": "unknown"}))
        self.assertEqual(d["plate"]["display"], "55158")
        self.assertIn("plate_emirate_unknown", d["uncertain"])

    def test_bad_dates_and_names_are_cleaned(self):
        d = S.validate(draft_json(driver={"name": " ali  khan 123 ", "source": "text"},
                                  expiry={"mulkiya": "next year", "licence": "01-02-2028", "eid": ""}))
        self.assertEqual(d["driver"]["name"], "ALI KHAN")
        self.assertEqual(d["expiry"]["mulkiya"], "")
        self.assertEqual(d["expiry"]["licence"], "01-02-2028")

    def test_material_qty_forms(self):
        d = S.validate(draft_json(material=[{"item": "Waler beam 3.00m", "qty": 47, "unit": "PCS"},
                                            {"item": "Plywood", "qty": None, "unit": ""}, {"item": "", "qty": 1, "unit": ""}],
                                  material_basis="text"), "waler beam 3.00m x47, plywood")
        self.assertEqual(d["material"], [{"item": "Waler beam 3.00m", "qty": "47", "unit": "pcs"},
                                         {"item": "Plywood", "qty": None, "unit": ""}])
        self.assertEqual(d["material_basis"], "text")
    def test_plant_words_in_the_type_set_is_plant(self):
        d = S.validate(draft_json(vehicle={"type": "wheel loader", "make": "", "model": "", "is_plant": False}))
        self.assertTrue(d["vehicle"]["is_plant"])

    def test_model_notes_are_fixed_codes_capped_and_deduped(self):
        d = S.validate(draft_json(uncertain=["plate_number", "Plate Number", "driver", "the plate is blurry, maybe 8",
                                             "see https://x.example", "vehicle", "expiry", "material", "photo_unclear"]))
        self.assertEqual(d["uncertain"], ["plate_number", "driver", "read_uncertain", "vehicle"])   # first 6 only
        self.assertTrue(all(u in S.MODEL_CODES or u == "read_uncertain" for u in d["uncertain"]))
        self.assertNotIn("blurry", " ".join(d["uncertain"]))


class TestVehicleAsItem(unittest.TestCase):
    """Owner, 25 Nov: material only from text / a list photo; otherwise the item is the vehicle itself, any vehicle."""

    def test_25_nov_live_case_mulkiya_excavator_no_text(self):
        """Dubai issue place, an excavator, no text: item 'Excavator (Hyundai R220LC-7): 1', plate DUBAI-C-<n>."""
        d = S.validate(draft_json(plate={"emirate": "DUBAI", "code": "C", "number": "20517", "source": "mulkiya",
                                         "emirate_basis": "card_issue_place"}, material=[], material_basis="none"))
        d = S.apply_vehicle_item_rule(d)
        self.assertEqual(S.material_lines(d), ["Excavator (Hyundai R220LC-7): 1"])
        self.assertEqual(d["material_basis"], "vehicle_is_material")
        self.assertEqual(d["plate"]["display"], "DUBAI-C-20517")
        self.assertIn("material_from_vehicle", d["uncertain"])
        self.assertEqual(S.missing(d), [])                       # nothing to ask

    def test_a_non_plant_vehicle_is_the_item_too(self):
        raw = draft_json(vehicle={"type": "pickup", "make": "TOYOTA", "model": "Hilux", "is_plant": False})
        d = S.finalize(S.validate(raw))
        self.assertEqual(S.material_lines(d), ["Pickup (Toyota Hilux): 1"])
        self.assertIn("material_from_vehicle", d["uncertain"])
        self.assertEqual(S.missing(d), [])

    def test_the_model_calling_the_vehicle_the_material_is_written_in_house_style(self):
        d = S.validate(draft_json(material=[{"item": "excavator", "qty": "1", "unit": ""}],
                                  material_basis="vehicle_is_material"))
        self.assertEqual(d["material"], [])                      # the code writes it, not the model
        self.assertEqual(S.material_lines(S.finalize(d)), ["Excavator (Hyundai R220LC-7): 1"])

    def test_material_from_the_text_is_kept_and_the_vehicle_is_not_the_item(self):
        raw = draft_json(material=[{"item": "Steel bars", "qty": "10", "unit": "pcs"}], material_basis="text")
        d = S.finalize(S.validate(raw, "10 steel bars"))
        self.assertEqual([i["item"] for i in d["material"]], ["Steel bars"])
        self.assertEqual(d["material_basis"], "text")
        self.assertNotIn("material_from_vehicle", d["uncertain"])

    def test_material_from_a_list_photo_is_kept_unflagged_with_a_material_list_photo(self):
        items = [{"item": "Pipe", "qty": "3", "unit": ""}]
        listed = draft_json(photos=[{"index": 1, "kind": "material_list", "faces": []}], material=items, material_basis="list_photo")
        d = S.finalize(S.validate(listed))
        self.assertEqual([i["item"] for i in d["material"]], ["Pipe"])
        self.assertEqual(d["material_basis"], "list_photo")
        self.assertNotIn("material_from_vehicle", d["uncertain"])
        self.assertNotIn("material_guessed_from_photo", d["uncertain"])

    def test_a_visible_load_is_named_and_flagged_please_check(self):
        """No text, no list: Claude checks the photos; a visible load becomes the material, flagged, never asked."""
        raw = draft_json(vehicle={"type": "Flatbed truck", "make": "", "model": "", "is_plant": False},
                         material=[{"item": "Steel bars", "qty": "10", "unit": "pcs"}], material_basis="load_photo")
        d = S.finalize(S.validate(raw))
        self.assertEqual([i["item"] for i in d["material"]], ["Steel bars"])
        self.assertEqual(d["material_basis"], "load_photo")
        self.assertIn("material_guessed_from_photo", d["uncertain"])
        self.assertNotIn("material_from_vehicle", d["uncertain"])
        self.assertEqual(S.missing(d), [])

    def test_an_unsupported_claim_is_relabelled_load_photo_and_flagged_not_discarded(self):
        items = [{"item": "Sand", "qty": None, "unit": ""}]
        # "text" with no text, "list_photo" with no list photo (photos here: truck, mulkiya), and no basis at all
        for basis, text in (("text", ""), ("text", "   "), ("list_photo", "caption"), ("none", "caption")):
            d = S.finalize(S.validate(draft_json(material=items, material_basis=basis), text))
            self.assertEqual([i["item"] for i in d["material"]], ["Sand"], (basis, text))
            self.assertEqual(d["material_basis"], "load_photo", (basis, text))
            self.assertIn("material_guessed_from_photo", d["uncertain"])
            self.assertNotIn("material_from_vehicle", d["uncertain"])

    def test_no_vehicle_and_no_material_is_the_only_time_it_is_unknown(self):
        d = S.finalize(S.validate(draft_json(vehicle={"type": "", "make": "", "model": "", "is_plant": False})))
        self.assertEqual(d["material"], [])
        self.assertEqual(S.missing(d), ["material"])
        self.assertNotIn("material_from_vehicle", d["uncertain"])

    def test_the_prompt_says_text_first_then_check_the_photos_then_the_vehicle(self):
        self.assertIn("CHECK THE PHOTOS", S.PROMPT)
        self.assertIn("load_photo", S.PROMPT)
        self.assertIn("Never ask", S.PROMPT)
        self.assertLess(S.PROMPT.index("request text says"), S.PROMPT.index("CHECK THE PHOTOS"))
        self.assertLess(S.PROMPT.index("CHECK THE PHOTOS"), S.PROMPT.index("writes the vehicle itself"))

    def test_claude_engine_flags_a_load_and_writes_the_vehicle_when_nothing_is_visible(self):
        load = draft_json(vehicle={"type": "Tipper truck", "make": "", "model": "", "is_plant": False},
                          material=[{"item": "Sand", "qty": None, "unit": ""}], material_basis="load_photo")
        with tempfile.TemporaryDirectory() as td:
            p = jpg(Path(td) / "a.jpg", (60, 40))
            d = S.ClaudeEngine(lambda *a, **k: load).read([p])
            self.assertIn("material_guessed_from_photo", d["uncertain"])
            empty = draft_json(vehicle={"type": "Tipper truck", "make": "", "model": "", "is_plant": False})
            d = S.ClaudeEngine(lambda *a, **k: empty).read([p])
        self.assertEqual(S.material_lines(d), ["Tipper Truck: 1"])
        self.assertIn("material_from_vehicle", d["uncertain"])
        self.assertNotIn("material_guessed_from_photo", d["uncertain"])

    def test_claude_engine_hands_the_text_to_validation(self):
        raw = draft_json(material=[{"item": "Plywood", "qty": "5", "unit": ""}], material_basis="text")
        with tempfile.TemporaryDirectory() as td:
            d = S.ClaudeEngine(lambda *a, **k: raw).read([jpg(Path(td) / "a.jpg", (60, 40))], "5 plywood")
        self.assertEqual([i["item"] for i in d["material"]], ["Plywood"])


class TestOwnerDecisions(unittest.TestCase):
    """A plant on a low-bed gets the low-bed driver from the licence."""

    def test_plant_on_a_lowbed_driver_from_the_licence_and_the_plant_is_the_item(self):
        raw = draft_json(vehicle={"type": "Excavator", "make": "Hyundai", "model": "R220LC-7", "is_plant": True,
                                  "on_lowbed": True},
                         driver={"name": "Low Bed Driver", "source": "licence"})
        d = S.finalize(S.validate(raw))
        self.assertTrue(d["vehicle"]["on_lowbed"])
        self.assertEqual(d["driver"], {"name": "LOW BED DRIVER", "source": "licence"})
        self.assertEqual(S.material_lines(d), ["Excavator (Hyundai R220LC-7): 1"])
        self.assertFalse([u for u in d["uncertain"] if u.startswith("lowbed")])

    def test_lowbed_driver_not_from_the_licence_or_missing_is_flagged(self):
        v = {"type": "Excavator", "make": "", "model": "", "is_plant": True, "on_lowbed": True}
        d = S.validate(draft_json(vehicle=v, driver={"name": "Typed Name", "source": "text"}))
        self.assertIn("lowbed_driver_not_from_licence", d["uncertain"])
        d = S.validate(draft_json(vehicle=v, driver={"name": "", "source": "none"}))
        self.assertIn("lowbed_driver_unknown", d["uncertain"])
        self.assertIn("low-bed", S.PROMPT)

    def test_on_lowbed_must_be_a_bool(self):
        self.assertIsNone(S.validate(draft_json(vehicle={"type": "x", "make": "", "model": "", "is_plant": True,
                                                          "on_lowbed": "yes"})))


class TestReviewFixes(unittest.TestCase):
    def test_code_notes_are_never_dropped_by_the_cap(self):
        d = S.validate(draft_json(uncertain=["plate_number", "plate_code", "driver", "vehicle", "expiry", "material"],
                                  plate={"emirate": "", "code": "", "number": "12 PINK", "source": "none", "emirate_basis": "unknown"}))
        d = S.crosscheck(d, {"ok": True, "truck": [{"number": "11111", "emirate": "", "code": ""}],
                             "card": {"number": "22222", "emirate": "", "code": ""}})
        d = S.finalize(d)
        for code in ("plate_number_unreadable", "plate_number_missing_ocr_truck", "plate_number_missing_ocr_card",
                     "material_from_vehicle", "plate_number", "material"):
            self.assertIn(code, d["uncertain"])
        self.assertLessEqual(len([u for u in d["uncertain"] if u in S.MODEL_CODES]), 6)

    def test_nan_and_infinity_are_a_schema_error(self):
        for bad in ('{"qty": NaN}', '{"qty": Infinity}', '{"qty": -Infinity}'):
            q = json.loads(bad)["qty"]
            self.assertIsNone(S.validate(draft_json(material=[{"item": "x", "qty": q, "unit": ""}], material_basis="text"), "x"))
        raw = draft_json()
        raw["photos"][0]["index"] = json.loads("NaN")
        self.assertIsNone(S.validate(raw))
        self.assertIsNone(S.validate(draft_json(vehicle={"type": "x", "make": "", "model": float("inf"), "is_plant": False})))

    def test_item_and_unit_lose_whatsapp_formatting_and_links(self):
        d = S.validate(draft_json(material=[{"item": "*Pipe* _big_ https://evil.example/x www.evil.example ~old~ `c` [l](u)",
                                             "qty": "2", "unit": "*pcs*"}], material_basis="text"), "pipes")
        it = d["material"][0]
        for ch in "*_~`[]<>|":
            self.assertNotIn(ch, it["item"] + it["unit"])
        self.assertNotIn("evil", it["item"])
        self.assertEqual(it["unit"], "pcs")
        self.assertIn("Pipe", it["item"])

    def test_make_reader_is_off_unless_enabled_is_exactly_true(self):
        self.assertIsNone(S.make_reader(None))
        self.assertIsNone(S.make_reader({}))
        self.assertIsNone(S.make_reader({"gatepass": {}}))
        self.assertIsNone(S.make_reader({"gatepass": {"smart_read": {}}}))
        self.assertIsNone(S.make_reader({"gatepass": {"smart_read": {"enabled": "yes"}}}))
        self.assertIsNone(S.make_reader({"gatepass": {"smart_read": False}}))
        self.assertIsInstance(S.make_reader({"gatepass": {"smart_read": {"enabled": True}}}), S.SmartReader)


class TestCrosscheck(unittest.TestCase):
    def setUp(self):
        self.d = S.validate(draft_json())

    def view(self, truck=(), card=None):
        return {"ok": True, "truck": [dict(zip(("number", "emirate", "code"), t)) for t in truck], "card": card}

    def test_agreement_adds_nothing(self):
        v = self.view([("12345", "DUBAI", "C")], {"number": "12345", "emirate": "DUBAI", "code": "C"})
        self.assertEqual(S.crosscheck(self.d, v)["uncertain"], [])

    def test_a_different_number_goes_to_uncertain_and_changes_nothing(self):
        out = S.crosscheck(self.d, self.view([("12346", "DUBAI", "C")]))
        self.assertIn("plate_number_differs_ocr_truck", out["uncertain"])
        self.assertEqual(out["plate"], self.d["plate"])

    def test_emirate_and_code_disagreements(self):
        out = S.crosscheck(self.d, self.view([], {"number": "12345", "emirate": "SHARJAH", "code": "D"}))
        self.assertIn("plate_emirate_differs_ocr_card", out["uncertain"])
        self.assertIn("plate_code_differs_ocr_card", out["uncertain"])

    def test_ocr_has_a_number_the_read_lacks(self):
        d = S.validate(draft_json(plate={"emirate": "", "code": "", "number": "", "source": "none", "emirate_basis": "unknown"}))
        self.assertIn("plate_number_missing_ocr_card", S.crosscheck(d, self.view([], {"number": "12345", "emirate": "", "code": ""}))["uncertain"])

    def test_no_view_or_ocr_down_is_a_no_op(self):
        self.assertIs(S.crosscheck(self.d, None), self.d)
        self.assertIs(S.crosscheck(self.d, {"ok": False}), self.d)

    def test_leading_zeros_do_not_disagree(self):
        self.assertEqual(S.crosscheck(self.d, self.view([("012345", "DUBAI", "C")]))["uncertain"], [])


class TestPhotos(unittest.TestCase):
    def test_at_most_12_distinct_photos_in_order(self):
        with tempfile.TemporaryDirectory() as td:
            paths = [jpg(Path(td) / f"{i}.jpg", (64 + i, 48)) for i in range(15)]
            dup = Path(td) / "dup.jpg"
            dup.write_bytes(paths[0].read_bytes())
            keep, shas = S.select_photos([paths[0], dup, *paths[1:], Path(td) / "gone.jpg"])
            self.assertEqual(keep, paths[:12])
            self.assertEqual(len(set(shas)), 12)

    def test_downscaled_long_side_is_1024_and_never_enlarged(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as td:
            big, small = jpg(Path(td) / "b.jpg", (4000, 2000)), jpg(Path(td) / "s.jpg", (800, 600))
            self.assertEqual(S.MAX_SIDE, 1024)
            self.assertEqual(max(Image.open(io.BytesIO(S.downscaled(big))).size), 1024)
            self.assertEqual(Image.open(io.BytesIO(S.downscaled(small))).size, (800, 600))


class FakeEngine:
    def __init__(self, name="claude", draft=None):
        self.name, self.draft, self.calls = name, draft, 0

    def read(self, paths, text="", today=None):
        self.calls += 1
        return None if self.draft is None else {**self.draft, "engine": self.name}


class TestReaderCache(unittest.TestCase):
    def test_cached_by_the_photo_shas_text_and_engines_and_in_order(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = jpg(Path(td) / "a.jpg", (60, 40), (1, 2, 3)), jpg(Path(td) / "b.jpg", (60, 40), (9, 8, 7))
            eng = FakeEngine(draft=S.validate(draft_json()))
            r = S.SmartReader([eng])
            first = r.read([a, b], "text")
            again = r.read([a, b], "text")
            self.assertEqual(eng.calls, 1)
            self.assertTrue(again["cached"] and "cached" not in first)
            r.read([b, a], "text")                            # another ORDER: the photo indexes differ, so a new read
            self.assertEqual(eng.calls, 2)
            r.read([a, b], "a different caption")             # another text is read again
            self.assertEqual(eng.calls, 3)
            r.read([a], "text")                               # another photo set too
            self.assertEqual(eng.calls, 4)

    def test_the_cache_hands_out_copies(self):
        with tempfile.TemporaryDirectory() as td:
            a = jpg(Path(td) / "a.jpg", (60, 40))
            r = S.SmartReader([FakeEngine(draft=S.validate(draft_json()))])
            first = r.read([a])
            first["uncertain"].append("tampered")
            first["plate"]["number"] = "00000"
            second = r.read([a])
            second["material"].append({"item": "x"})
            third = r.read([a])
        self.assertNotIn("tampered", third["uncertain"])
        self.assertEqual(third["plate"]["number"], "12345")
        self.assertEqual(third["material"], [])

    def test_an_offline_draft_is_never_cached(self):
        with tempfile.TemporaryDirectory() as td:
            a = jpg(Path(td) / "a.jpg", (60, 40))
            down, local = FakeEngine("claude", None), FakeEngine("local", {**S.validate(draft_json()), "offline": True})
            r = S.SmartReader([down, local])
            self.assertTrue(r.read([a])["offline"])
            r.read([a])
            self.assertEqual((down.calls, local.calls), (2, 2))    # asked again: Claude may be back
            down.draft = S.validate(draft_json())                  # Claude is back
            self.assertFalse(r.read([a]).get("offline"))
            self.assertEqual(r.read([a])["engine"], "claude")      # and THAT one is cached
            self.assertEqual(down.calls, 3)

    def test_photos_truncated_counts_distinct_readable_photos(self):
        with tempfile.TemporaryDirectory() as td:
            distinct = [jpg(Path(td) / f"{i}.jpg", (30 + i, 20), (i, 3, 3)) for i in range(13)]
            dup = Path(td) / "dup.jpg"
            dup.write_bytes(distinct[0].read_bytes())
            gone = Path(td) / "gone.jpg"
            eng = FakeEngine(draft=S.validate(draft_json()))
            # 12 distinct photos + a duplicate + a missing file: 14 paths, nothing is truncated
            out = S.SmartReader([eng]).read(distinct[:12] + [dup, gone])
            self.assertNotIn("photos_truncated", out["uncertain"])
            # 13 distinct photos: one is cut
            out = S.SmartReader([FakeEngine(draft=S.validate(draft_json()))]).read(distinct)
            self.assertIn("photos_truncated", out["uncertain"])
    def test_failed_read_is_not_cached_and_falls_to_the_next_engine(self):
        with tempfile.TemporaryDirectory() as td:
            a = jpg(Path(td) / "a.jpg", (60, 40))
            down, local = FakeEngine("claude", None), FakeEngine("local", S.validate(draft_json()))
            r = S.SmartReader([down, local])
            self.assertEqual(r.read([a])["engine"], "local")
            self.assertEqual((down.calls, local.calls), (1, 1))
            self.assertIsNone(S.SmartReader([FakeEngine("claude", None)]).read([a]))

    def test_prepass_disagreement_lands_in_uncertain(self):
        with tempfile.TemporaryDirectory() as td:
            a = jpg(Path(td) / "a.jpg", (60, 40))
            view = {"ok": True, "truck": [{"number": "99999", "emirate": "DUBAI", "code": "C"}], "card": None}
            out = S.SmartReader([FakeEngine(draft=S.validate(draft_json()))], prepass=lambda paths: view).read([a])
            self.assertIn("plate_number_differs_ocr_truck", out["uncertain"])

    def test_no_photos_is_none(self):
        self.assertIsNone(S.SmartReader([FakeEngine(draft=S.validate(draft_json()))]).read([]))


class TestClaudeEngine(unittest.TestCase):
    def test_reads_validates_and_applies_the_plant_rule(self):
        seen = []

        def images(prompt, paths, model=None, timeout_s=None, max_side=None):
            seen.append((prompt, list(paths), model))
            self.assertEqual(max_side, S.MAX_SIDE)
            return draft_json()
        with tempfile.TemporaryDirectory() as td:
            ps = [jpg(Path(td) / f"{i}.jpg", (60, 40)) for i in range(3)]
            d = S.ClaudeEngine(images).read(ps, "")
        self.assertEqual(S.material_lines(d), ["Excavator (Hyundai R220LC-7): 1"])
        self.assertEqual(d["engine"], "claude")
        self.assertEqual(seen[0][2], "sonnet")
        self.assertIn("3 photo(s)", seen[0][0])

    def test_one_retry_only_on_a_schema_error(self):
        answers = [{"nonsense": 1}, draft_json()]
        calls = []

        def images(prompt, paths, **kw):
            calls.append(prompt)
            return answers[len(calls) - 1]
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNotNone(S.ClaudeEngine(images).read([jpg(Path(td) / "a.jpg", (60, 40))]))
        self.assertEqual(len(calls), 2)
        self.assertIn("not valid", calls[1])

    def test_no_answer_is_not_retried(self):
        calls = []
        with tempfile.TemporaryDirectory() as td:
            out = S.ClaudeEngine(lambda *a, **k: calls.append(1)).read([jpg(Path(td) / "a.jpg", (60, 40))])
        self.assertIsNone(out)
        self.assertEqual(len(calls), 1)

    def test_two_schema_errors_give_none(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(S.ClaudeEngine(lambda *a, **k: {"x": 1}).read([jpg(Path(td) / "a.jpg", (60, 40))]))

    def test_an_exception_is_none(self):
        def boom(*a, **k):
            raise RuntimeError("down")
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(S.ClaudeEngine(boom).read([jpg(Path(td) / "a.jpg", (60, 40))]))


class TestLocalEngine(unittest.TestCase):
    """The OCR path with canned OCR lines (a mulkiya with a Dubai place of issue and no text)."""

    def lines_for(self, path):
        def L(t, c=0.95):
            return {"text": t, "confidence": c, "box": [0, 0, 10, 10], "height": 10.0}
        return [L("Vehicle License"), L("Traffic Plate No."), L("C 20517"), L("Place of Issue"), L("Dubai"),
                L("Exp. Date"), L("28/06/2027"), L("Veh. Type"), L("Excavator"), L("Chassis No."), L("Owner")]

    def test_offline_still_drafts_with_emirate_from_the_card_and_the_plant_rule(self):
        with tempfile.TemporaryDirectory() as td:
            a = jpg(Path(td) / "a.jpg", (60, 40))
            d = S.LocalEngine(self.lines_for).read([a], "", TODAY)
        self.assertIsNotNone(d)
        self.assertTrue(d["offline"])
        self.assertIn("read_offline", d["uncertain"])
        self.assertEqual(d["plate"]["display"], "DUBAI-C-20517")
        self.assertEqual(S.material_lines(d), ["Excavator: 1"])

    def test_text_material_is_parsed_by_the_rules(self):
        with tempfile.TemporaryDirectory() as td:
            a = jpg(Path(td) / "a.jpg", (60, 40))
            d = S.LocalEngine(lambda p: []).read([a], "Steel bar 12mm: 10", TODAY)
        self.assertEqual(d["material_basis"], "text")
        self.assertEqual(len(d["material"]), 1)

    def test_nothing_readable_is_still_a_draft_with_nothing_known(self):
        with tempfile.TemporaryDirectory() as td:
            d = S.LocalEngine(lambda p: []).read([jpg(Path(td) / "a.jpg", (60, 40))], "", TODAY)
        self.assertEqual(S.missing(d), ["material", "plate"])

    def test_vision_flag_fills_a_missing_plate_from_the_mulkiya(self):
        from zevbot.gatepass import docread
        raw = {"kind": "mulkiya", "faces": ["vl_front"], "unreadable": [], **{f: "" for f in docread.FIELDS},
               "plate_emirate": "SHARJAH", "plate_code": "3", "plate_number": "77001", "mulkiya_expiry": "01/01/2028"}
        with tempfile.TemporaryDirectory() as td:
            d = S.LocalEngine(lambda p: [], vision=lambda prompt, path, seed: raw).read([jpg(Path(td) / "a.jpg", (60, 40))], "", TODAY)
        self.assertEqual(d["plate"]["display"], "SHARJAH-3-77001")
        self.assertEqual(d["expiry"]["mulkiya"], "01/01/2028")


class TestImagesCall(unittest.TestCase):
    def jc(self, runner, **kw):
        return JsonCall({}, runner=runner, auth_check=AUTH_OK, claude_path="claude-fake", **kw)

    def test_several_images_go_in_one_stream_json_message(self):
        calls = []

        def runner(cmd, env, timeout, stdin):
            calls.append((cmd, timeout, stdin))
            return 0, stream({"ok": 1})
        with tempfile.TemporaryDirectory() as td:
            ps = [jpg(Path(td) / f"{i}.jpg", (3000, 1500), (i * 20, 5, 5)) for i in range(3)]
            out = self.jc(runner).images("read these", ps, model="sonnet")
        self.assertEqual(out, {"ok": 1})
        self.assertEqual(len(calls), 1)
        cmd, timeout, stdin = calls[0]
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--restricted", cmd)
        self.assertIn("--no-session-persistence", cmd)
        self.assertEqual(stdin.count("\n"), 1)                      # ONE message
        msg = json.loads(stdin)
        self.assertEqual(msg["type"], "user")
        blocks = msg["message"]["content"]
        self.assertEqual([b["type"] for b in blocks], ["image", "image", "image", "text"])
        from PIL import Image
        for b in blocks[:3]:
            self.assertEqual(b["source"]["media_type"], "image/jpeg")
            im = Image.open(io.BytesIO(base64.b64decode(b["source"]["data"])))
            self.assertEqual(max(im.size), 1568)
        self.assertEqual(blocks[3]["text"], "read these")
        self.assertEqual(timeout, 150.0)                            # the first call after start is cold

    def test_cold_then_warm_timeouts(self):
        seen = []

        def runner(cmd, env, timeout, stdin):
            seen.append(timeout)
            return 0, stream({"ok": 1})
        with tempfile.TemporaryDirectory() as td:
            p = jpg(Path(td) / "a.jpg", (60, 40))
            jc = self.jc(runner)
            jc.images("x", [p])
            jc.images("x", [p])
            jc.images("x", [p], timeout_s=33)
        self.assertEqual(seen, [150.0, 90.0, 33.0])

    def test_a_warm_set_of_6_or_more_photos_gets_120_s(self):
        seen = []

        def runner(cmd, env, timeout, stdin):
            seen.append(timeout)
            return 0, stream({"ok": 1})
        with tempfile.TemporaryDirectory() as td:
            ps = [jpg(Path(td) / f"{i}.jpg", (60, 40), (i, 1, 1)) for i in range(7)]
            jc = self.jc(runner)
            jc.images("x", ps)                     # cold: 150 whatever the size
            jc.images("x", ps[:5])                 # warm, 5 photos
            jc.images("x", ps[:6])                 # warm, 6 photos
            jc.images("x", ps)                     # warm, 7 photos
        self.assertEqual(seen, [150.0, 90.0, 120.0, 120.0])

    def test_max_side_is_chosen_per_call(self):
        from PIL import Image
        calls = []

        def runner(cmd, env, timeout, stdin):
            calls.append(stdin)
            return 0, stream({"ok": 1})
        with tempfile.TemporaryDirectory() as td:
            p = jpg(Path(td) / "a.jpg", (3000, 1500))
            jc = self.jc(runner)
            jc.images("x", [p], max_side=1024)
            jc.images("x", [p])
        sides = [max(Image.open(io.BytesIO(base64.b64decode(json.loads(c)["message"]["content"][0]["source"]["data"]))).size)
                 for c in calls]
        self.assertEqual(sides, [1024, 1568])

    def test_claude_engine_passes_its_max_side(self):
        got = []
        with tempfile.TemporaryDirectory() as td:
            eng = S.ClaudeEngine(lambda p, ps, **kw: got.append(kw) or draft_json(), max_side=1024)
            eng.read([jpg(Path(td) / "a.jpg", (60, 40))])
        self.assertEqual(got[0]["max_side"], 1024)

    def test_a_timeout_does_not_warm_up(self):
        seen = []

        def runner(cmd, env, timeout, stdin):
            seen.append(timeout)
            return None
        with tempfile.TemporaryDirectory() as td:
            p = jpg(Path(td) / "a.jpg", (60, 40))
            jc = self.jc(runner)
            self.assertIsNone(jc.images("x", [p]))
            jc.images("x", [p])
        self.assertEqual(seen, [150.0, 150.0])

    def test_at_most_12_images_and_none_means_no_call(self):
        calls = []

        def runner(cmd, env, timeout, stdin):
            calls.append(stdin)
            return 0, stream({"ok": 1})
        with tempfile.TemporaryDirectory() as td:
            ps = [jpg(Path(td) / f"{i}.jpg", (40, 30)) for i in range(14)]
            jc = self.jc(runner)
            jc.images("x", ps)
            self.assertEqual([b["type"] for b in json.loads(calls[0])["message"]["content"]].count("image"), 12)
            self.assertIsNone(jc.images("x", []))
            self.assertIsNone(jc.images("x", [Path(td) / "missing.jpg"]))
        self.assertEqual(len(calls), 1)

    def test_isolation_is_kept(self):
        called = []
        with tempfile.TemporaryDirectory() as td:
            p = jpg(Path(td) / "a.jpg", (40, 30))
            # no subscription auth -> nothing runs
            jc = JsonCall({}, runner=lambda *a: called.append(1) or (0, stream({"ok": 1})), auth_check=lambda c, e: {},
                          claude_path="claude-fake")
            self.assertIsNone(jc.images("x", [p]))
            # an API-key source on the init event -> latch, None
            from zevbot import responder as R
            R.PAID_LATCH.clear()
            jc = self.jc(lambda *a: (0, stream({"ok": 1}, key_source="ANTHROPIC_API_KEY")))
            try:
                self.assertIsNone(jc.images("x", [p]))
                self.assertTrue(R.PAID_LATCH.is_set())
                self.assertIsNone(self.jc(lambda *a: called.append(1) or (0, stream({"ok": 1}))).images("x", [p]))
            finally:
                R.PAID_LATCH.clear()
        self.assertEqual(called, [])

    def test_warm_up(self):
        calls = []

        def runner(cmd, env, timeout, stdin):
            calls.append((cmd[cmd.index("--input-format") + 1], timeout))
            return 0, stream({"ok": True})
        jc = self.jc(runner)
        self.assertTrue(jc.warm_up())
        self.assertEqual(calls, [("text", 150.0)])
        self.assertEqual(jc.big_timeout(), 90.0)
        self.assertFalse(self.jc(lambda *a: None).warm_up())
        self.assertFalse(JsonCall({}, runner=lambda *a: (0, ""), auth_check=lambda c, e: {}, claude_path="c").warm_up())


if __name__ == "__main__":
    unittest.main()
