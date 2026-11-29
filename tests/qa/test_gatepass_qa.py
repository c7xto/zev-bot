"""Gate pass QA as tests (19 Nov, live job 213/214).

  * TestLiveRegression   the exact live scenario, synthetic: a 9-photo album (truck rear and front with AJMAN B 91234
                         read at 0.83 with the emirate misread, a mulkiya, driver IDs, other documents), then
                         "generator", then "read the plate number". It failed live with "Plate not found" and a list of
                         look-alike registry plates in plain text.
  * TestPlateEvidence    plateread: the misread emirate, the mulkiya layout, what counts as clear / conflict / unclear.
  * TestScenarios        every scenario of tests/qa/gatepass_qa.py through the real Pilot; each must pass and the run
                         must be 100 % (strict house style on every message, one message per event, no approval side
                         effects).
Synthetic images, names, IDs and plates only."""
from __future__ import annotations

import datetime as _dt
import unittest

from zevbot import housestyle as H
from zevbot.gatepass import plateread as PR
from tests.qa import gatepass_qa as Q


def L(rows):
    return [{"text": t, "confidence": c, "box": [10, 10 + i * 100, 300, 70 + i * 100], "height": 60.0}
            for i, (t, c) in enumerate(rows)]


class TestLiveRegression(Q.QACase):
    def live_album(self):
        return [Q.idcard(), Q.mulkiya("91234", "B", "AJMAN"), Q.truck("91234", "AIMAN", "", 0.83), Q.noise_doc(),
                Q.idcard(), Q.truck("91234", "AIMAN", "", 0.83), Q.rear_truck_noise(), Q.noise_doc(), Q.idcard()]

    def test_the_live_album_then_generator_builds_the_draft_with_the_plate_read(self):
        m = self.album(self.live_album())
        self.assertEqual(Q.head(m.texts[-1]), "Material needed")
        m = self.type("generator")
        self.assertEqual(len(m.files), 1, "the live album ended without a draft")
        cap = Q.caption_of(m)
        self.assertIn("91234", cap)
        self.assertIn("AJMAN", cap)
        self.assertNotIn("not in the register", cap)                 # a new vehicle is normal: never in the requester's chat
        self.assertNotIn("not found", cap.lower())
        self.assertEqual(self.universal(), [])

    def test_no_plain_text_plate_not_found_and_no_lookalike_list_for_a_clear_plate(self):
        self.album(self.live_album())
        self.type("generator")
        for step in self.steps:
            for t in step.texts:
                self.assertNotIn("Plate not found", t)
                self.assertNotIn("Did you mean", t)
                self.assertEqual(H.problems(t, strict=True), [], t)

    def test_when_the_id_name_cannot_be_read_the_card_shows_the_plate_and_the_note(self):
        album = [Q.mulkiya("91234", "B", "AJMAN"), Q.truck("91234", "AIMAN", "", 0.83), Q.truck("91234", "AIMAN", "", 0.83)]
        self.album(album)
        m = self.type("generator")
        last = m.texts[-1]
        self.assertEqual(Q.head(last), "Driver needed")
        self.assertIn("*Plate:* AJMAN B 91234", last)
        self.assertNotIn("not in the register", last)
        self.assertTrue(last.endswith("_Send the driver's name or phone._"))

    def test_read_the_plate_number_reads_again_instead_of_repeating(self):
        """Job 214: 'read the plate number' got the same 'Plate not found' line. A faint read is taken on request."""
        m = self.album([Q.truck("91234", "AJMAN", "B", 0.6, style="line")], caption="gate pass, generator")
        first = m.texts[-1]
        m = self.type("read the plate number")
        self.assertNotEqual(m.texts[-1], first)
        self.assertEqual(Q.head(m.texts[-1]), "Driver needed")
        self.assertIn("91234", m.texts[-1])


class TestPlateEvidence(unittest.TestCase):
    def test_a_misread_emirate_is_read_through(self):
        self.assertEqual(PR.emirate_in_lines(L([("AIMAN", 0.6)])), "AJMAN")
        self.assertEqual(PR.emirate_in_lines(L([("DUBAI", 0.9)])), "DUBAI")
        self.assertEqual(PR.emirate_in_lines(L([("عجمان", 0.9)])), "AJMAN")
        self.assertEqual(PR.emirate_in_lines(L([("ANTEI", 0.7), ("UAE", 0.7)])), "")
        self.assertEqual(PR.emirate_in_lines(L([("DUBAI", 0.9), ("AJMAN", 0.9)])), "", "two emirates: none")

    def test_the_mulkiya_plate_row_is_read_with_its_code_and_emirate(self):
        rows = [("UNITED ARAB EMIRATES", .9), ("Vehicle License", .9), ("TraficPlateNo.", .84), ("BI91234", .7),
                ("Place of Issue", .9), ("AJMAN", .79), ("Exp.Date", .83), ("15-JUN-2030", .86), ("Veh.Type", .8),
                ("PICKUP", .8)]
        got = PR.card_read(L(rows), _dt.date(2026, 11, 19))
        self.assertEqual((got["number"], got["code"], got["emirate"], got["expired"], got["vehicle_type"]),
                         ("91234", "B", "AJMAN", False, "PICKUP"))

    def test_an_expired_registration_is_marked_and_ins_expiry_is_not_the_registration_expiry(self):
        rows = [("Traffic Plate No.", .9), ("B 12345", .9), ("Ins.Exp.", .9), ("01/01/2020", .9), ("Exp. Date", .9),
                ("15/06/2030", .9)]
        self.assertFalse(PR.card_read(L(rows), _dt.date(2026, 11, 19))["expired"])
        rows = [("Traffic Plate No.", .9), ("B 12345", .9), ("Exp. Date", .9), ("15/06/2020", .9)]
        self.assertTrue(PR.card_read(L(rows), _dt.date(2026, 11, 19))["expired"])

    def test_id_name_split_by_its_capitals(self):
        self.assertEqual(PR.id_name(L([("Name:ZuluTester Newcomer", .9)])), "ZULU TESTER NEWCOMER")
        self.assertEqual(PR.id_name(L([("Name:Zulu", .9)])), "", "one word is not a name")
        self.assertEqual(PR.id_name(L([("Name:ZuluTester Newcomer", .5)])), "", "low confidence")

    def truck(self, number, photo="p1", conf=0.9, emirate="", code="", shaped=True):
        return {"photo": photo, "number": number, "emirate": emirate, "code": code, "conf": conf, "text": number,
                "shaped": shaped}

    def test_the_card_variant_comes_first_in_a_conflict(self):
        """"the mulkiya" answers with the FIRST plate: it must be the card's."""
        card = {"number": "40404", "code": "B", "emirate": "AJMAN", "conf": .9, "expired": False}
        d = PR.decide([self.truck("40404", emirate="DUBAI")], [card])
        self.assertEqual((d["kind"], d["conflict"]), ("card", ["AJMAN-B-40404", "DUBAI-40404"]))
        card = {"number": "40404", "code": "C", "emirate": "DUBAI", "conf": .9, "expired": False}
        d = PR.decide([self.truck("40404", emirate="DUBAI", code="B")], [card])
        self.assertEqual(d["conflict"], ["DUBAI-C-40404", "DUBAI-B-40404"])

    def test_one_photo_that_is_not_a_close_up_needs_a_second_source(self):
        one = self.truck("91234", emirate="DUBAI", code="A")
        d = PR.decide([one], [])
        self.assertEqual((d["state"], d["confirm"], d["read"]), ("unclear", True, "DUBAI-A-91234"))
        d = PR.decide([one, {**one, "photo": "p2"}], [])
        self.assertEqual(d["state"], "clear")
        d = PR.decide([{**one, "closeup": True}], [])
        self.assertEqual(d["state"], "clear", "the close-up of a plate stands alone")
        card = {"number": "91234", "code": "A", "emirate": "DUBAI", "conf": .8, "expired": False}
        self.assertEqual(PR.decide([one], [card])["state"], "clear")
        self.assertEqual(PR.decide([one], [], relaxed=True)["state"], "clear", "the sender pointed at the photo")

    def test_a_faint_read_with_another_emirate_than_the_card_is_a_question(self):
        card = {"number": "40404", "code": "B", "emirate": "DUBAI", "conf": .9, "expired": False}
        d = PR.decide([self.truck("40404", conf=0.6, emirate="AJMAN", code="B")], [card])
        self.assertEqual((d["state"], d["kind"], d["conflict"][0]), ("conflict", "card", "DUBAI-B-40404"))

    def test_door_lettering_is_not_a_plate(self):
        def reads(rows):
            return PR.truck_reads("p", L(rows), 0.55, 0)
        self.assertEqual(reads([("P.O.BOX 1234 DUBAI", .9)]), [])
        self.assertEqual(reads([("P.O. BOX 1234", .9), ("SHARJAH - UAE", .9)]), [])
        self.assertEqual(reads([("ص.ب 1234", .9), ("DUBAI", .9)]), [])
        self.assertEqual(reads([("DUBAI TRADING 1234", .9)]), [], "words other than emirate, code and number")
        t, = reads([("T 1050", .9), ("SHARJAH - UAE", .9)])
        self.assertEqual(t["emirate"], "", "a line with more than the emirate lends nothing")
        t, = reads([("T 1050", .9), ("DUBAI", .9)])
        self.assertEqual(t["emirate"], "DUBAI", "a line with only the emirate does")

    def test_an_emirate_alone(self):
        for ok, want in (("Abu Dhabi", "ABU DHABI"), ("ajman", "AJMAN"), ("عجمان", "AJMAN")):
            self.assertEqual(PR.emirate_only(ok), want)
        for no in ("Alpha Tester", "DUBAI A", "Dubai Police", ""):
            self.assertEqual(PR.emirate_only(no), "", no)

    def test_one_plate_shaped_number_is_clear_only_with_its_emirate_or_code(self):
        d = PR.decide([self.truck("91234", "p1", emirate="DUBAI"), self.truck("91234", "p2", emirate="DUBAI")], [])
        self.assertEqual((d["state"], d["plate"], d["source"]), ("clear", "DUBAI-91234", "truck"))
        d = PR.decide([self.truck("91234", shaped=False)], [])
        self.assertEqual(d["state"], "unclear", "a bare number is not clear on its own")

    def test_photos_never_vote_between_different_numbers(self):
        reads = [self.truck("11111", "p1", emirate="DUBAI"), self.truck("11111", "p2", emirate="DUBAI"),
                 self.truck("22222", "p3", emirate="DUBAI")]
        d = PR.decide(reads, [])
        self.assertEqual((d["state"], d["kind"]), ("conflict", "photos"))

    def test_bare_numbers_never_outvote_or_replace_a_plate(self):
        bare = [self.truck("2025", "d1", shaped=False), self.truck("2025", "d2", shaped=False)]
        d = PR.decide(bare + [self.truck("91234", "p1", emirate="DUBAI", code="A"),
                              self.truck("91234", "p3", emirate="DUBAI", code="A")], [])
        self.assertEqual((d["state"], d["number"]), ("clear", "91234"))

    def test_emirate_or_code_differences_are_conflicts_never_merged(self):
        card = {"number": "40404", "code": "B", "emirate": "AJMAN", "conf": .9, "expired": False}
        d = PR.decide([self.truck("40404", emirate="DUBAI")], [card])
        self.assertEqual((d["state"], d["kind"]), ("conflict", "card"))
        card = {"number": "40404", "code": "C", "emirate": "DUBAI", "conf": .9, "expired": False}
        d = PR.decide([self.truck("40404", emirate="DUBAI", code="B")], [card])
        self.assertEqual(d["state"], "conflict")
        d = PR.decide([self.truck("40404", "p1", emirate="DUBAI"), self.truck("40404", "p2", emirate="AJMAN")], [])
        self.assertEqual((d["state"], d["kind"]), ("conflict", "photos"))

    def test_a_missing_emirate_or_code_is_filled_only_from_a_source_that_does_not_contradict(self):
        card = {"number": "40404", "code": "B", "emirate": "AJMAN", "conf": .9, "expired": False}
        d = PR.decide([self.truck("40404", emirate="AJMAN")], [card])
        self.assertEqual((d["state"], d["plate"]), ("clear", "AJMAN-B-40404"))

    def test_conflict_between_truck_and_card_and_between_photos(self):
        card = {"number": "22222", "code": "A", "emirate": "DUBAI", "conf": .9, "expired": False}
        d = PR.decide([self.truck("11111", emirate="DUBAI")], [card])
        self.assertEqual((d["state"], d["kind"], d["conflict"]), ("conflict", "card", ["DUBAI-A-22222", "DUBAI-11111"]))
        d = PR.decide([self.truck("11111", "p1", emirate="DUBAI"), self.truck("33333", "p2", emirate="DUBAI")], [])
        self.assertEqual((d["state"], d["kind"]), ("conflict", "photos"))

    def test_card_confirms_a_bare_truck_read_and_supplies_emirate_and_code(self):
        card = {"number": "40404", "code": "D", "emirate": "DUBAI", "conf": .7, "expired": False}
        d = PR.decide([self.truck("40404", conf=0.6, shaped=False)], [card])
        self.assertEqual((d["state"], d["plate"], d["source"]), ("clear", "DUBAI-D-40404", "both"))

    def test_a_card_alone_needs_confidence_and_a_valid_registration(self):
        card = {"number": "40404", "code": "D", "emirate": "DUBAI", "conf": .7, "expired": False}
        self.assertEqual(PR.decide([], [card])["state"], "unclear")
        card["conf"] = .9
        self.assertEqual(PR.decide([], [card])["state"], "clear")
        card["expired"] = None
        self.assertEqual(PR.decide([], [card])["state"], "unclear")

    def test_a_decent_read_that_is_not_the_cards_number_is_a_question(self):
        card = {"number": "40404", "code": "D", "emirate": "DUBAI", "conf": .9, "expired": False}
        d = PR.decide([self.truck("55555", shaped=False)], [card])
        self.assertEqual((d["state"], d["kind"]), ("conflict", "card"))

    def test_a_faint_plate_shaped_read_is_unclear_and_taken_on_request_with_a_low_flag(self):
        faint = self.truck("91234", conf=0.6, emirate="AJMAN")
        d = PR.decide([faint], [])
        self.assertEqual((d["state"], d["read"]), ("unclear", "AJMAN-91234"))
        d = PR.decide([faint], [], relaxed=True)
        self.assertEqual((d["state"], d["low"]), ("clear", True))

    def test_a_rejected_number_is_never_offered_again(self):
        d = PR.decide([self.truck("91234", emirate="DUBAI")], [], reject=["91234"])
        self.assertNotEqual(d["state"], "clear")

    def test_what_the_engine_reads_off_a_truck_photo(self):
        def reads(rows, width=0):
            return PR.truck_reads("p", L(rows), 0.55, width)
        self.assertEqual(reads([("19/11/2026 10:32", .9)]), [], "a camera stamp")
        self.assertEqual(reads([("10:32", .9)]), [], "a time")
        self.assertEqual(reads([("TEL 055 123 4567", .9)]), [], "a phone number")
        self.assertEqual(reads([("+971 50 123 4567", .9)]), [])
        fleet, plate = reads([("T 105", .9), ("DUBAI A 91234", .9)])
        self.assertFalse(fleet["shaped"], "a 3-digit fleet number")
        self.assertEqual(fleet["emirate"], "", "a line with a number never lends its emirate")
        self.assertTrue(plate["shaped"])
        lines = [("MIT", .6), ("91234", .83), ("AIMAN", .7)]
        bare, = reads(lines)
        self.assertEqual((bare["number"], bare["emirate"], bare["shaped"]), ("91234", "AJMAN", True))
        far, = reads([("MIT", .6), ("91234", .83)])
        self.assertFalse(far["shaped"])
        self.assertEqual(reads([(f"line {i}", .9) for i in range(9)] + [("DUBAI A 91234", .9)]), [], "a document photo")
        self.assertTrue(PR.truck_reads("p", [{"text": "91234", "confidence": .8, "box": [100, 10, 400, 70]}], .55, 900)[0]["shaped"],
                        "a close-up of the plate")
        self.assertEqual(PR.truck_reads("p", L([("ABU DHABI 50 12345", .9)]), .55)[0]["number"], "12345")

    def test_emirates_are_matched_from_a_whitelist_not_fuzzily(self):
        for bad in ("DUBAL", "AJMAL", "AMMAN", "ADMAN", "SHARJEH", "FUJAIRAK"):
            self.assertEqual(PR._emirate_of(bad), "", bad)
        for good, want in (("AIMAN", "AJMAN"), ("AJMAN", "AJMAN"), ("DUBA1", "DUBAI"), ("DXB", "DUBAI"), ("عجمان", "AJMAN")):
            self.assertEqual(PR._emirate_of(good), want, good)

    def test_the_mulkiya_plate_no_label_wins_over_any_other_plate_label(self):
        rows = [("Plate Colour", .9), ("12345", .9), ("Traffic Plate No.", .9), ("B 91234", .9), ("Exp. Date", .9),
                ("15/06/2030", .9)]
        self.assertEqual(PR.card_read(L(rows), _dt.date(2026, 11, 19))["number"], "91234")


class TestRereadPhrases(unittest.TestCase):
    def test_the_phrase_is_stripped_and_the_rest_kept(self):
        from zevbot.gatepass import flow as F
        self.assertEqual(F.split_reread("read the plate number"), (True, ""))
        self.assertEqual(F.split_reread("check the photos"), (True, ""))
        self.assertEqual(F.split_reread("the plate is in the photo"), (True, ""))
        self.assertEqual(F.split_reread("gate pass for generator, check the photos"), (True, "gate pass for generator"))
        self.assertEqual(F.split_reread("steel plate on the truck")[0], False)
        self.assertEqual(F.split_reread("2 steel plates, check the photos")[0], False, "a number: a material, not a request")

    def test_a_driver_is_a_name_or_a_phone_nothing_else(self):
        from zevbot.gatepass import flow as F
        for ok in ("Alpha Tester", "000 000 0001", "driver: Yankee Newdriver", "محمد علي"):
            self.assertEqual(F.driver_verdict(ok), "ok", ok)
        for bad in ("same driver as before", "ask the foreman", "who is it?", "driver unknown", "send the photos"):
            self.assertEqual(F.driver_verdict(bad), "reject", bad)
        for wrong in ("wrong plate", "that is not the plate", "the plate is wrong"):
            self.assertEqual(F.driver_verdict(wrong), "wrong_plate", wrong)


    def test_nothing_read_is_none(self):
        self.assertEqual(PR.decide([], [])["state"], "none")


class TestScenarios(unittest.TestCase):
    """The whole QA run: every scenario, one subTest each, and the pass rate must be 100 %."""

    def test_every_scenario_passes(self):
        results = Q.run_all()
        failed = []
        for sc, ok, why in results:
            with self.subTest(scenario=sc.id):
                if not ok:
                    failed.append(f"{sc.id}: {why}")
                self.assertTrue(ok, why)
        rate = 100.0 * (len(results) - len(failed)) / max(1, len(results))
        print(f"\ngate pass QA: {len(results) - len(failed)}/{len(results)} scenarios passed ({rate:.1f}%)")
        self.assertGreaterEqual(len(results), 50, "the QA must keep its breadth")
        self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
