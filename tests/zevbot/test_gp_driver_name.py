"""The driver's name from the driver's own cards (live 21 Nov, job 251: the ID front and back gave the same name in two
word orders and the bot asked "Driver needed"; owner: "the one whose name is in the licence is the driver").
Synthetic names only."""
import unittest

from zevbot.gatepass import drivername as DN


class TestStrictAcrossPhotos(unittest.TestCase):
    def test_reordered_words_are_one_person(self):
        self.assertTrue(DN.strict_same("YANKEE NEWDRIVER SECOND", "SECOND YANKEE NEWDRIVER"))

    def test_listed_variants_are_one_person(self):
        self.assertTrue(DN.strict_same("MOHAMMED ZULU TESTER", "MUHAMMAD ZULU TESTER"))
        self.assertTrue(DN.strict_same("AHMED QUEBEC", "AHMAD QUEBEC"))
        self.assertTrue(DN.strict_same("YOUSUF ROMEO KHAN", "YUSUF ROMEO KHAN"))
        self.assertTrue(DN.strict_same("SAMIULLAH KHAN", "SAMI ULLAH KHAN"))

    def test_different_people_never_merge(self):
        # Opus review of c687938: every one of these merged; the old code asked, so must not regress
        for a, b in (("MAHMOUD ALI KHAN", "MOHAMMED ALI KHAN"), ("AHMED HASSAN", "AHMED HUSSEIN"),
                     ("SALMAN ALI KHAN", "SULAIMAN ALI KHAN"), ("HAMID ALI", "HAMAD ALI"),
                     ("SAAD ALI KHAN", "SAEED ALI KHAN"),
                     ("AHMED SALEM RASHID TESTER", "KHALID SALEM RASHID TESTER"),      # brothers on two IDs
                     ("MUHAMMAD ALI KHAN", "MUHAMMAD ASIF KHAN"), ("YANKEE NEWDRIVER", "ZULU OTHER")):
            self.assertFalse(DN.strict_same(a, b), (a, b))
            self.assertFalse(DN.loose_same(a, b), (a, b))                  # not even on one photo
            self.assertEqual(DN.pick([(a, DN.OCR_ID, "p1"), (b, DN.OCR_ID, "p2")])[0], "", (a, b))

    def test_no_loose_rule_across_photos(self):
        self.assertFalse(DN.strict_same("ZULU TESTER", "ZULU MIDDLE TESTER"))
        self.assertFalse(DN.strict_same("ZULU TESTERMAN", "ZULU TESTREMAN"))
        self.assertEqual(DN.pick([("ZULU TESTER", DN.OCR_ID, "p1"), ("ZULU MIDDLE TESTER", DN.OCR_ID, "p2")])[0], "")

    def test_one_word_is_never_a_name(self):
        self.assertFalse(DN.strict_same("ZULU", "ZULU TESTER"))


class TestLooseOnOnePhoto(unittest.TestCase):
    def test_a_missing_middle_word_and_an_ocr_slip(self):
        self.assertTrue(DN.loose_same("ZULU TESTER", "ZULU MIDDLE TESTER"))
        self.assertTrue(DN.loose_same("ZULU TESTERMAN", "ZULU TESTREMAN"))
        self.assertEqual(DN.pick([("ZULU TESTER", DN.VISION_ID_FRONT, "p1"),
                                  ("ZULU MIDDLE TESTER", DN.VISION_ID_BACK, "p1")])[0], "ZULU TESTER")

    def test_never_a_missing_or_different_first_name(self):
        self.assertFalse(DN.loose_same("SALEM RASHID TESTER", "AHMED SALEM RASHID TESTER"))
        self.assertFalse(DN.loose_same("KHALID SALEM RASHID TESTER", "AHMED SALEM RASHID TESTER"))


class TestPick(unittest.TestCase):
    def test_the_job_251_shape_gives_one_driver(self):
        reads = [("YANKEE NEWDRIVER SECOND", DN.VISION_ID_FRONT, "a"), ("SECOND YANKEE NEWDRIVER", DN.VISION_ID_BACK, "b"),
                 ("YANKEE NEWDRIVER SECOND", DN.VISION_LICENCE_FRONT, "c"), ("SECOND YANKEE NEWDRIVER", DN.VISION_ID_BACK, "d")]
        self.assertEqual(DN.pick(reads), ("YANKEE NEWDRIVER SECOND", [], DN.LICENCE))

    def test_the_vision_read_wins_over_its_own_ocr_line(self):
        # Opus review: one licence, the OCR line one letter off, gave an extra "Which driver?"
        reads = [("AHMED ALI KHAN", DN.VISION_LICENCE_FRONT, "p1"), ("AHMED ALI KHAM", DN.OCR_LICENCE, "p1")]
        self.assertEqual(DN.pick(reads), ("AHMED ALI KHAN", [], DN.LICENCE))
        v = {"faces": ["dl_front"], "licence_name": "Ahmed Ali Khan", "eid_name": ""}
        self.assertEqual(DN.readings("AHMED ALI KHAM", v, (), "p1"), [("AHMED ALI KHAN", DN.VISION_LICENCE_FRONT, "p1")])

    def test_the_cleanest_reading_wins(self):
        reads = [("MUHAMMAD ZULU TESTER", DN.VISION_ID_FRONT, "a"), ("MOHAMMED ZULU TESTER", DN.OCR_ID, "b")]
        self.assertEqual(DN.pick(reads), ("MUHAMMAD ZULU TESTER", [], DN.ID))

    def test_the_licence_decides_over_a_helpers_id(self):
        reads = [("YANKEE HELPER", DN.VISION_ID_FRONT, "a"), ("ZULU OTHER PERSON", DN.VISION_LICENCE_FRONT, "b"),
                 ("YANKEE HELPER", DN.OCR_ID, "c")]
        self.assertEqual(DN.pick(reads), ("ZULU OTHER PERSON", [], DN.LICENCE))

    def test_two_licences_of_different_people_are_choices(self):
        reads = [("YANKEE NEWDRIVER", DN.OCR_LICENCE, "a"), ("ZULU OTHER PERSON", DN.VISION_LICENCE_FRONT, "b"),
                 ("XRAY THIRD", DN.VISION_ID_FRONT, "c")]                     # the ID never adds a choice
        self.assertEqual(DN.pick(reads), ("", ["ZULU OTHER PERSON", "YANKEE NEWDRIVER"], DN.LICENCE))

    def test_no_licence_two_ids_of_different_people_are_choices(self):
        reads = [("YANKEE NEWDRIVER", DN.OCR_ID, "a"), ("ZULU OTHER PERSON", DN.VISION_ID_FRONT, "b")]
        self.assertEqual(DN.pick(reads), ("", ["ZULU OTHER PERSON", "YANKEE NEWDRIVER"], DN.ID))

    def test_nothing_readable(self):
        self.assertEqual(DN.pick([]), ("", [], ""))
        self.assertEqual(DN.pick([("ZULU", DN.OCR_ID, "a")]), ("", [], ""))


class TestReadings(unittest.TestCase):
    def test_ranks_from_the_vision_read(self):
        v = {"faces": ["dl_front", "eid_front"], "licence_name": "Yankee Newdriver", "eid_name": "Yankee Newdriver"}
        self.assertEqual(DN.readings("YANKEE NEWDRIVER", v, (), "p"), [
            ("YANKEE NEWDRIVER", DN.VISION_LICENCE_FRONT, "p"), ("YANKEE NEWDRIVER", DN.VISION_ID_FRONT, "p")])
        back = {"faces": ["eid_back"], "licence_name": "", "eid_name": "Newdriver Yankee"}
        self.assertEqual(DN.readings("", back, (), "q"), [("NEWDRIVER YANKEE", DN.VISION_ID_BACK, "q")])
        self.assertEqual(DN.readings("", None), [])

    def test_an_ocr_name_line_on_a_licence_front_is_the_licence(self):
        self.assertEqual(DN.readings("ZULU OTHER", None, {"dl_front"}, "p"), [("ZULU OTHER", DN.OCR_LICENCE, "p")])
        self.assertEqual(DN.readings("ZULU OTHER", None, {"dl_front", "eid_front"}, "p"), [("ZULU OTHER", DN.OCR_ID, "p")])
        self.assertEqual(DN.readings("ZULU OTHER", None, {"eid_front"}, "p"), [("ZULU OTHER", DN.OCR_ID, "p")])



class TestCorrectedPlateDropsTheChoices(unittest.TestCase):
    def test_a_typed_plate_at_which_driver_clears_the_old_names(self):
        from zevbot.gatepass.flow import GatepassFlow, NEED_DRIVER
        f = GatepassFlow.__new__(GatepassFlow)
        d = {"driver_choices": ["ZULU OTHER PERSON", "YANKEE NEWDRIVER"], "plate": "DUBAI A 45678"}
        f._apply_text(NEED_DRIVER, d, "plate DUBAI A 12345")
        self.assertEqual(d.get("plate"), "DUBAI A 12345")
        self.assertNotIn("driver_choices", d)



class _Reg:
    """A register stand-in: normalised name / alias -> keys (as registry.Registry.by_name)."""
    def __init__(self, names):
        self.by_name = {}
        for key, ns in names.items():
            for n in ns:
                self.by_name.setdefault(n, set()).add(key)


class TestRegisteredKey(unittest.TestCase):
    def test_only_an_exact_name_alias_or_strict_match_decides(self):
        reg = _Reg({"K1": ["MUHAMMAD ALI"], "K2": ["ZULU TESTER", "ZULU T"]})
        self.assertEqual(DN.registered_key(reg, "MOHAMMED ALI RAZA KHAN"), ("", False))   # an overlap never decides
        self.assertEqual(DN.registered_key(reg, "MOHAMMED ALI"), ("K1", False))           # a listed variant
        self.assertEqual(DN.registered_key(reg, "ALI MUHAMMAD"), ("K1", False))           # any order
        self.assertEqual(DN.registered_key(reg, "ZULU T"), ("K2", False))                 # an alias
        self.assertEqual(DN.registered_key(reg, "ZULU MIDDLE TESTER"), ("", False))

    def test_two_drivers_fit(self):
        reg = _Reg({"K1": ["AHMED ZULU"], "K2": ["AHMAD ZULU"]})
        self.assertEqual(DN.registered_key(reg, "AHMED ZULU"), ("", True))


class TestVariantTable(unittest.TestCase):
    def test_sayed_is_not_saeed(self):
        self.assertFalse(DN.strict_same("SAYED ALI KHAN", "SAEED ALI KHAN"))
        self.assertTrue(DN.strict_same("SAID ALI KHAN", "SAEED ALI KHAN"))


class TestIdFrontAndBack(unittest.TestCase):
    def test_a_back_that_cuts_the_name_short_is_the_same_card(self):
        reads = [("ZULU MIDDLE TESTERNAME", DN.VISION_ID_FRONT, "front"), ("TESTERNAME ZULU", DN.VISION_ID_BACK, "back")]
        self.assertEqual(DN.pick(reads), ("ZULU MIDDLE TESTERNAME", [], DN.ID))

    def test_two_fronts_or_two_backs_stay_strict(self):
        reads = [("ZULU MIDDLE TESTERNAME", DN.VISION_ID_FRONT, "a"), ("ZULU TESTERNAME", DN.VISION_ID_FRONT, "b")]
        self.assertEqual(DN.pick(reads)[0], "")
        reads = [("ZULU MIDDLE TESTERNAME", DN.VISION_ID_BACK, "a"), ("ZULU TESTERNAME", DN.VISION_ID_BACK, "b")]
        self.assertEqual(DN.pick(reads)[0], "")

    def test_brothers_front_and_back_stay_two_people(self):
        reads = [("AHMED SALEM RASHID TESTER", DN.VISION_ID_FRONT, "a"), ("TESTER KHALID SALEM", DN.VISION_ID_BACK, "b")]
        self.assertEqual(DN.pick(reads)[0], "")


if __name__ == "__main__":
    unittest.main()
