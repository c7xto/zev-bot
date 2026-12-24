"""Gate pass, smart read ON (draft first, ask once): service, draft card, flow, pilot wiring. Synthetic data only.

These are the smart-read-ON counterparts of the old asks: with `gatepass.smart_read.enabled` the pass is built from ONE
Draft (zevbot/gatepass/smartread.py), nothing is asked before the first draft, an unknown field is ONE question inside the
draft card, and a free-text reply corrects the SAME number. The smart-read-OFF tests (test_gatepass_flow.py and friends)
are unchanged: that is the fallback config."""
from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path

from zevbot import housestyle as H
from zevbot.approvals import engine as E
from zevbot.gatepass import flow as F
from zevbot.gatepass import service as S
from zevbot.gatepass import smartread as SR
from tests.zevbot.helpers import OWNER
from tests.fixtures.gatepass_synthetic import KEY, GatepassEnv
from tests.qa import gatepass_qa as Q

PHOTOS = ["truck_sharp.jpg", "card_photo.jpg"]


def draft(text="", **kw) -> dict:
    """A Draft exactly as the reader hands it over: the model's answer validated and finalized."""
    raw = Q.raw_answer(**{"photos": Q.set_photos([("truck", []), ("mulkiya", ["vl_front"])]), **kw})
    return SR.finalize(SR.validate(raw, text))


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.env = GatepassEnv()
        self.svc = self.env.service()
        self.addCleanup(self.env.close)

    def prepare(self, d, **args):
        return self.svc.prepare({"photo_ids": PHOTOS, **args}, KEY, draft=d)

    def sidecar(self, res) -> dict:
        n = res["draft_id"]
        return json.loads((self.env.out_dir / KEY / f"{n}.json").read_text(encoding="utf-8"))


class TestServiceWithDraft(ServiceCase):
    def test_a_plant_with_no_material_is_the_item_and_nothing_is_asked(self):
        res = self.prepare(draft())
        self.assertEqual(res["status"], "draft_ready", res)
        sm = res["smart"]
        self.assertEqual(sm["plate"], "DUBAI-C-54321")
        self.assertEqual(sm["items"], ["Excavator (Hyundai R220LC-7): 1"])
        self.assertEqual(sm["vehicle"], "Excavator (Hyundai R220LC-7)")
        self.assertEqual(sm["missing"], [])
        self.assertEqual(sm["checks"], ["item_vehicle"])
        self.assertEqual(res["summary"]["items"], ["Excavator (Hyundai R220LC-7): 1"])

    def test_a_plate_the_register_lacks_is_valid_and_noted_only_in_the_log(self):
        res = self.prepare(draft())
        self.assertIn(S.NEW_VEHICLE_NOTE, self.sidecar(res)["warnings"])
        self.assertNotIn("not in the register", res["display"].replace(S.NEW_VEHICLE_NOTE, ""))

    def test_a_registered_plate_fills_in_the_driver_as_a_hint(self):
        res = self.prepare(draft(plate=("DUBAI", "Z", "90001"), vehicle=("Truck", "", "", False, False), driver=("", "none")))
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["summary"]["driver"], "ALPHA TESTER")
        self.assertNotIn(S.NEW_VEHICLE_NOTE, self.sidecar(res)["warnings"])

    def test_no_plate_number_anywhere_still_builds_the_pass_and_names_it_missing(self):
        res = self.prepare(draft(plate=("", "", "")))
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["smart"]["missing"], ["plate"])
        self.assertEqual(res["smart"]["plate"], "")
        self.assertTrue((self.env.out_dir / KEY / f"{res['draft_id']}.pdf").is_file())

    def test_nothing_read_at_all_is_a_blank_offline_draft_with_one_pass_and_two_missing(self):
        res = self.prepare(S.GatepassService.blank_draft())
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["smart"]["missing"], ["material", "plate"])
        self.assertTrue(res["smart"]["offline"])

    def test_no_vehicle_and_no_material_is_a_missing_item_never_a_veto(self):
        res = self.prepare(draft(vehicle=("", "", "", False, False)))
        self.assertEqual(res["status"], "draft_ready")
        self.assertEqual(res["smart"]["missing"], ["material"])

    def test_the_typed_plate_wins_and_borrows_what_it_lacks_from_the_same_number(self):
        res = self.prepare(draft(), plate="54321")
        self.assertEqual(res["smart"]["plate"], "DUBAI-C-54321")
        res = self.prepare(draft(uncertain=["plate_number"]), plate="SHARJAH 7 77777")
        self.assertEqual(res["smart"]["plate"], "SHARJAH-7-77777")
        self.assertNotIn("plate_number", res["smart"]["checks"])          # the person's word settles the plate check

    def test_a_typed_number_without_an_emirate_takes_the_read_emirate_and_says_so(self):
        res = self.prepare(draft(), plate="12345")
        self.assertEqual(res["smart"]["plate"], "DUBAI-12345")        # the read code belongs to the old number: not borrowed
        self.assertIn("plate_emirate", res["smart"]["checks"])
        res = self.prepare(draft(), plate="54321")                    # the same number: nothing assumed
        self.assertNotIn("plate_emirate", res["smart"]["checks"])

    def test_a_typed_material_replaces_the_vehicle_item_and_its_check(self):
        res = self.prepare(draft(), items=[{"name": "Compressors", "quantity": "2"}])
        self.assertEqual(res["smart"]["items"], ["Compressors: 2"])
        self.assertEqual(res["smart"]["checks"], [])

    def test_nobody_on_the_pass_is_a_check_line_never_a_question(self):
        res = self.prepare(draft(driver=("", "none")))
        self.assertEqual(res["status"], "draft_ready")
        self.assertEqual(res["smart"]["checks"], ["item_vehicle", "driver_missing"])
        self.assertEqual(res["smart"]["missing"], [])
        self.assertEqual(res["summary"]["driver"], "")

    def test_a_typed_driver_settles_the_missing_driver_check(self):
        res = self.prepare(draft(driver=("", "none")), driver_name="Zulu Typed")
        self.assertEqual(res["smart"]["checks"], ["item_vehicle"])

    def test_a_driver_not_in_the_register_is_used_as_read_and_logged_only(self):
        res = self.prepare(draft(driver=("Zulu Newcomer", "licence")))
        self.assertEqual(res["summary"]["driver"], "ZULU NEWCOMER")
        self.assertIn("New driver (not in the register)", self.sidecar(res)["warnings"])

    def test_a_registered_driver_on_another_plate_is_noted_for_the_approvers_not_the_requester(self):
        res = self.prepare(draft(driver=("Alpha Tester", "licence")))
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["summary"]["driver"], "ALPHA TESTER")
        self.assertIn("Review: the register holds another plate for this driver", self.sidecar(res)["warnings"])
        self.assertNotIn("Review", json.dumps(res["smart"]))

    def test_an_expired_card_in_the_read_is_a_review_note_not_a_veto(self):
        res = self.prepare(draft(expiry={"mulkiya": "01/01/2020", "licence": "", "eid": ""}))
        self.assertEqual(res["status"], "draft_ready")
        self.assertIn("Review: the vehicle licence (mulkiya) expired on 01/01/2020", self.sidecar(res)["warnings"])

    def test_the_plate_differing_from_the_ocr_second_opinion_goes_to_the_approvers(self):
        res = self.prepare(draft(uncertain=["plate_number"]))
        d = draft()
        d = SR.flag(d, "plate_number_differs_ocr_truck")
        res = self.prepare(d)
        self.assertTrue(any(w.startswith("Review: the plate read from the photos") for w in self.sidecar(res)["warnings"]))
        self.assertIn("plate_number", res["smart"]["checks"])

    def test_card_photos_are_for_reading_never_truck_photos_on_the_pass(self):
        res = self.prepare(draft())
        photos = res["summary"]["photos"]
        self.assertEqual(photos["page1"], "truck_sharp.jpg")
        self.assertEqual(photos["cards"], ["card_photo.jpg"])

    def test_a_revision_keeps_the_same_number(self):
        first = self.prepare(draft())
        again = self.prepare(draft(), plate="DUBAI C 12345", revise_no=first["draft_id"].split("-")[1])
        self.assertEqual(again["status"], "draft_ready", again)
        self.assertEqual(again["draft_id"], first["draft_id"])
        self.assertEqual(again["smart"]["plate"], "DUBAI-C-12345")

    def test_an_expired_registry_card_still_blocks_when_the_policy_says_block(self):
        env = GatepassEnv(expired_policy="block")
        self.addCleanup(env.close)
        res = env.service().prepare({"photo_ids": PHOTOS}, KEY, draft=draft(plate=("AJMAN", "B", "90004"), driver=("", "none")))
        self.assertEqual(res["status"], "blocked")

    def test_the_old_flow_is_untouched_without_a_draft(self):
        res = self.svc.prepare({"plate": "DXB Z 90001", "items": [{"name": "ledger 1.7", "quantity": "680"}]}, KEY)
        self.assertEqual(res["status"], "draft_ready")
        self.assertNotIn("smart", res)

    def test_read_draft_uses_only_the_requesters_own_photos(self):
        self.assertIsNone(self.svc.read_draft(KEY, PHOTOS, ""))                 # no reader: None
        seen = []
        self.svc.smart_reader = type("R", (), {"read": lambda s, paths, text="": seen.append((len(paths), text)) or {"x": 1}})()
        self.assertEqual(self.svc.read_draft(KEY, PHOTOS + ["../other.jpg", "nope.jpg"], "hello"), {"x": 1})
        self.assertEqual(seen, [(2, "hello")])


class TestCheckKeys(unittest.TestCase):
    def test_codes_map_to_a_fixed_vocabulary_best_first(self):
        got = S.check_keys(["plate_emirate_unknown", "material_from_vehicle", "driver", "read_uncertain"], set(), [])
        self.assertEqual(got, ["item_vehicle", "plate_emirate", "driver", "unclear"])

    def test_every_ocr_disagreement_is_a_plate_check(self):
        for c in ("plate_number_differs_ocr_truck", "plate_number_missing_ocr_card", "plate_number_unreadable",
                  "plate_conflict_offline", "plate_unclear_offline"):
            self.assertEqual(S.check_keys([c], set(), []), ["plate_number"], c)
        self.assertEqual(S.check_keys(["plate_code_differs_ocr_card"], set(), []), ["plate_code"])
        self.assertEqual(S.check_keys(["plate_emirate_differs_ocr_card"], set(), []), ["plate_emirate"])

    def test_typed_and_missing_fields_settle_their_own_checks(self):
        codes = ["material_from_vehicle", "plate_number", "driver"]
        self.assertEqual(S.check_keys(codes, {"material", "plate"}, []), ["driver"])
        self.assertEqual(S.check_keys(codes, set(), ["plate"]), ["item_vehicle", "driver"])

    def test_read_offline_and_unknown_codes_add_no_check(self):
        self.assertEqual(S.check_keys(["read_offline", "something_else"], set(), []), [])

    def test_lowbed_codes(self):
        self.assertEqual(S.check_keys(["lowbed_driver_unknown"], set(), [], False), ["driver_missing"])
        self.assertEqual(S.check_keys(["lowbed_driver_not_from_licence"], set(), []), ["driver"])


class TestDraftCard(unittest.TestCase):
    INFO = {"plate": "DUBAI-C-54321", "vehicle": "Excavator (Hyundai R220LC-7)", "items": ["Excavator (Hyundai R220LC-7): 1"],
            "driver": "", "missing": [], "offline": False, "checks": ["item_vehicle"]}

    def card(self, lang="en", **kw):
        return F.draft_card(lang, "GP-1105", "1105", {**self.INFO, **kw})

    def test_the_card_has_the_heading_the_rows_the_check_and_the_reply_line(self):
        c = self.card()
        self.assertEqual(c.splitlines()[0], "📄 *Pass GP-1105 ready*")
        for part in ("*Plate:* DUBAI-C-54321", "*Vehicle:* Excavator (Hyundai R220LC-7)",
                     "*Item:* Excavator (Hyundai R220LC-7): 1",
                     "*Please check:* Item: the vehicle itself — correct it if something else is leaving",
                     "_Reply YES 1105 to send it to the CM, or correct it (e.g. 'plate is Dubai C 12345', "
                     "'material is 2 compressors')._"):
            self.assertIn(part, c)
        self.assertNotIn("Question", c)
        self.assertEqual(H.problems(c, strict=True), [])

    def test_at_most_two_check_lines(self):
        c = self.card(checks=["item_photo", "plate_number", "driver", "vehicle"])
        self.assertEqual(c.count("Please check"), 2)
        self.assertIn("Material read from the photos — please check", c)

    def test_offline_adds_the_read_offline_line(self):
        c = self.card(offline=True)
        self.assertIn("Read offline, check it carefully", c)
        self.assertEqual(H.problems(c, strict=True), [])

    def test_one_question_line_for_one_or_two_unknown_fields(self):
        for missing, word in ((["plate"], "What is the plate number?"), (["material"], "What is leaving?"),
                              (["material", "plate"], "What is the plate number and what is leaving?")):
            c = self.card(missing=missing, plate="" if "plate" in missing else "DUBAI-C-1", items=[])
            self.assertEqual(c.count("Question"), 1, missing)
            self.assertIn(word, c)
            self.assertEqual(H.problems(c, strict=True), [], missing)

    def test_several_items_go_down_one_per_line(self):
        c = self.card(items=["Cement: 20 bags", "Sand: 3 tons"], checks=[])
        self.assertIn("• Cement: 20 bags\n• Sand: 3 tons", c)
        self.assertEqual(H.problems(c, strict=True), [])

    def test_the_busiest_card_still_fits_the_house_style(self):
        c = self.card(driver="ZULU TESTER", offline=True, missing=["plate"], plate="", checks=["item_photo", "driver", "vehicle"])
        self.assertEqual(H.problems(c, strict=True), [])
        self.assertLessEqual(len(c), H.MAX_CHARS)

    def test_arabic_card(self):
        c = self.card("ar", offline=True, missing=["plate"], plate="")
        self.assertIn("التصريح GP-1105 جاهز", c)
        self.assertEqual(H.problems(c, strict=True), [])

    def test_working_on_it_exists_in_both_languages(self):
        for lang in ("en", "ar"):
            self.assertEqual(H.problems(F.T(lang, "working"), strict=True), [])
        self.assertIn("Working on it", F.T("en", "working"))


class SmartCase(Q.QACase):
    def setUp(self):
        super().setUp()
        self.reader = Q.FakeSmart(Q.raw_answer())
        Q.smart_on(self, self.reader)
        self.skey = self.model.sender_key(OWNER)

    def plant(self):
        return self.album([Q.blank(k) for k in Q.SEVEN])


class TestFlowAsksNothingFirst(SmartCase):
    def test_photos_only_is_one_card_with_the_pdf_never_a_material_question(self):
        m = self.plant()
        self.assertEqual(m.texts, [])
        self.assertEqual(len(m.files), 1)
        self.assertEqual(Q.head(Q.caption_of(m)), "Pass TEST-4 ready")
        self.assertEqual(self.reader.calls[0][0], 7)                    # ONE read, all seven photos
        self.assertEqual(len(self.reader.calls), 1)

    def test_an_unreadable_plate_is_not_asked_before_the_draft(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(plate=("", "", ""))))
        m = self.album([Q.blank("truck")])
        self.assertEqual(m.texts, [])
        cap = Q.caption_of(m)
        self.assertEqual(Q.head(cap), "Pass TEST-4 ready")
        self.assertEqual(cap.count("Question"), 1)
        self.assertEqual(self.p.flow.store.get(self.skey)["state"], F.DRAFTED_ASKING)
        self.assertEqual(self.p.flow.store.get(self.skey)["data"]["asked"], "plate")

    def test_a_text_without_photos_still_asks_for_the_photos(self):
        m = self.type("gate pass, 3 compressors")
        self.assertEqual(Q.head(m.texts[-1]), "Truck photos needed")
        self.assertEqual(self.reader.calls, [])

    def test_a_known_draft_is_state_drafted_and_the_mode_has_ended(self):
        self.plant()
        req = self.p.flow.store.get(self.skey)
        self.assertEqual(req["state"], F.DRAFTED)
        self.assertEqual(req["data"]["pass_no"], "4")
        self.assertFalse(self.p.flow.mode_open(self.skey))            # ONE /gp gives ONE pass

    def test_the_request_text_goes_to_the_reader_with_the_photos(self):
        self.album([Q.blank("truck"), Q.blank("mulkiya")], caption="gate pass, 3 compressors")
        self.assertEqual(self.reader.calls[0][0], 2)
        self.assertIn("3 compressors", self.reader.calls[0][1])

    def test_the_draft_and_the_registry_never_veto_a_new_plate(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(plate=("SHARJAH", "", "98765"))))
        m = self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.assertIn("SHARJAH-98765", Q.caption_of(m))
        self.assertNotIn("Plate not found", Q.caption_of(m))

    def test_the_universal_checks_hold(self):
        self.plant()
        self.assertEqual(self.universal(), [])


class TestCorrections(SmartCase):
    def corr(self, text, state=F.DRAFTED, asked=""):
        return [(o["op"], o["value"]) for o in self.p.flow._ops({"asked": asked}, text, state)]

    def test_plate_driver_and_material_are_read_from_the_words(self):
        self.assertEqual(self.corr("plate is Dubai C 12345"), [("set_plate", "Dubai C 12345")])
        self.assertEqual(self.corr("driver is Ali Khan"), [("set_driver", "Ali Khan")])
        self.assertEqual(self.corr("material is 2 compressors"), [("set_material", "2 compressors")])
        self.assertEqual(self.corr("Plate: Dubai C 12345, driver is Ali Khan and material is 2 compressors"),
                         [("set_plate", "Dubai C 12345"), ("set_driver", "Ali Khan"), ("set_material", "2 compressors")])

    def test_a_material_that_contains_a_keyword_stays_whole(self):
        self.assertEqual(self.corr("material is steel plate 5 pieces"), [("set_material", "steel plate 5 pieces")])

    def test_a_bare_plate_is_a_correction_and_chat_is_not(self):
        self.assertEqual(self.corr("DUBAI C 12345"), [("set_plate", "DUBAI C 12345")])
        for text in ("what is the plate?", "hello there", "send me the submittal list", "plate is wrong", "driver is not here?"):
            self.assertEqual(self.corr(text), [], text)

    def test_the_card_question_is_answered_by_a_bare_reply(self):
        self.assertEqual(self.corr("2 compressors", F.DRAFTED_ASKING, "material"), [("set_material", "2 compressors")])
        self.assertEqual(self.corr("2 compressors", F.DRAFTED_ASKING, "plate"), [])
        self.assertEqual(self.corr("2 compressors", F.DRAFTED, ""), [])
        self.assertEqual(self.corr("DUBAI C 12345", F.DRAFTED_ASKING, "plate"), [("set_plate", "DUBAI C 12345")])

    def test_a_line_edit_is_a_correction(self):
        self.plant()
        self.auto_mode = False
        self.type("material is 2 compressors")
        d = {"items": self.p.flow.store.get(self.skey)["data"]["items"], "material": "x"}
        d["material"] = F.MAT.text_of(d["items"])
        self.assertEqual([(o["op"], o["value"]) for o in self.p.flow._ops(d, "add Sand 3 tons", F.DRAFTED)],
                         [("add_item", "add Sand 3 tons")])

    def test_the_same_number_is_rebuilt_by_the_plate_correction(self):
        self.plant()
        self.auto_mode = False
        m = self.type("plate is Dubai C 12345")
        self.assertEqual(len(m.files), 1)
        self.assertEqual(Q.head(Q.caption_of(m)), "Updated: plate")
        self.assertIn("DUBAI-C-12345", Q.caption_of(m))
        self.assertEqual(list(self.p.approvals.engine.store.read()["passes"]), ["4"])
        self.assertEqual(len(self.reader.calls), 1)                      # a correction never reads the photos again

    def test_an_edit_of_a_line_after_a_typed_material(self):
        self.plant()
        self.auto_mode = False
        self.type("material is Cement 20 bags")
        m = self.type("add Sand 3 tons")
        cap = Q.caption_of(m)
        self.assertIn("Cement: 20 bags", cap)
        self.assertIn("Sand: 3 tons", cap)

    def test_the_card_question_answer_rebuilds_the_same_pass(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(plate=("", "", ""), vehicle=("", "", "", False, False))))
        m = self.album([Q.blank("truck")])
        self.assertEqual(Q.caption_of(m).count("Question"), 1)
        self.auto_mode = False
        m = self.type("plate is Dubai C 12345, material is 2 compressors")
        cap = Q.caption_of(m)
        self.assertEqual(Q.head(cap), "Updated: plate, material")
        self.assertNotIn("Question", cap)
        self.assertIn("Compressors: 2", cap)
        self.assertEqual(self.p.flow.store.get(self.skey)["state"], F.DRAFTED)

    def test_a_non_correction_goes_the_usual_way_not_to_the_flow(self):
        self.plant()
        self.auto_mode = False
        self.allow_model = True
        m = self.type("send me the submittal list")
        self.assertEqual(m.files, [])
        self.assertTrue(self.model.calls or m.texts)                  # the model / router handled it, not the pass

    def test_nothing_corrects_a_pass_that_is_no_longer_waiting_for_yes(self):
        self.plant()
        self.assertEqual(self.p.flow.correction_target(self.skey, "plate is Dubai C 12345"), "4")
        self.say("YES 4")
        self.assertIsNone(self.p.flow.correction_target(self.skey, "plate is Dubai C 12345"))
        self.assertIsNone(self.p.flow.store.get(self.skey))            # the stale row is gone

    def test_a_new_gp_ends_the_old_correction_window(self):
        self.plant()
        self.say("/gp")
        self.assertIsNone(self.p.flow.drafted_request(self.skey))
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_PROCEED")   # the old pass is untouched

    def test_edit_button_works_on_a_smart_draft_and_keeps_the_number(self):
        self.plant()
        self.say("EDIT 4")
        m = self.type("plate Dubai C 12345")
        self.assertEqual(len(m.files), 1)
        self.assertIn("DUBAI-C-12345", Q.caption_of(m))
        self.assertEqual(list(self.p.approvals.engine.store.read()["passes"]), ["4"])


class TestPilotWiring(Q.QACase):
    def pilot_with(self, smart: bool, llm):
        if smart:
            self.cfg["gatepass"]["smart_read"] = {"enabled": True}
        self.llm = llm
        return self.make_pilot()

    class Llm:
        def __init__(self):
            self.warmed, self.calls = threading.Event(), 0

        def __call__(self, prompt):
            return None

        def images(self, prompt, paths, model=None, timeout_s=None, max_side=None):
            self.calls += 1
            return Q.raw_answer()

        def warm_up(self, timeout_s=None):
            self.warmed.set()
            return True

    def test_enabled_starts_the_warm_up_and_skips_the_material_grace(self):
        llm = self.Llm()
        p = self.pilot_with(True, llm)
        self.assertFalse(llm.warmed.wait(0.3), "the warm-up belongs to start(), not to the constructor")
        p.start()
        self.assertTrue(llm.warmed.wait(5), "no warm-up at pilot start")
        self.assertTrue(p.flow.smart_on())
        self.assertEqual(p.gp_material_grace_s, 0.0)

    def test_disabled_is_the_old_flow_with_no_reader_and_no_warm_up(self):
        llm = self.Llm()
        p = self.pilot_with(False, llm)
        p.start()
        self.assertFalse(llm.warmed.wait(0.3))
        self.assertFalse(p.flow.smart_on())
        self.assertIsNone(p.flow.service().smart_reader)

    def test_the_local_brain_cooldown_never_gates_the_claude_read(self):
        llm = self.Llm()
        p = self.pilot_with(True, llm)
        p.router.local._down_until = self.clock() + 10 ** 6             # the local brain is resting
        p.flow.service().smart_reader = SR.SmartReader([SR.ClaudeEngine(llm.images)])
        self.p = p
        m = self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.assertEqual(llm.calls, 1)
        self.assertEqual(Q.head(Q.caption_of(m)), "Pass TEST-4 ready")


if __name__ == "__main__":
    unittest.main()


class TestSmartScenarios(unittest.TestCase):
    """Every smart-read scenario of tests/qa/gatepass_qa.py through the real Pilot (the smart-read-OFF scenarios stay in
    tests/qa/test_gatepass_qa.py, unchanged)."""

    def test_every_smart_scenario_passes(self):
        res = Q.run_all(smart=True)
        self.assertGreaterEqual(len(res), 13)
        bad = [(sc.id, why) for sc, ok, why in res if not ok]
        self.assertEqual(bad, [])
        names = {sc.id for sc, _, _ in res}
        self.assertTrue({"plant_mulkiya_no_text", "read_fails_offline_draft", "correct_plate_same_number",
                         "loaded_truck_material_flagged", "typed_material_no_check_line"} <= names)


class TestEditButtonOnASmartDraft(SmartCase):
    def test_an_edit_that_names_no_line_is_asked_once_and_changes_nothing(self):
        self.plant()
        self.say("EDIT 4")
        m = self.type("remove Make new one")
        self.assertEqual(m.files, [])
        self.assertEqual(Q.head(m.texts[-1]), "Not on the material list")
        m = self.type("make it look better please")
        self.assertEqual(Q.head(m.texts[-1]), "What should I change?")
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_PROCEED")


class TestYesNeedsAPlate(SmartCase):
    def test_yes_with_no_plate_number_is_held_with_one_line_and_the_pass_stays_drafted_asking(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(plate=("", "", ""))))
        self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.auto_mode = False
        m = self.type("YES 4")
        self.assertEqual(m.files, [])
        self.assertEqual(m.texts, ["Plate number needed before sending — reply e.g. 'plate is Dubai C 12345'"])
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_PROCEED")
        self.assertEqual(self.p.flow.store.get(self.skey)["state"], F.DRAFTED_ASKING)

    def test_after_the_plate_is_given_yes_goes_to_the_cm(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(plate=("", "", ""))))
        self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.auto_mode = False
        self.type("plate is Dubai C 12345")
        self.type("YES 4")
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_CM")

    def test_a_blank_driver_is_still_allowed(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(driver=("", "none"))))
        self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.type("YES 4")
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_CM")


BENCH = Path(__file__).resolve().parents[2] / "bench" / "gp_corrections.jsonl"


class TestStrictCorrectionBench(unittest.TestCase):
    """bench/gp_corrections.jsonl: what the STRICT rules take as a correction of a waiting draft, and (live review, 25 Nov)
    every ordinary chat / document / status message they must leave alone."""

    def test_every_case(self):
        flow = F.GatepassFlow({}, None)
        rows = [json.loads(x) for x in BENCH.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertGreaterEqual(len(rows), 50)
        bad = []
        for r in rows:
            ops = flow._ops({"asked": r["asked"], "items": [], "material": ""}, r["text"], r["state"])
            want = {"plate": "set_plate", "driver": "set_driver", "material": "set_material"}.get(r["expect"], r["expect"])
            if r["expect"] == "none":
                ok = ops == []
            elif r["expect"] == "edit":                       # a line edit: add_item, or set_material with edit=True
                ok = bool(ops) and bool(ops[0].get("edit")) and ops[0]["value"].lower() == r["value"].lower()
            elif want in ("swap_photos", "remove_photo"):                       # the value is the photo number ("" = the first page-2 photo)
                ok = bool(ops) and ops[0]["op"] == want and str(ops[0].get("n") or "") == r["value"]
            else:
                ok = bool(ops) and ops[0]["op"] == want and str(ops[0]["value"]).lower() == r["value"].lower()
            if not ok:
                bad.append((r["id"], r["text"], ops))
        self.assertEqual(bad, [])


class JudgeStub:
    """Plays the small Claude call: records the prompts, answers a canned dict (or raises / gives nothing)."""

    def __init__(self, answer=None, boom=False):
        self.answer, self.boom, self.prompts = answer, boom, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if self.boom:
            raise RuntimeError("down")
        return self.answer


class TestAmbiguousRepliesAskClaude(SmartCase):
    def drafted(self, **kw):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(**kw)))
        self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.auto_mode = False

    def target(self, text):
        return self.p.flow.correction_target(self.skey, text)

    def test_chat_and_documents_never_reach_claude_or_the_flow(self):
        self.drafted()
        self.p.flow.judge = judge = JudgeStub({"is_correction": True, "field": "material", "value": "tiles 5"})
        for t in ("the driver is outside", "driver is coming now", "driver license expired", "material approval for tiles",
                  "materials submittal B2 status", "items list for MIR 45", "load test report", "the load is ready",
                  "send me the latest IFC drawing for B2", "what is the status of MIR 45", "wait", "call me"):
            self.assertIsNone(self.target(t), t)
        self.assertEqual(judge.prompts, [], "a document / status / chat message must not even cost a Claude call")

    def test_a_sentence_about_the_load_is_judged_and_routed_normally_when_claude_says_no(self):
        self.drafted()
        self.p.flow.judge = judge = JudgeStub({"is_correction": False, "field": "none", "value": ""})
        for t in ("the material is on the truck", "driver is sleeping in the cabin"):
            self.assertIsNone(self.target(t), t)
        self.assertEqual(len(judge.prompts), 2)
        self.assertIn("Plate:", judge.prompts[0])                       # the draft card is in the prompt
        self.assertIn("the material is on the truck", judge.prompts[0])

    def test_claude_down_or_silly_means_the_usual_route_never_a_guess(self):
        self.drafted()
        for judge in (None, JudgeStub(None), JudgeStub(boom=True),
                      JudgeStub({"is_correction": "yes", "field": "plate", "value": "x"}),
                      JudgeStub({"is_correction": True, "field": "driver", "value": "outside"}),
                      JudgeStub({"is_correction": True, "field": "plate", "value": "the gate by the road"}),
                      JudgeStub({"is_correction": True, "field": "material", "value": "send me the report"}),
                      JudgeStub({"is_correction": True, "field": "other", "value": "x"})):
            self.p.flow.judge = judge
            self.assertIsNone(self.target("the driver is sleeping in the cabin"), judge)

    def test_a_confirmed_and_valid_correction_is_applied_to_the_same_number_once(self):
        self.drafted()
        self.p.flow.judge = judge = JudgeStub({"is_correction": True, "field": "driver", "value": "Ali Khan"})
        m = self.type("the new driver will be Ali Khan")
        self.assertEqual(len(judge.prompts), 1)                        # judged once, applied without a second call
        self.assertEqual(len(m.files), 1)
        self.assertIn("ALI KHAN", Q.caption_of(m))
        self.assertEqual(list(self.p.approvals.engine.store.read()["passes"]), ["4"])

    def test_the_value_must_pass_the_same_validation(self):
        self.drafted()
        self.p.flow.judge = JudgeStub({"is_correction": True, "field": "plate", "value": "Dubai C 12345"})
        self.assertEqual(self.target("the correct plate is Dubai C 12345 sorry"), "4")

    def test_a_short_bare_reply_to_the_one_question_is_judged_when_the_rules_do_not_take_it(self):
        self.drafted(plate=("", "", ""), vehicle=("", "", "", False, False))
        self.p.flow.judge = judge2 = JudgeStub({"is_correction": False, "field": "none", "value": ""})
        self.assertIsNone(self.target("wait"))
        self.assertEqual(judge2.prompts, [])                           # a chat word never costs a call
        self.p.flow.judge = judge = JudgeStub({"is_correction": True, "field": "material", "value": "cement"})
        m = self.type("cement")
        self.assertEqual(len(judge.prompts), 1)
        self.assertIn("Cement", Q.caption_of(m))

    def test_questions_are_never_corrections_or_judged(self):
        self.drafted()
        self.p.flow.judge = judge = JudgeStub({"is_correction": True, "field": "driver", "value": "Ali Khan"})
        self.assertIsNone(self.target("is the driver Ali Khan?"))
        self.assertEqual(judge.prompts, [])

    def test_the_chat_phrases_go_to_the_model_not_the_pass(self):
        self.drafted()
        self.allow_model = True
        for t in ("the driver is outside", "the load is ready", "material approval for tiles"):
            m = self.type(t)
            self.assertEqual(m.files, [], t)
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_PROCEED")
        self.assertEqual(self.p.approvals.engine.store.get("4")["meta"]["plate"], "DUBAI-C-54321")
        self.assertEqual(self.p.flow.store.get(self.skey)["state"], F.DRAFTED)


class TestRefusedCorrection(SmartCase):
    def test_a_correction_the_engine_refuses_says_the_pass_cannot_be_edited_once(self):
        self.plant()
        self.auto_mode = False
        eng = self.p.approvals.engine
        real = eng.create_pass

        def refuse(*a, **k):
            if k.get("replaces"):
                with eng.store.tx() as db:                                # a YES got in first: the pass has gone on
                    db["passes"]["4"]["state"] = "AWAIT_CM"
                raise E.ApprovalError("pass number already registered")
            return real(*a, **k)
        eng.create_pass = refuse
        m = self.type("plate is Dubai C 12345")
        self.assertEqual(m.files, [])
        self.assertEqual([Q.head(t) for t in m.texts], ["TEST-4 cannot be edited"])
        self.assertIsNone(self.p.flow.store.get(self.skey))

    def test_any_other_refusal_gets_the_normal_notice_and_the_draft_stays(self):
        self.plant()
        self.auto_mode = False
        eng = self.p.approvals.engine
        real = eng.create_pass

        def refuse(*a, **k):
            if k.get("replaces"):
                raise E.ApprovalError("draft file not found")          # not "the pass has gone on"
            return real(*a, **k)
        eng.create_pass = refuse
        m = self.type("plate is Dubai C 12345")
        self.assertEqual(m.files, [])
        self.assertEqual(len(m.texts), 1)
        self.assertIn("could not be sent for approval", m.texts[0])
        self.assertNotIn("cannot be edited", m.texts[0])
        self.assertEqual(self.p.flow.store.get(self.skey)["state"], F.DRAFTED)
        self.assertEqual(self.p.approvals.engine.store.get("4")["state"], "AWAIT_PROCEED")


class TestAdminsAreNeverDenied(SmartCase):
    def test_an_admin_sign_on_a_blank_plate_pass_still_goes_through(self):
        Q.smart_on(self, Q.FakeSmart(Q.raw_answer(plate=("", "", ""))))
        self.album([Q.blank("truck"), Q.blank("mulkiya")])
        eng = self.p.approvals.engine
        self.assertEqual(eng.store.get("4")["state"], "AWAIT_PROCEED")
        status, acts = eng.admin_sign(OWNER, ("cm",), "4", "adm-1", now=self.clock(), text="sign as CM")
        self.assertEqual(status, "done")
        self.assertEqual(eng.store.get("4")["state"], "AWAIT_RE")


class TestPlateWithoutAnEmirate(unittest.TestCase):
    def test_the_final_plate_with_no_emirate_gets_the_emirate_check(self):
        env = GatepassEnv()
        self.addCleanup(env.close)
        res = env.service().prepare({"photo_ids": PHOTOS}, KEY, draft=draft(plate=("", "", "54321")))
        self.assertEqual(res["smart"]["plate"], "54321")
        self.assertIn("plate_emirate", res["smart"]["checks"])


class TestJudgeValueTiedToTheMessage(SmartCase):
    def drafted(self):
        self.album([Q.blank("truck"), Q.blank("mulkiya")])
        self.auto_mode = False

    def judged(self, text, answer):
        self.p.flow.judge = lambda prompt: answer
        return self.p.flow.correction_target(self.skey, text)

    def test_a_value_that_is_not_in_the_message_is_dropped(self):
        self.drafted()
        # the plate number must be written in the message
        self.assertIsNone(self.judged("the plate was misread", {"is_correction": True, "field": "plate", "value": "Dubai C 12345"}))
        self.assertEqual(self.judged("the correct plate is Dubai C 12345 sorry",
                                     {"is_correction": True, "field": "plate", "value": "Dubai C 12345"}), "4")
        self.assertIsNone(self.judged("the plate is Dubai C 12345 sorry",
                                      {"is_correction": True, "field": "plate", "value": "Dubai C 99999"}))
        # every word of a name
        self.assertIsNone(self.judged("the new driver will be Ali", {"is_correction": True, "field": "driver", "value": "Ali Khan"}))
        self.assertEqual(self.judged("the new driver will be Ali Khan",
                                     {"is_correction": True, "field": "driver", "value": "Ali Khan"}), "4")
        # every word and number of the material
        self.assertIsNone(self.judged("the material that we load is two compressors",
                                      {"is_correction": True, "field": "material", "value": "2 compressors"}))
        self.assertEqual(self.judged("the material that we load is cement",
                                     {"is_correction": True, "field": "material", "value": "cement"}), "4")

    def test_the_cache_is_per_sender_and_text(self):
        self.drafted()
        fl = self.p.flow
        fl.judge = lambda prompt: {"is_correction": True, "field": "driver", "value": "Ali Khan"}
        self.assertEqual(fl.correction_target(self.skey, "the new driver will be Ali Khan"), "4")
        self.assertIn((self.skey, "the new driver will be ali khan"), fl._judged)
        self.assertEqual(fl._smart_correct({"asked": ""}, ["the new driver will be Ali Khan"], F.DRAFTED, "someone-else"), "unclear")


class TestNoLocalModelAnywhere(unittest.TestCase):
    def test_make_reader_never_starts_a_local_vision_model_from_config(self):
        from unittest import mock
        from zevbot.gatepass import docread
        cfg = {"gatepass": {"smart_read": {"enabled": True, "local_vision": True, "local_vision_model": "qwen3-vl:4b"}}}
        with mock.patch.object(docread, "ollama_call", side_effect=AssertionError("Ollama must not be used")):
            reader = SR.make_reader(cfg, None)
        self.assertIsNotNone(reader)
        local = [e for e in reader.engines if e.name == "local"][0]
        self.assertIsNone(local.vision)

    def test_the_offline_fallback_is_ocr_only(self):
        eng = SR.LocalEngine(lines_fn=lambda p: [])
        self.assertIsNone(eng.vision)

    def test_nothing_in_the_flow_or_service_names_ollama(self):
        for rel in ("zevbot/gatepass/flow.py", "zevbot/gatepass/service.py"):
            src = (Path(__file__).resolve().parents[2] / rel).read_text(encoding="utf-8").lower()
            self.assertNotIn("ollama", src)
            self.assertNotIn("qwen", src)
