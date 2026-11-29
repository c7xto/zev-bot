"""A bare or partial number is not a search key (owner's rule): ask like a document controller would, never count or
verdict. Synthetic log: number 12 = SD-ARC + MS-STR (two), 33 = six references, 1250 = one (WIR-STR), 7 = none."""
from __future__ import annotations

import datetime as _dt
import re
import unittest

from zevbot.dc import numbers as N
from zevbot.dc import submittal_ask as SA
from zevbot.dc.service import DCService
from tests.zevbot.test_dc_lookup import DCCase
from tests.fixtures.dc_synthetic import make_workbook

DT = _dt.date
ROWS = [
    ("ZZ-TEST-SD-ARC-AA-BB-0012", "0", "Stair General Arrangement", DT(2026, 9, 1), DT(2026, 9, 10), "B"),
    ("ZZ-TEST-MS-STR-AA-BB-0012", "0", "Concrete Pour Sequence", DT(2026, 10, 1), "", "UR"),
    ("ZZ-TEST-MAT-ARC-AA-BB-0033", "0", "Door Hardware", DT(2026, 9, 2), DT(2026, 9, 12), "A"),
    ("ZZ-TEST-SD-ARC-AA-BB-0033", "0", "Window Details", DT(2026, 9, 3), DT(2026, 9, 13), "C"),
    ("ZZ-TEST-MS-STR-AA-BB-0033", "0", "Shotcrete Method", DT(2026, 10, 2), "", "UR"),
    ("ZZ-TEST-PRQ-ARC-AA-BB-0033", "0", "Paint Supplier", DT(2026, 8, 3), DT(2026, 8, 20), "B"),
    ("ZZ-TEST-TEC-GEN-AA-BB-0033", "0", "Load Schedule", DT(2026, 10, 3), "", "UR"),
    ("ZZ-TEST-RFI-LAN-AA-BB-0033", "0", "Edging Query", DT(2026, 10, 4), DT(2026, 10, 8), "R"),
    ("ZZ-TEST-WIR-STR-AA-BB-1250", "0", "Slab Inspection", DT(2026, 11, 2), DT(2026, 11, 3), "B"),
    ("ZZ-TEST-MAT-ARC-AA-BB-0101", "0", "Floor Tiles", DT(2026, 9, 5), DT(2026, 9, 15), "A"),
    ("ZZ-TEST-SD-ARC-AA-BB-0101", "0", "Ceiling Layout", DT(2026, 9, 6), "", "UR"),
]
BARE = ["submittal 12", "no 12", "no. 12", "#12", "item 12", "number 12", "rev 2 of 12", "is submittal no 12 approved?",
        "رقم 12", "رقم ١٢ معتمد؟", "هل رقم 12 معتمد؟"]


class TestExtract(unittest.TestCase):
    def test_numbers(self):
        for q, want in (("submittal 12", ["12"]), ("#12", ["12"]), ("رقم ١٢", ["12"]), ("rev 2 of 14", ["14"]),
                        ("pending over 14 days", []), ("pending 21+ days", []), ("more than 30 days", []), ("returned on 12 Nov", []), ("meeting at 4:30 pm", []),
                        ("item 5 and 7", ["5", "7"]), ("SD-ARC-0012", []), ("SD12", []), ("revision 03", []),
                        ("is submittal no 12 approved?", ["12"]), ("مراجعة 2 من 14", ["14"])):
            self.assertEqual(N.extract_numbers(q), want, q)

    def test_index_and_candidates(self):
        idx = N.number_index(["SD-ARC-0012", "MS-STR-0012", "MAT-ARC-012", "SD-ELE-0100", "bad"])
        self.assertEqual(idx[12], ["MAT-ARC-012", "MS-STR-0012", "SD-ARC-0012"])           # one number, any spelling; type order
        self.assertEqual(N.candidates(idx, 12, types={"SD"}), ["SD-ARC-0012"])
        self.assertEqual(N.candidates(idx, 12, discs={"STR"}), ["MS-STR-0012"])
        self.assertEqual(N.candidates(idx, 99), [])
        self.assertEqual(N.example_ref(["SD-ARC-0001", "SD-ARC-0002", "MS-STR-0001"], [], 12), "SD-ARC-0012")
        self.assertEqual(N.example_ref(["SD-ARC-0001"], ["MS-STR-0012"], 12), "MS-STR-0012")


class TestBareNumbers(DCCase):
    def setUp(self):
        super().setUp()
        make_workbook(self.wb, rows=ROWS)
        self.svc = self.service()

    def ask_n(self, q, sender=None):
        return self.ask(q, sender or f"n-{abs(hash(q))}")

    def assert_no_counts_or_verdict(self, res):
        d = res["display"]
        self.assertNotRegex(d, r"items are|Reply LIST|items match|\d+ (Shop|Material|Method|NCR)")
        self.assertFalse(re.match(r"^(Yes|No[:,]|Not (yet|sure)|Mixed)", d), d)

    def test_a_number_with_no_match_asks_with_a_real_prefix_example(self):
        for q in ("submittal 7", "no 7", "#7", "item 7", "is submittal no 7 approved?", "rev 2 of 7"):
            res = self.ask_n(q)
            self.assertEqual(res["status"], "ambiguous", q)
            self.assert_no_counts_or_verdict(res)
            self.assertRegex(res["display"], r"full reference \(for example [A-Z]{2,3}-[A-Z]{2,3}-0007\)", q)
            self.assertIn("subject", res["display"])
            self.assertEqual(len(res["display"].splitlines()), 4, q)                    # one short card

    def test_a_unique_number_answers_that_item_and_names_it(self):
        for q in ("is submittal no 1250 approved?", "no 1250", "#1250", "wir 1250", "item 1250 status"):
            res = self.ask_n(q)
            self.assertEqual(res["status"], "found", q)
            lines = res["display"].splitlines()
            self.assertIn("ℹ️ *Note:* Taken as WIR-STR-1250 (the only item numbered 1250).", lines, q)
            self.assertIn("ZZ-TEST-WIR-STR-AA-BB-1250", res["display"], q)
        first = self.ask_n("is submittal no 1250 approved?")["display"].splitlines()
        self.assertEqual(first[0].split("*")[1][:3], "Yes")                              # the verdict is the heading
        self.assertTrue(first[1].startswith("ℹ️ *Note:* Taken as"))

    def test_two_to_five_matches_are_numbered_choices_never_a_pick(self):
        for q in ("submittal 12", "no 12", "#12", "rev 2 of 12", "item 12"):
            res = self.ask_n(q)
            self.assertEqual(res["status"], "ambiguous", q)
            lines = res["display"].splitlines()
            self.assertEqual(lines[0], "❓ *Which one do you mean by 12?*", q)
            self.assertEqual(lines[2], "1. *MS-STR-0012* · Concrete Pour Sequence", q)             # the log's type order
            self.assertEqual(lines[3], "2. *SD-ARC-0012* · Stair General Arrangement", q)
            self.assertEqual(lines[-1], "_Send the full reference._")
            self.assert_no_counts_or_verdict(res)
            self.assertEqual([o["ref"] for o in res["options"]], ["MS-STR-0012", "SD-ARC-0012"])

    def test_more_than_five_asks_for_a_reference_subject_or_keyword(self):
        res = self.ask_n("no 33")                                                  # six references numbered 33
        self.assertEqual(res["status"], "ambiguous")
        self.assertRegex(res["display"], r"full reference \(for example MAT-ARC-0033\)")
        self.assertEqual(len(res["display"].splitlines()), 4)
        self.assertNotIn("1.", res["display"])
        self.assert_no_counts_or_verdict(res)

    def test_a_type_without_a_discipline_narrows_to_one_sheet(self):
        res = self.ask_n("SD 12")                                                  # SD-ARC-0012 only
        self.assertEqual(res["status"], "found")
        self.assertIn("Taken as SD-ARC-0012", res["display"])
        self.assertIn("Taken as MS-STR-0012", self.ask_n("MS 12")["display"])
        res = self.ask_n("SD 33")                                                  # one SD numbered 33
        self.assertIn("Taken as SD-ARC-0033", res["display"])
        both = self.ask_n("SD 101")                                                # SD-ARC-0101
        self.assertEqual(both["status"], "found")
        self.assertEqual(self.ask_n("SD 7")["status"], "ambiguous")                # none: ask

    def test_the_word_submittal_means_submittal_types_only(self):
        res = self.ask_n("submittal 33")                                           # RFI-LAN-0033 is not a submittal: 5 choices
        self.assertEqual(res["status"], "ambiguous")
        self.assertNotIn("RFI", res["display"])
        self.assertEqual(len(res["options"]), 5)
        self.assertEqual(self.ask_n("rfi 33")["status"], "found")
        self.assertIn("Taken as WIR-STR-1250", self.ask_n("submittal 1250")["display"])   # a preference, not a wall

    def test_discipline_and_status_narrow_further(self):
        self.assertIn("Taken as MS-STR-0033", self.ask_n("STR 33 method")["display"])
        self.assertIn("Taken as MS-STR-0033", self.ask_n("MS 33")["display"])
        res = self.ask_n("code A no 33")                                           # A: only MAT-ARC-0033 is Code A
        self.assertIn("Taken as MAT-ARC-0033", res["display"])
        self.assertEqual(self.ask_n("approved no 33")["status"], "ambiguous")      # approved = Code A or B: both
        self.assertEqual(self.ask_n("ARC 12")["status"], "found")                  # discipline: SD-ARC-0012
        self.assertEqual(self.ask_n("approved no 33?")["status"], "ambiguous")     # a question is not a filter

    def test_a_full_reference_is_still_an_exact_lookup(self):
        res = self.ask_n("SD-ARC-0012")
        self.assertEqual(res["status"], "found")
        self.assertNotIn("Taken as", res["display"])
        self.assertIn("Stair General", res["display"])

    def test_a_number_with_a_title_word_is_a_title_search(self):
        res = self.ask_n("stair 12")
        self.assertEqual(res["status"], "found")
        self.assertNotIn("Taken as", res["display"])

    def test_numbers_that_are_not_item_numbers_do_not_ask(self):
        for q in ("which submittals are pending over 14 days?", "approved SD returned on 12 Nov", "rev 2"):
            res = self.ask_n(q)
            self.assertNotIn("Send the full reference", res["display"], q)
            self.assertNotIn("Taken as", res["display"], q)
            self.assertNotIn("Which one do you mean", res["display"], q)
            self.assertNotEqual(res["status"], "found" if "Taken as" in res["display"] else "", q)

    def test_the_timeline_tool_follows_the_same_rule(self):
        self.assertEqual(self.svc.timeline("no 12", "admin", "t1")["status"], "ambiguous")
        self.assertIn("Which one do you mean by 12?", self.svc.timeline("no 12", "admin", "t1")["display"])
        res = self.svc.timeline("submittal 1250", "admin", "t2")
        self.assertEqual(res["status"], "found")
        self.assertIn("Taken as WIR-STR-1250", res["display"])
        self.assertEqual(self.svc.timeline("no 7", "admin", "t3")["status"], "ambiguous")

    def test_a_follow_up_does_not_turn_a_number_into_the_last_item(self):
        self.ask("SD-ARC-0012", "f1")
        res = self.ask("no 7", "f1")                                               # not "it": a number alone asks
        self.assertEqual(res["status"], "ambiguous")
        self.assertIn("full reference", res["display"])


class TestArabicNumbers(DCCase):
    def setUp(self):
        super().setUp()
        make_workbook(self.wb, rows=ROWS)
        self.svc = self.service()

    def test_arabic_bare_number_asks_in_arabic(self):
        for q in ("رقم 7 معتمد؟", "رقم ٧", "هل رقم 7 معتمد؟", "بند 7"):
            res = self.ask(q, f"a-{q}")
            self.assertEqual(res["status"], "ambiguous", q)
            self.assertTrue(res["display"].startswith("❓ *أي بند تقصد؟*"), res["display"])
            self.assertRegex(res["display"], r"\(مثل [A-Z]{2,3}-[A-Z]{2,3}-0007\)")
            self.assertNotIn("items are", res["display"])
            self.assertEqual(len(res["display"].splitlines()), 4)

    def test_arabic_choices_and_unique_match(self):
        res = self.ask("رقم 12 معتمد؟", "a1")
        lines = res["display"].splitlines()
        self.assertEqual(lines[0], "❓ *أي واحد تقصد بالرقم 12؟*")
        self.assertEqual(lines[2], "1. *MS-STR-0012* · Concrete Pour Sequence")
        self.assertEqual(lines[-1], "_أرسل رقم المرجع كاملاً._")
        res = self.ask("رقم 1250 معتمد؟", "a2")
        self.assertEqual(res["status"], "found")
        self.assertIn("ℹ️ *ملاحظة:* اعتبرته WIR-STR-1250 (البند الوحيد بالرقم 1250).", res["display"].splitlines())
        res = self.ask("رقم ١٢٥٠", "a3")                                           # Arabic-Indic digits
        self.assertIn("WIR-STR-1250", res["display"])

    def test_arabic_numbers_more_than_five(self):
        res = self.ask("رقم 33", "a4")
        self.assertEqual(res["status"], "ambiguous")
        self.assertRegex(res["display"], r"\(مثل MAT-ARC-0033\)")
        self.assertNotIn("1.", res["display"])


class TestSubmittalAskDoesNotTakeNumbers(unittest.TestCase):
    """The submittal-list questions (zevbot.dc.submittal_ask) never swallow a vague number: it must reach dc_lookup."""
    TODAY = DT(2026, 11, 13)

    def test_bare_number_questions_are_not_list_questions(self):
        for q in BARE + ["pending submittal 12", "what is pending for submittal no 12", "approved no 12 this week",
                         "رقم 12 المعلق", "submittal 12 returned today?"]:
            self.assertIsNone(SA.parse(q, self.TODAY), q)

    def test_real_list_questions_still_parse(self):
        self.assertEqual(SA.parse("what was approved this week", self.TODAY).kind, "approved")
        self.assertEqual(SA.parse("what's pending with the consultant over 14 days", self.TODAY).min_days, 14)


NOT_ITEMS = ["what was approved in 2026", "approved submittals 2026", "latest 5 submittals", "show me 5 pending submittals",
             "12 submittals pending?", "top 12 pending submittals", "last 12 approved", "ok 12", "at 12",
             "approved in Nov 2026", "what was approved this week of 2026",
             "آخر 12 مقدمات", "آخر 5 مقدمات", "المعلق اكثر من 14", "ماذا اعتمد في سنة 2026", "المقدمات المعتمدة 2026"]


class TestNumbersThatAreNotItems(DCCase):
    """Years, counts before a noun and 'ok 12' are not item numbers: no pick, no choices, no ask line."""

    def setUp(self):
        super().setUp()
        make_workbook(self.wb, rows=ROWS)
        self.svc = self.service()

    def test_extract_gives_no_item_number(self):
        for q in NOT_ITEMS:
            self.assertEqual(N.extract_numbers(q), [], q)

    def test_lookup_never_picks_or_asks_for_them(self):
        for q in NOT_ITEMS:
            res = self.ask(q, f"x-{abs(hash(q))}")
            d = res["display"]
            for bad in ("Taken as", "Which one do you mean", "I can't tell which item", "اعتبرته", "أي واحد تقصد", "لا أستطيع تحديد البند"):
                self.assertNotIn(bad, d, q)
            self.assertNotRegex(d, r"(?m)^\d\. \*", q)

    def test_item_cues_still_count(self):
        for q, want in (("item 2026", ["2026"]), ("no 12", ["12"]), ("SD 12", ["12"]), ("12?", ["12"]),
                        ("is 12 approved?", ["12"]), ("approved 12?", ["12"]), ("1,250", ["1250"]), ("رقم 1,250", ["1250"]),
                        ("MAT 3", ["3"]), ("بند ٧", ["7"])):
            self.assertEqual(N.extract_numbers(q), want, q)

    def test_near_numbers_are_not_the_number(self):
        res = self.ask("no 10", "near1")                    # 101 exists, 10 does not
        self.assertIn("Which item do you mean?", res["display"])
        res = self.ask("no 12", "near2")
        keys = re.findall(r"\*([A-Z]{2,3}-[A-Z]{2,3}-\d{4})\*", res["display"])
        self.assertEqual(keys, ["MS-STR-0012", "SD-ARC-0012"])    # not 0120 / 1012 / 0101
        res = self.ask("رقم 10", "near3")
        self.assertIn("أي بند تقصد؟", res["display"])

    def test_two_item_numbers_ask_once_and_pick_neither(self):
        for q, head in (("is 1250 approved or 12?", "❓ *Which items do you mean?*"), ("رقم 1250 أو 12", "❓ *أي بنود تقصد؟*")):
            res = self.ask(q, f"m-{abs(hash(q))}")
            self.assertEqual(res["status"], "ambiguous", q)
            self.assertTrue(res["display"].startswith(head), res["display"])
            self.assertEqual(len(res["display"].splitlines()), 4)
            self.assertNotIn("Taken as", res["display"])

    def test_thousands_comma_is_one_number(self):
        res = self.ask("is submittal no 1,250 approved?", "c1")
        self.assertIn("Taken as WIR-STR-1250", res["display"])

    def test_timeline_skips_unknown_arabic_like_lookup(self):
        res = self.svc.timeline("لوحة التحكم 2", "admin", "t9")
        self.assertNotIn("اعتبرته", res["display"])
        self.assertNotIn("Taken as", res["display"])

    def test_submittal_ask_passes_days_years_and_counts_through(self):
        t = DT(2026, 11, 13)
        self.assertEqual(SA.parse("المعلق اكثر من 14", t).min_days, 14)
        self.assertEqual(SA.parse("what was approved this week of 2026", t).kind, "approved")
        self.assertEqual(SA.parse("what's pending with the consultant over 14 days", t).min_days, 14)
        self.assertIsNone(SA.parse("submittal 12 returned today?", t))


class TestLane5(DCCase):
    """CM / PO are not item cues, a year after a type needs an explicit cue, several numbers ask once, Arabic and English
    follow the same bare-number rule (lookup and timeline)."""

    def setUp(self):
        super().setUp()
        make_workbook(self.wb, rows=ROWS)
        self.svc = self.service()

    PICKS = ("Taken as", "Which one do you mean", "I can't tell which item", "اعتبرته", "أي واحد تقصد", "لا أستطيع تحديد البند")

    def assert_no_item_search(self, res, q):
        for bad in self.PICKS:
            self.assertNotIn(bad, res["display"], q)

    def test_cm_and_po_are_not_item_cues(self):
        for q in ("CM 12", "PO 4500", "po 12", "cm 33", "GRN 12", "LPO 1250", "VAT 12", "PO 4500 status", "is CM 12 approved?"):
            self.assertEqual(N.extract_numbers(q), [], q)
            self.assert_no_item_search(self.ask(q, f"c-{q}"), q)
            self.assert_no_item_search(self.svc.timeline(q, "admin", f"t-{q}"), q)

    def test_real_type_and_discipline_codes_still_cue(self):
        for q, want in (("SD 12", ["12"]), ("sd 12", ["12"]), ("MS 12", ["12"]), ("WIR 1250", ["1250"]), ("ARC 12", ["12"]),
                        ("PRQ 33", ["33"]), ("MAT 3", ["3"]), ("MT 3", ["3"]), ("rfi 33", ["33"]),
                        # disciplines come from the log (ZLA, GEO, IRR, ZGC ...), not from a fixed list
                        ("ZLA 12", ["12"]), ("IRR 33", ["33"]), ("GEO 7", ["7"]), ("is ZLA 12 approved?", ["12"])):
            self.assertEqual(N.extract_numbers(q), want, q)
        for q in ("sam 12", "Sam 12 bags", "mat 12 pcs", "mt 12", "ms 12", "OK 12", "AT 12"):   # words, not codes
            self.assertEqual(N.extract_numbers(q), [], q)
        for q in ("PO no 4500", "PO # 4500"):                       # an explicit cue still names a number; the router ignores these
            self.assertEqual(N.extract_numbers(q), [q.split()[-1]], q)

    def test_a_year_dropped_for_its_weak_cue_still_links_the_next_number(self):
        self.assertEqual(N.extract_numbers("SD 2026 and 12"), ["12"])
        self.assertEqual(N.extract_numbers("SD 12 or 2026"), ["12"])
        self.assertEqual(N.extract_numbers("2026 and 12"), ["12"])      # bare question: the year is dropped, the 12 is asked about

    def test_a_year_after_a_type_is_not_an_item_number(self):
        for q in ("SD 2026", "sd 2026", "MAT 2025", "WIR 2026", "submittal 2026", "ARC 2027", "material 2026", "SD 2026?",
                  "المقدم 2026", "approved in 2026", "2026"):
            self.assertEqual(N.extract_numbers(q), [], q)
        for q in ("SD no 2026", "SD #2026", "SD ref 2026", "item 2026", "SD no. 2026", "رقم 2026", "SD رقم 2026"):
            self.assertEqual(N.extract_numbers(q), ["2026"], q)
        self.assertEqual(N.extract_numbers("SD 2019"), ["2019"])                # not a year in range: an item number
        res = self.ask("SD 2026", "y1")
        self.assert_no_item_search(res, "SD 2026")
        res = self.ask("SD no 2026", "y2")                                      # explicit cue: asked, never guessed
        self.assertIn("Which item do you mean?", res["display"])

    def test_several_numbers_are_all_found(self):
        for q, want in (("is 1250 approved or 12?", ["1250", "12"]), ("12,5", ["12", "5"]), ("item 5 and 7", ["5", "7"]),
                        ("SD 12 and MS 14", ["12", "14"]), ("SD 12 MS 14", ["12", "14"]), ("no 12, 13", ["12", "13"]),
                        ("12 & 14", ["12", "14"]), ("رقم 12 و 14", ["12", "14"]), ("هل 12 أو 14 معتمد؟", ["12", "14"]),
                        ("12،5", ["12", "5"]), ("١٢ و ١٤", ["12", "14"]), ("12.5", [])):
            self.assertEqual(N.extract_numbers(q), want, q)

    def test_several_numbers_ask_one_line_naming_them(self):
        for q, head, asked in (("is 1250 approved or 12?", "❓ *Which items do you mean?*", "1250, 12"),
                               ("12,5", "❓ *Which items do you mean?*", "12, 5"),
                               ("هل 12 أو 14 معتمد؟", "❓ *أي بنود تقصد؟*", "12، 14")):
            for res in (self.ask(q, f"m-{q}"), self.svc.timeline(q, "admin", f"mt-{q}")):
                self.assertEqual(res["status"], "ambiguous", q)
                self.assertTrue(res["display"].startswith(head), res["display"])
                self.assertIn(asked, res["display"].splitlines()[1])
                self.assertEqual(len(res["display"].splitlines()), 4)
                self.assertNotIn("Taken as", res["display"])

    def test_arabic_and_english_phrasings_find_the_same_number(self):
        pairs = (("is 12 approved?", "هل 12 معتمد؟"), ("is item 12 pending?", "هل البند 12 معلق؟"),
                 ("12 returned?", "12 رجع؟"), ("12 rejected?", "12 مرفوض؟"), ("status of 12", "حالة 12"),
                 ("is 12 accepted?", "هل 12 مقبول؟"), ("12 submitted?", "هل 12 مقدم؟"),
                 ("what is the status of 12?", "ما حالة 12؟"), ("item 12", "بند 12"), ("no 12", "رقم 12"),
                 ("ref 12", "المرجع 12"), ("the item 12", "البند 12"), ("is 12 closed?", "هل 12 مغلق؟"))
        for en, ar in pairs:
            self.assertEqual(N.extract_numbers(en), ["12"], en)
            self.assertEqual(N.extract_numbers(ar), ["12"], ar)

    def test_arabic_lookup_and_timeline_both_apply_the_bare_number_rule(self):
        for q in ("هل 12 معتمد؟", "رقم 12", "هل 12 أو 14 معتمد؟"):
            a, b = self.ask(q, f"pa-{q}"), self.svc.timeline(q, "admin", f"pb-{q}")
            self.assertEqual(a["status"], "ambiguous", q)
            self.assertEqual(b["status"], a["status"], q)
            for res in (a, b):
                self.assertNotRegex(res["display"], r"items are|Reply LIST|^نعم|^لا،", q)

    def test_arabic_timeline_reply_equals_lookup_reply_service_side(self):
        """Fixed in lane D-A: _number_resolve decided "is this a question" on the TRANSLATED query, which lost the Arabic
        question mark, so a status word narrowed the candidates in dc_timeline. It now also reads ctx["raw"]."""
        for q in ("هل 12 معتمد؟", "هل البند 12 معلق؟"):
            a, b = self.ask(q, f"pc-{q}"), self.svc.timeline(q, "admin", f"pd-{q}")
            self.assertEqual(a["status"], "ambiguous", q)
            self.assertEqual(a["display"].splitlines()[0], b["display"].splitlines()[0], q)

    def test_asks_about_item(self):
        for q in ("item 12", "# 12 status", "رقم 12 معتمد", "SD 12", "is item 12 pending?", "ref 12",
                  "is submittal 12 approved?", "هل البند 12 معلق؟", "رقم 12", "بند 12", "رقم12", "للبند 12", "برقم 12"):
            self.assertTrue(N.asks_about_item(q), q)
        for q in ("12", "٣", "#12", "CM 12", "I need 12 bags", "SD 2026", "",
                  # other words around a cue word: the classifier decides, not this rule
                  "Truck no 4521 leaving with 20 bags", "truck no 4521", "plate no 12345", "vehicle number 54321",
                  "سيارة رقم 12345", "need material 12 bags", "material 20 pcs going out", "I request 12 bags of cement",
                  "item 3 pallets leaving site", "رقم 12 كيس", "PO no 4500", "PO # 4500", "invoice no 123", "#1014",
                  "#12 ok", "item 12 ok", "ok item 12", "approve item 12", "send item 12", "gp no 1014", "pass no 1014",
                  "about 12", "it is 12", "the 12", "done 12", "12 done", "A 5", "وصل 12", "من 12", "villa no 12",
                  "floor no 3", "mobile number 55512", "12 or 14",
                  # a status word alone, a weak noun alone, a plate-sized number: the classifier decides
                  "1016 status", "1016 approved", "12 pending", "12 open and 3 closed", "is 12 approved?", "12 رجع؟",
                  "material 20", "material request 5", "request 1016", "sample 3", "drawing 4", "doc 2", "sub 12",
                  "number 54321", "num 4521x", "رقم 54321", "الرقم 55512", "MT 12", "MT 4521"):
            self.assertFalse(N.asks_about_item(q), q)

    def test_arabic_cues_glued_or_prefixed(self):
        for q in ("رقم12", "بند12", "رقم:12", "رقم/12", "رقم (12)", "للبند 12", "بالبند 12", "والبند 12", "برقم 12",
                  "لرقم 12", "ورقم 12", "النمرة 12", "item12", "Item No.12", "item no:12"):
            self.assertEqual(N.extract_numbers(q), ["12"], q)


if __name__ == "__main__":
    unittest.main()
