"""Audit 23 Dec 2026: M18 (negative wording read as Approved) and M19 (odd reference spellings)."""
import unittest
from unittest import mock

from zevbot.dc.codes import is_decided, plain_status, status_code
from zevbot.dc.refs import is_range, normalize_query_refs, parse_refs
from tests.zevbot import test_dc_accuracy as acc


class NegativeWording(unittest.TestCase):
    def test_a_refusal_is_not_an_approval(self):
        for s in ("Disapproved", "Not approved", "NOT APPROVED with comments", "Not been approved", "Cannot be approved"):
            self.assertEqual(status_code(s, "SD"), "D", s)

    def test_not_yet_is_still_open(self):
        for s in ("Not yet approved", "Not approved yet", "Awaiting to be approved", "Pending, to be approved"):
            self.assertEqual(status_code(s, "SD"), "UR", s)
            self.assertFalse(is_decided(s, "SD"), s)

    def test_revise_wins_over_a_later_approval(self):
        self.assertEqual(status_code("Revise and resubmit, to be approved after", "SD"), "C")

    def test_any_wording_between_not_and_approved(self):
        for s in ("Not fully approved", "Has not been formally approved", "NOT-APPROVED", "Un-approved", "Non-approved",
                  "Isn't approved", "Can\u2019t be approved", "No longer approved", "Dis-approved", "Not to be approved"):
            self.assertEqual(status_code(s, "SD"), "D", s)
        for s in ("To be approved", "Not yet been approved", "Not yet fully approved", "Has not yet been approved",
                  "Not been approved yet", "Will be approved"):
            self.assertEqual(status_code(s, "SD"), "UR", s)

    def test_two_decisions_in_one_text_are_unclear(self):
        for s in ("Previously disapproved, now approved", "Rev 0 disapproved; Rev 1 approved", "Rev 0 rejected; Rev 1 approved",
                  "Not yet approved on 1 Jan; approved on 5 Jan", "Samples to be approved, material approved",
                  "None of the items approved", "Not all items approved"):
            self.assertEqual(status_code(s, "SD"), "", s)
            self.assertEqual(plain_status(s, "SD"), "Not clear from the log", s)

    def test_an_approval_then_a_refusal_is_unclear(self):
        for s in ("Rev 0 approved; Rev 1 not approved", "Was approved, now not approved", "Approved by RE, not approved by CM",
                  "Approved, item 3 not approved", "Rev 0 approved; Rev 1 disapproved", "Rev 0 approved; Rev 1 not yet approved",
                  "Approved; not all items approved"):
            self.assertEqual(status_code(s, "SD"), "", s)

    def test_short_and_split_negatives_are_not_an_approval(self):
        for s in ("Isnt approved", "wasnt approved", "cant be approved", "hasnt been approved", "Not (fully) approved"):
            self.assertEqual(status_code(s, "SD"), "D", s)
        self.assertEqual(status_code("Not (yet) approved", "SD"), "UR")
        for s in ("Approved? Not yet", "Approved: No", "Approved?", "Approved - not yet", "Proceed once approved"):
            self.assertEqual(status_code(s, "SD"), "", s)
        self.assertEqual(status_code("On hold until approved", "SD"), "HOLD")
        self.assertEqual(status_code("Under review until it is approved", "SD"), "UR")

    def test_a_rejection_waiting_for_a_later_approval_stays_rejected(self):
        for s in ("Rejected, to be approved after correction", "Rejected, not yet approved",
                  "Rejected. Will be approved after correction"):
            self.assertEqual(status_code(s, "SD"), "D", s)

    def test_an_ncr_status_is_not_read_from_an_approval(self):
        for s, code in (("Closed, action not yet approved", "C"), ("Open, action to be approved", "O"),
                        ("Cancelled, not yet approved", "X")):
            self.assertEqual(status_code(s, "NCR"), code, s)

    def test_an_approval_that_is_not_whole_or_not_last_is_unclear(self):
        for s in ("Rev 0 approved; Rev 1 under review", "Approved & withdrawn", "Partially approved", "Partly approved",
                  "Approved in part", "Approved, partially"):
            self.assertEqual(status_code(s, "SD"), "", s)

    def test_a_word_that_could_mean_either_is_unclear(self):
        self.assertEqual(plain_status("Unapproved", "SD"), "Not clear from the log")

    def test_a_real_approval_stays_an_approval(self):
        for s, code in (("Approved", "A"), ("APPROVED", "A"), ("A", "A"), ("A - Approved", "A"), ("Fully approved", "A"),
                        ("No objection, approved", "A"), ("Approved, pending samples", "A"), ("Approved as noted", "B"),
                        ("Approved with comments", "B"), ("Approved as noted, not to be resubmitted", "B"),
                        ("Approved, item 3 to be approved", "A"), ("Approved - No comments", "A"),
                        ("Approved: no objection", "A"), ("Reviewed by consultant, approved", "A"),
                        ("Approved. Do not proceed until approved by others", "A"),
                        ("Partly delivered, approved", "A"), ("Approved with comments, item 3 not approved", "B")):
            self.assertEqual(status_code(s, "MAT"), code, s)


class OddSpellings(unittest.TestCase):
    DISC = {"HSE", "LAN", "ELE", "MEC"}

    def read(self, q):
        out = normalize_query_refs(q, self.DISC)
        return [r["key"] for r in parse_refs(out)], out

    def test_other_separators(self):
        for ref in ("SD\u2013ELE\u20130012", "SD\u2014ELE\u20140012", "SD\u2011ELE\u20110012", "SD_ELE_0012", "SD/ELE/0012",
                    "SD.ELE.0012", "SD \u2013 ELE \u2013 0012", "SD / ELE / 0012", "P1\u2013P2\u2013SD\u2013ELE\u2013AA\u2013BB\u20130012",
                    "P1_P2_SD_ELE_AA_BB_0012"):
            self.assertEqual(self.read(f"is {ref} approved?")[0], ["SD-ELE-0012"], ref)

    def test_a_revision_suffix_is_kept_as_the_revision(self):
        for ref in ("SD-ELE-0012-R1", "SD-ELE-0012_R01", "SD-ELE-0012\u2013Rev1", "SD_ELE_0012_01", "SD/ELE/0012/R1",
                    "P1-P2-SD-ELE-AA-BB-0012-R1"):
            keys, out = self.read(f"is {ref} approved?")
            self.assertEqual(keys, ["SD-ELE-0012"], ref)
            self.assertEqual(int(parse_refs(out)[0]["rev"]), 1, ref)
        keys, out = self.read("SD-ELE-12-R1")
        self.assertEqual((keys, int(parse_refs(out)[0]["rev"])), (["SD-ELE-12"], 1))         # never SD-ELE-1

    def test_every_reference_in_one_token_is_read(self):
        for q in ("SD-ELE-0012/SD-ELE-0013-R0", "SD/ELE/0012/SD/ELE/0013", "SD_ELE_0012,SD_ELE_0013",
                  "SD\u2013ELE\u20130012\u2013SD\u2013ELE\u20130013"):
            self.assertEqual(self.read(q)[0], ["SD-ELE-0012", "SD-ELE-0013"], q)

    def test_more_separators(self):
        for q in ("SD-ELE#0012", "SD-ELE-#0012", "SD/ELE#0012", "SD:ELE:0012", "SD\\ELE\\0012", "SD--ELE--0012",
                  "SD\uff0dELE\uff0d0012"):
            self.assertEqual(self.read(q)[0], ["SD-ELE-0012"], q)

    def test_a_reference_without_a_number_never_takes_the_next_ones_place(self):
        for q in ("SD-LAN/MS-ELE-0012", "SD/LAN/MS/ELE/0012", "MAT-LAN/MS-ELE#0012",
                  "SD-LAN-MS-ELE-0012"):
            self.assertNotIn("SD-LAN-0012", self.read(q)[0], q)
            self.assertNotIn("MAT-LAN-0012", self.read(q)[0], q)
        self.assertEqual(self.read("MAT-LAN/MS-ELE-0012")[0], ["MS-ELE-0012"])

    def test_a_revision_typed_after_a_space_is_read(self):
        for q in ("SD-ELE-0012 R1", "SD-ELE-0012 (R1)", "SD-ELE-0012, R01", "SD-ELE-0012 Rev-1", "SD-ELE-0012 rev 1",
                  "SD-ELE-0012_01", "sd ele 12 r1", "SD-ELE-0012_01-Door details",
                  "P1-SD-ELE-AA-0012_01-Door details", "SD-ELE-0012-R1-Door details", "P1-SD-ELE-AA-0012_01-05-11-2026",
                  "SD-ELE-12-01", "SD-ELE-12-1", "SD-ELE-0012/01", "sd ele 12/01", "P1-P2-SD-ELE-AA-BB-0012 R1"):
            out = self.read(q)[1]
            self.assertEqual([int(r["rev"] or -1) for r in parse_refs(out)], [1], (q, out))

    def test_numbers_joined_to_a_reference_are_references(self):
        two = ["SD-ELE-0012", "SD-ELE-0013"]
        for q in ("SD-ELE-0012/0013", "SD-ELE-0012 & 0013", "SD-ELE-0012 and 0013", "SD-ELE-0012, 0013", "SD-ELE-0012-0013",
                  "SD_ELE_0012_0013", "SD-ELE-0012 or #0013", "SD-ELE-0012 0013", "P1-SD-ELE-AA-0012/0013",
                  "SD-ELE-0012 و 0013", "SD-ELE-0012-00/0013", "SD-ELE-0012-01-0013", "SD-ELE-0012 - 0013",
                  "SD-ELE-0012\u20130013", "SD-ELE-0012 and no. 0013"):
            self.assertEqual(self.read(q)[0], two, q)
        self.assertEqual(self.read("SD-ELE-0012/0013, 0014 and 0015")[0], two + ["SD-ELE-0014", "SD-ELE-0015"])
        for q in ("SD-ELE-1012 and 1013", "are SD-ELE-1012, 1013 approved?", "SD-ELE-1012 & 1013, please", "SD-ELE-1012/1013 status",
                  "SD-ELE-1012 و 1013 معتمد؟"):
            self.assertEqual(self.read(q)[0], ["SD-ELE-1012", "SD-ELE-1013"], q)
        out = self.read("SD-ELE-0012 R0, 0013 R1 and 0014")[1]
        self.assertEqual([(r["key"], r["rev"]) for r in parse_refs(out)],
                         [("SD-ELE-0012", "0"), ("SD-ELE-0013", "1"), ("SD-ELE-0014", None)])

    def test_other_numbers_after_a_reference_stay_text(self):
        for q in ("SD-ELE-0012 and 3 others", "SD-ELE-0012, 12/11/2026", "SD-ELE-0012 on 5 Nov", "SD-ELE-0012 - 5 Nov",
                  "SD-ELE-0012 2026 plan", "SD-ELE-0012, 250 mm", "SD-ELE-0012 & 3 copies", "SD-ELE-0012/3 copies",
                  "SD-ELE-0012/20 Nov", "SD-ELE-0012, 050 123 4567", "SD-ELE-0012, 1000 pcs", "SD-ELE-0012/11/12",
                  "SD-ELE-0012, 2026", "SD-ELE-0012 and 2026 approved?", "SD-ELE-0012/2", "SD-ELE-0012/13", "SD-ELE-0012 & 13",
                  "SD-ELE-0012 rev 0 & 1", "SD-ELE-0012 to 2500 pcs"):
            self.assertEqual(self.read(q)[0], ["SD-ELE-0012"], q)
        for q in ("sd ele 12, 20 pcs", "sd ele 12, 20 mm", "sd ele 12, 20 Nov", "sd ele 12, 20 pages", "SD-ELE 12/11/2026",
                  "sd ele 12 & 20", "SD-ELE 12/01/2026", "sd ele 12 to 20 Nov"):
            self.assertEqual(self.read(q)[0], ["SD-ELE-12"], q)
        self.assertEqual(self.read("SD-ELE-012, 050 123 4567")[0], ["SD-ELE-012"])

    def test_a_revision_after_a_dash_or_slash_is_not_a_number(self):
        for q in ("SD-ELE-12-00", "SD-ELE-0012/00", "SD-ELE-0012/0", "sd ele 12-00", "SD-ELE-0012-00"):
            out = self.read(q)[1]
            self.assertEqual([(int(r["key"][7:]), int(r["rev"])) for r in parse_refs(out)], [(12, 0)], (q, out))

    def test_a_range_is_marked(self):
        for q in ("SD-ELE-0001 to 0005", "SD-ELE-0001-0005", "SD-ELE-0001 to SD-ELE-0005", "SD-ELE-0001 \u2013 0005",
                  "P1-SD-ELE-AA-0001_00 to P1-SD-ELE-AA-0005_01", "SD-ELE-0001 R0 to 0005", "SD-ELE-0001 till 0005",
                  "SD-ELE-0001 \u2013 SD-ELE-0005", "SD-ELE-0001 through 0005", "SD-ELE-0001 إلى 0005"):
            keys, out = self.read(q)
            self.assertEqual((keys, is_range(out)), (["SD-ELE-0001", "SD-ELE-0005"], True), (q, out))
        for q in ("SD-ELE-0001-0002", "SD-ELE-0001 to 0002", "SD-ELE-0001/0005", "SD-ELE-0001 and SD-ELE-0005"):
            self.assertFalse(is_range(self.read(q)[1]), q)

    def test_what_already_worked_and_ordinary_text_stay_as_typed(self):
        for q in ("is SD-ELE-0012 approved?", "SD-ELE-0046-00", "SD-ELE-0046-100", "SD-ELE-0012/2", "due 12/11/2026",
                  "BS-EN-206-1", "ceiling \u2013 status", "10.1.2.3", "and/or/12", "zone R2 ceiling"):
            self.assertEqual(normalize_query_refs(q, self.DISC), q)


class AnswersOnlyThatDocument(acc.Base):
    def setUp(self):
        super().setUp()
        self.svc = acc.DCService({"paths": {"master_logs": str(self.wb)}}, clock=lambda: acc.NOW, tmp_dir=self.tmp,
                                 memory=acc.TopicMemory(), state_dir=self.tmp / "s")

    def ask(self, q):
        return self.svc.lookup(q, "admin", q)

    def test_odd_spellings_find_the_same_document(self):
        want = self.ask("is MAT-ZGC-0042 approved?")
        self.assertEqual(want["status"], "found")
        for ref in ("MAT\u2013ZGC\u20130042", "MAT_ZGC_0042", "MAT/ZGC/0042"):
            self.assertEqual(self.ask(f"is {ref} approved?")["display"], want["display"], ref)

    def test_a_reference_that_cannot_be_read_is_not_found(self):
        for ref in ("MAT-ZGC-0042X", "MAT\u2013ZGC0042", "MAT-ZGC-A42", "MAT\u2013ZGC\u20139876"):
            res = self.ask(f"is {ref} approved?")
            self.assertEqual(res["status"], "not_found", (ref, res["display"]))
        self.assertEqual(self.ask("MAT-ZGC-9876 and MAT-ZGC-0042X")["status"], "not_found")
        self.assertRegex(self.ask("هل تم اعتماد MAT-ZGC-0042X؟")["display"], "[\u0600-\u06ff]")

    def test_a_hash_before_the_number_still_finds_it(self):
        for ref in ("MAT-ZGC#0042", "MAT-ZGC-#0042", "MAT/ZGC#42"):
            res = self.ask(f"is {ref} approved?")
            self.assertEqual(res["status"], "found", ref)
            self.assertIn("0042 (Rev 1)", res["display"], ref)

    def test_a_revision_stays_with_its_own_reference(self):
        self.assertIn("0042 (Rev 1)", self.ask("is MAT-ZGC-0042 and MAT-ZGC-9876-R0 approved?")["display"])
        for ref in ("MAT-ZGC-0042-R0", "ZZ-TEST-MAT-ZGC-AA-BB-0042-R0", "MAT_ZGC_0042_00"):
            self.assertIn("0042 (Rev 0)", self.ask(f"is {ref} approved?")["display"], ref)
        self.assertIn("0042 (Rev 0)", self.ask("is MAT-ZGC-0042-R0 and MAT-ZGC-9876 approved?")["display"])

    def test_a_missing_reference_is_named_beside_the_found_one(self):
        for q, gone in (("MAT-ZGC-0042 and MAT-ZGC-9876", "MAT-ZGC-9876"), ("MAT-ZGC-0042 and MAT-ZGC-0066X", "MAT-ZGC-0066X"),
                        ("MAT-ZGC-0042/MAT-ZGC-0066X", "MAT-ZGC-0066X"),
                        ("MAT-ZGC-0042, MAT-ZGC-0066 and MAT-ZGC-9876", "MAT-ZGC-9876"),
                        ("any update on MAT-ZGC-0042 and MAT-ZGC-9876", "MAT-ZGC-9876")):
            text = self.ask(q)["display"]
            self.assertIn("0042", text, q)
            self.assertIn(f"Not found: {gone}", text, q)
        self.assertIn("Not found: MAT-ZGC-9876", self.svc.timeline("MAT-ZGC-0042 and MAT-ZGC-9876", "admin")["display"])
        self.assertNotIn("Not found", self.ask("MAT-ZGC-0042 and MAT-ZGC-0066")["display"])
        arabic = self.ask("هل تم اعتماد MAT-ZGC-0042 و MAT-ZGC-9876؟")["display"]
        self.assertIn("MAT-ZGC-9876", arabic)
        self.assertNotIn("Not found", arabic)

    def test_the_revision_asked_is_the_one_answered(self):
        for q in ("is MAT-ZGC-0042 R0 approved?", "is MAT-ZGC-0042_00 approved?", "is mat zgc 42 r0 approved?", "is R0 of MAT-ZGC-0042 approved?",
                  "any update on MAT-ZGC-0042 R0", "هل كراسي MAT-ZGC-0042 R0 معتمد؟", "هل MAT-ZGC-0042 مراجعة 0 معتمد؟"):
            text = self.ask(q)["display"]
            self.assertRegex(text, "(Rev|مراجعة) 0", q)
            self.assertNotRegex(text, r"(Rev|مراجعة) 1\)", q)
        self.assertIn("(Rev 1)", self.ask("is rev 1 of MAT-ZGC-0042_00 approved?")["display"])      # "rev 1 of" says it
        self.assertIn("0042 (Rev 1)", self.ask("is MAT-ZGC-9876 R0 and MAT-ZGC-0042 approved?")["display"])

    def test_a_list_says_when_it_does_not_show_the_revision_asked(self):
        note = "Latest revisions shown, not MAT-ZGC-0042 Rev 0"
        res = self.ask("are MAT-ZGC-0042 R0 and MAT-ZGC-00077 approved?")
        self.assertIn(note, res["display"])
        self.assertNotRegex(res["display"], r"\*?(Yes|No)\b")
        self.assertNotIn("Latest revisions shown", self.ask("are MAT-ZGC-0042 R1 and MAT-ZGC-00077 approved?")["display"])
        self.assertNotIn("Latest", self.ask("هل تم اعتماد MAT-ZGC-0042 R0 و MAT-ZGC-00077؟")["display"])

    def test_every_number_asked_is_answered_or_named(self):
        for q in ("MAT-ZGC-0042/0066", "MAT-ZGC-0042 & 0066", "MAT-ZGC-0042-00066"):
            text = self.ask(f"are {q} approved?")["display"]
            self.assertTrue("MAT-ZGC-0042" in text and "MAT-ZGC-0066" in text, (q, text))
        self.assertIn("Not found: MAT-ZGC-9876", self.ask("is MAT-ZGC-0042/9876 approved?")["display"])

    def test_a_shared_type_never_moves_to_the_other_reference(self):
        for q in ("is MAT-ZGC/MS-ZGC-0077 approved?", "is MAT/ZGC/MS/ZGC/0077 approved?"):
            self.assertEqual(self.ask(q)["status"], "not_found", q)
        self.assertIn("MS-ZGC-0019", self.ask("MAT-ZGC/MS-ZGC-0019")["display"])

    def test_an_arabic_question_names_the_unreadable_reference_too(self):
        for q in ("هل تم اعتماد MAT-ZGC-0042 و MAT-ZGC-0066X؟", "هل كراسي MAT-ZGC-0042، MAT-ZGC-0066X، معتمد"):
            text = self.ask(q)["display"]
            self.assertIn("0042", text, q)
            self.assertRegex(text, "غير موجود: MAT-ZGC-0066X(?!\u060c)", q)

    def test_the_safe_minimum_keeps_the_not_found_note(self):
        with mock.patch.object(self.svc, "_violations", return_value=[{"rule": "x", "key": "MAT-ZGC-0042"}]):
            res = self.ask("is MAT-ZGC-0042 and MAT-ZGC-9876 approved?")
        self.assertEqual(res.get("guard"), "safe_minimum")
        self.assertEqual(res["display"].count("Not found: MAT-ZGC-9876"), 1)

    def test_an_arabic_not_approved_question_gets_no_yes(self):
        for q in ("هل MAT-ZGC-00077 غير معتمد؟", "هل MAT-ZGC-00077 غير موافق عليه؟"):
            self.assertNotIn("نعم", self.ask(q)["display"], q)
        self.assertIn("نعم", self.ask("هل MAT-ZGC-00077 معتمد؟")["display"])


class LinkedNumbers(acc.Base):
    ROWS = [("0001", "0", "A"), ("0002", "0", "A"), ("0003", "0", "D"), ("0004", "0", "UR"), ("0005", "0", "A"), ("0012", "0", "C"),
            ("0012", "1", "A"), ("0020", "0", "A")]

    def setUp(self):
        rows = [(30 + i, [f"ZZ-TEST-MAT-ZGC-AA-BB-{n}", rev, f"Linked Item {n}", acc.DT(2026, 10, 1 + i),
                          "" if code == "UR" else acc.DT(2026, 10, 20), code], False) for i, (n, rev, code) in enumerate(self.ROWS)]
        with mock.patch.object(acc, "MT_ROWS", acc.MT_ROWS + rows):
            super().setUp()
        self.svc = acc.DCService({"paths": {"master_logs": str(self.wb)}}, clock=lambda: acc.NOW, tmp_dir=self.tmp,
                                 memory=acc.TopicMemory(), state_dir=self.tmp / "s")

    def ask(self, q):
        return self.svc.lookup(q, "admin", q)

    def test_a_range_gets_no_yes(self):
        for q in ("are MAT-ZGC-0001 to 0005 approved?", "are MAT-ZGC-0001-0005 approved?",
                  "are MAT-ZGC-0001 to MAT-ZGC-0005 approved?", "is MAT-ZGC-0001 to 9999 approved?"):
            text = self.ask(q)["display"]
            self.assertNotRegex(text, r"(?i)\b(yes|no),|Answer:", q)
            self.assertIn("MAT-ZGC-0001" if "9999" not in q else "0001", text, q)
            self.assertEqual(text.count("Only the first and last are shown"), 1, q)
        self.assertIn("0005", self.ask("MAT-ZGC-0001 to 0005")["display"])
        self.assertIn("Yes", self.ask("are MAT-ZGC-0001 and 0002 approved?")["display"])
        self.assertNotIn("Only the", self.ask("هل تم اعتماد MAT-ZGC-0001 إلى 0005؟")["display"])
        self.assertIn("المعروض الأول والأخير فقط", self.ask("هل تم اعتماد MAT-ZGC-0001 إلى 0005؟")["display"])

    def test_every_way_to_say_a_range_gets_no_yes(self):
        for q in ("are all between MAT-ZGC-0001 and 0005 approved?", "are all between MAT-ZGC-0001 and MAT-ZGC-0005 approved?",
                  "are all between the submittals MAT-ZGC-0001 and 0005 approved?", "are MAT-ZGC-0001 up to 0005 approved?",
                  "are MAT-ZGC-0001 upto 0005 approved?", "are MAT-ZGC-0001 and up to 0005 approved?",
                  "are MAT-ZGC-0001 up to MAT-ZGC-0005 approved?"):
            text = self.ask(q)["display"]
            self.assertNotIn("Yes", text, q)
            self.assertTrue("MAT-ZGC-0005" in text and "Only the first and last are shown" in text, (q, text))
        for word in ("لغاية", "لحد", "حتى", "إلى", "الى"):
            for q in (f"هل تم اعتماد MAT-ZGC-0001 {word} 0005؟", f"هل تم اعتماد MAT-ZGC-0001 {word} MAT-ZGC-0005؟"):
                text = self.ask(q)["display"]
                self.assertNotIn("نعم", text, q)
                self.assertTrue("MAT-ZGC-0005" in text and "المعروض الأول والأخير فقط" in text, (q, text))
        text = self.ask("هل تم اعتماد كل ما بين MAT-ZGC-0001 و 0005؟")["display"]
        self.assertNotIn("نعم", text)
        self.assertIn("المعروض الأول والأخير فقط", text)
        for q in ("are MAT-ZGC-0001 and 0002 approved?", "are MAT-ZGC-0001 and MAT-ZGC-0005 approved?"):
            self.assertIn("Yes", self.ask(q)["display"], q)

    def test_every_spelling_of_rev_0_is_answered_as_rev_0(self):
        for ref in ("0012 - 00", "0012 / 00", "0012.00", "0012:00", "0012 version 0", "0012 (version 0)", "0012 \u2013 00"):
            text = self.ask(f"is MAT-ZGC-{ref} approved?")["display"]
            self.assertIn("0012 (Rev 0)", text, ref)
            self.assertNotIn("Yes", text, ref)
        self.assertIn("0012 (Rev 0)", self.ask("is version 0 of MAT-ZGC-0012 approved?")["display"])
        for rest in ("- 05 Nov", "- 00:30", "/ 00 971 50 123 4567", "- 0 comments", "- 000", "12:00", "at 12.00", "- 5"):
            self.assertIn("0012 (Rev 1)", self.ask(f"MAT-ZGC-0012 {rest}")["display"], rest)
        for q in ("mat zgc 12:00", "mat zgc 12.00"):                                    # a time or an amount
            self.assertNotIn("(Rev 0)", self.ask(q)["display"], q)

    def test_the_range_note_survives_the_safe_minimum(self):
        with mock.patch.object(self.svc, "_violations", return_value=[{"rule": "x", "key": "MAT-ZGC-0001"}]):
            res = self.ask("are MAT-ZGC-0001 to 0005 approved?")
        self.assertEqual((res.get("guard"), res["display"].count("Only the first and last are shown")), ("safe_minimum", 1))

    def test_a_revision_is_not_another_document(self):
        for q in ("is MAT-ZGC-12-00 approved?", "is MAT-ZGC-0012 rev 0 & 1 approved?", "is MAT-ZGC-0012/00 approved?",
                  "is MAT-ZGC-0012/0 approved?"):
            text = self.ask(q)["display"]
            self.assertIn("0012 (Rev 0)", text, q)
            self.assertNotRegex(text, "Yes|Not found|0001", q)
        self.assertIn("0012 (Rev 1)", self.ask("is MAT-ZGC-0012/01 approved?")["display"])

    def test_other_numbers_are_not_documents(self):
        for q in ("is MAT ZGC 12, 20 pcs approved?", "is MAT ZGC 12, 20 mm approved?", "is MAT ZGC 12, 20 Nov approved?",
                  "is MAT ZGC 12, 20 pages approved?", "is MAT-ZGC-0002 & 3 copies approved?", "is MAT-ZGC-0002/3 copies approved?",
                  "is MAT-ZGC-0002/20 Nov approved?", "is MAT-ZGC-0002, 050 123 4567 approved?",
                  "is MAT-ZGC-0002, 1000 pcs approved?", "is MAT-ZGC 12/11/2026 approved?", "is MAT-ZGC-0002/11/12 approved?",
                  "is MAT-ZGC-0002, 2026 approved?"):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
            self.assertNotIn("Not found", res["display"], q)


if __name__ == "__main__":
    unittest.main()
