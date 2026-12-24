"""Director questions, lane D-B (director test #3 overview, #4 submitted in a period, #12 pending wording, Arabic
parity) on SYNTHETIC fixtures. Clock: Fri 13 Nov 2026 12:00 Dubai (fixtures from test_submittal_ask)."""
from __future__ import annotations

import datetime as _dt
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import display as D
from zevbot.dc import submittal_ask as SA
from zevbot.dc.service import DCService
from zevbot.dc.submittals import SubmittalTracker
from zevbot.router import Router
from tests.zevbot.test_submittal_ask import CLOCK, MAILS, ROWS, SYNC, TODAY, R
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

Dt = _dt.date


class Case(unittest.TestCase):
    rows = ROWS

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-director-b-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "copies").mkdir()
        self.wb = make_workbook(self.tmp / "m.xlsx", self.rows)
        self.gi = make_gmail_index(self.tmp / "g.sqlite", SYNC, MAILS)
        self.svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gi),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}, "dc": {}},
                             clock=lambda: CLOCK, tmp_dir=str(self.tmp / "copies"), state_dir=self.tmp / "s")
        self.tr = SubmittalTracker(self.svc)

    def ask(self, q):
        a = SA.parse(q, TODAY)
        self.assertIsNotNone(a, q)
        return SA.answer(self.tr, a)


class TestParse(unittest.TestCase):
    def kind(self, q):
        a = SA.parse(q, TODAY)
        return None if a is None else (a.kind, a.lang, a.types, a.period)

    def test_overview_questions(self):
        for q in ("what's the overall status of the plaza submittals?", "summary", "give me a summary",
                  "where do we stand on the project", "how are we doing on the plaza?", "overall status",
                  "status of all submittals", "big picture please"):
            self.assertEqual(self.kind(q)[:2], ("overview", "en"), q)
        self.assertEqual(self.kind("overall status of shop drawings")[2], "SD")
        self.assertEqual(self.kind("summary of materials and method statements")[2], "MAT,MS")

    def test_submitted_questions(self):
        for q, period in (("what was submitted this week?", "this_week"), ("what was submitted today", "today"),
                          ("what did we submit this month", "this_month"),
                          ("which submittals were submitted since 1 Nov", "since:2026-11-01"),
                          ("what was sent to the consultant yesterday", "yesterday"),
                          ("which submittals were submitted in the last 7 days", "days:7")):
            self.assertEqual(self.kind(q)[0::3], ("submitted", period), q)

    def test_arabic_parity(self):
        for q, kind in (("الوضع العام للمستندات", "overview"), ("شو الوضع العام", "overview"),
                        ("وين وصلنا في المشروع", "overview"), ("ايش اللي انقدم هذا الاسبوع", "submitted"),
                        ("شو تم تقديمه اليوم", "submitted"), ("كم قدمنا هذا الشهر", "submitted"),
                        ("ايش المقدم منذ 1/11", "submitted")):
            k = self.kind(q)
            self.assertEqual((k[0], k[1]), (kind, "ar"), q)
        self.assertEqual(self.kind("ايش الوضع العام للمخططات")[2], "SD")

    def test_left_to_the_lookup(self):
        """A topic word, a yes/no question, a person or a gate pass: never an overview or a period list."""
        for q in ("status of shop drawings", "what is the summary of the quillcell submittal", "is the summary ready?",
                  "what's the overall plan for the truck today", "how are we doing on gate passes",
                  "overall I think the consultant is slow", "send me the summary", "gate pass submitted today",
                  "the driver submitted the form today", "I submitted the leave form today",
                  "what did the supplier submit this week", "submitted today", "was SD-LAN-0009 submitted this week?",
                  "المورد قدم اليوم", "هل قدمنا المخطط اليوم؟", "what was submitted since 31 Dec 2099"):
            self.assertIsNone(SA.parse(q, TODAY), q)

    def test_a_since_date_after_today_is_last_year(self):
        a = SA.parse("what was submitted since 20 Dec", Dt(2027, 1, 10))
        self.assertEqual(a.start, "2026-12-20")
        a = SA.parse("what was submitted since 3 Nov 2026", TODAY)
        self.assertEqual(a.start, "2026-11-03")
        self.assertEqual(SA.parse("what was submitted since 05/11/2026", TODAY).start, "2026-11-05")
        self.assertIsNone(SA.parse("what was submitted since 05/11/2099", TODAY))


class TestOverview(Case):
    def test_counts_are_the_log_and_agree_with_pending(self):
        res = self.tr.overview("admin")
        self.assertEqual(res["total"], 11)
        b = res["buckets"]
        self.assertEqual((b.get("A"), b.get("B"), b.get("C"), b.get("D"), b.get("W")), (1, 1, 1, 1, 1))
        self.assertEqual((b.get("open"), b.get("returned_no_decision")), (5, 1))
        pend = self.tr.pending("admin", 0, limit=None)
        self.assertEqual(res["with_consultant"], pend["count"])                 # the same rule as "what's pending"
        self.assertEqual(res["mail_ahead"], len(pend["mail_ahead"]))
        self.assertEqual(res["over14"], sum(1 for i in pend["items"] if i["days"] > 14))

    def test_display_is_a_director_answer(self):
        text = self.ask("what's the overall status of the plaza submittals?")["text"]
        lines = text.splitlines()
        self.assertEqual(lines[0], "📊 *11 submittals in MASTER LOGS*")
        self.assertEqual(lines[1], "📂 *Counted:* latest revision of each")
        self.assertIn("• *Approved:* 2 (1 Code B, 1 Code A)", text)
        self.assertIn("• *Code C, revise & resubmit:* 1", text)
        self.assertIn("• *Code D, not approved:* 1", text)
        self.assertIn("• *With KESTREL:* 3 (1 over 14 days)", text)
        self.assertIn("• *Email ahead of MASTER LOGS:* 2 more look returned by email", text)
        self.assertIn("1 withdrawn", text)
        self.assertIn("📂 *By type:*", text)
        self.assertIn("• *Shop drawings (3):*", text)
        self.assertLessEqual(len(text), D.MAX_CHARS)

    def test_type_filter_and_arabic(self):
        res = self.tr.overview("admin", "SD")
        self.assertEqual(res["total"], 3)
        text = self.ask("ايش الوضع العام للمخططات")["text"]
        self.assertTrue(text.startswith("📊 *3 مستند في MASTER LOGS*"), text)
        self.assertIn("• *معتمد:* 1", text)
        self.assertIn("• *Code D، غير معتمد:* 1", text)

    def test_an_empty_type_says_so(self):
        self.assertEqual(self.ask("overall status of samples")["text"].splitlines()[0], "📊 *" + SA.EN["ov_none"] + "*")

    def test_role_gate_and_read_only(self):
        self.assertEqual(self.tr.overview("viewer")["status"], "refused")
        self.assertEqual(self.tr.submissions("viewer", TODAY, TODAY)["status"], "refused")


class TestSubmitted(Case):
    def test_this_month(self):
        res = self.tr.submissions("admin", Dt(2026, 11, 1), TODAY)
        self.assertEqual(res["count"], 9)
        by = {i["key"]: i for i in res["items"]}
        self.assertEqual(by["SD-ZLA-0301"]["status"], "Not approved")
        self.assertEqual(by["MAT-ZLA-0311"]["status"], "Returned, decision not recorded yet")   # never "under review"
        self.assertEqual(by["MAT-ZLA-0304"]["status"], "")                                   # log: still open
        self.assertNotIn("MAT-ZLA-0309", by)                                                 # sent 4 Oct
        text = self.ask("what was submitted this month")["text"]
        self.assertTrue(text.startswith("📤 *9 submitted this month*\n📊 *Summary:* 7 materials, 2 shop drawings"), text)
        self.assertIn("approved, Code A", text)
        self.assertIn("returned, decision not recorded yet", text)
        self.assertIn("Send LIST for all 9.", text)
        self.assertIn("*Source:* MASTER LOGS submission dates.", text)

    def test_nothing_in_the_window_and_arabic(self):
        self.assertTrue(self.ask("what was submitted this week")["text"].startswith("📤 *Nothing submitted this week*"))
        text = self.ask("كم قدمنا هذا الشهر")["text"]
        self.assertTrue(text.startswith("📤 *9 مقدم هذا الشهر*"), text)

    def test_full_list(self):
        a = SA.parse("what was submitted this month", TODAY)
        full = SA.answer(self.tr, a, full=True, limit=980)["text"]
        self.assertLessEqual(len(full), 980)
        self.assertNotIn("Send LIST", full)
        self.assertEqual(full.count("*MAT-ZLA-"), 7)


class TestUpcoming(Case):
    rows = ROWS + [R("0320", "0", "Planned for Monday", Dt(2026, 11, 16), "", "UR"),
                   R("0321", "0", "Also planned", Dt(2026, 11, 16), "", "UR"),
                   R("0322", "0", "Reserved row", "", "", "")]

    def test_pending_says_upcoming_and_never_mentions_reserved_rows(self):
        text = self.ask("what's pending with the consultant")["text"]
        self.assertIn("2 more are dated 16 Nov (upcoming).", text)
        self.assertNotIn("Not counted", text)
        self.assertNotIn("no submission date", text)
        self.assertNotIn("MAT-ZLA-0320", text)                    # a date after today is never "with the consultant"
        ar = self.ask("ايش المعلق عند الاستشاري")["text"]
        self.assertIn("2 أخرى بتاريخ 16 Nov (قادمة).", ar)

    def test_submitted_never_states_a_future_date(self):
        text = self.ask("what was submitted this week")["text"]
        self.assertNotIn("MAT-ZLA-0320", text)
        self.assertIn("2 more are dated 16 Nov (upcoming).", text)

    def test_overview_counts_them_apart(self):
        res = self.tr.overview("admin")
        self.assertEqual((res["buckets"].get("upcoming"), res["buckets"].get("no_date")), (2, 1))
        text = SA.render_overview(res)
        self.assertIn("2 dated after today", text)


class TestReturnsWording(Case):
    def test_approved_shows_the_split_and_rejected_names_code_c(self):
        text = self.ask("what was approved this week")["text"]
        self.assertTrue(text.startswith("✅ *2 approved this week*\n📊 *Summary:* 1 Code B, 1 Code A"), text)
        self.assertIn("approved as noted, Code B (12 Nov)", text)
        res = self.tr.returns("admin", Dt(2026, 11, 2), TODAY, "rejected")
        a = SA.Ask("rejected", "en", 0, "2026-11-02", TODAY.isoformat(), "days:12")
        text = SA.render_returns(res, a, "en")
        self.assertIn("1 more came back Code C (revise & resubmit).", text)


class TestRouting(unittest.TestCase):
    def test_router_hands_both_kinds_to_the_list_rule(self):
        r = Router({}, clock=lambda: CLOCK)
        for q, kind in (("what's the overall status of the plaza submittals?", "overview"),
                        ("what was submitted this week?", "submitted"), ("ايش اللي انقدم هذا الاسبوع", "submitted")):
            route = r.rule(q, "", "owner")
            self.assertEqual((route.rule, route.extra["ask"]["kind"]), ("submittal_list", kind), q)
        self.assertNotEqual(getattr(r.rule("gate pass submitted today", "", "owner"), "rule", ""), "submittal_list")
        self.assertNotEqual(getattr(r.rule("what's the overall status", "", "site"), "rule", ""), "submittal_list")

    def test_ask_round_trips_with_types(self):
        a = SA.Ask("overview", "en", types="SD,MAT")
        self.assertEqual(SA.Ask.from_json(a.to_json()), a)
        self.assertEqual(SA.Ask.from_json({"kind": "pending", "lang": "en"}).types, "")   # old memory entries


# ---------------------------------------------------------------- Fable review of the D-B lane: one test per finding
class TestReviewPrecedence(unittest.TestCase):
    """HIGH-3: the new kinds never take a pending question, nor a question that names another kind or a period."""

    def kind(self, q):
        a = SA.parse(q, TODAY)
        return None if a is None else a.kind

    def test_pending_questions_stay_pending(self):
        for q in ("overdue submissions this week", "what submissions are still pending with the consultant today",
                  "submissions still with the consultant today", "outstanding submissions with kestrel this month"):
            self.assertEqual(self.kind(q), "pending", q)

    def test_another_kind_or_a_period_is_never_an_overview(self):
        for q in ("summary of what's pending with the consultant over 14 days", "summary of rejected this week",
                  "overall, what was approved this week", "overall not approved", "summary of today",
                  "ملخص المرفوض هذا الاسبوع", "any pending submissions today"):
            self.assertNotIn(self.kind(q), ("overview", "submitted"), q)

    def test_issued_untracked_types_future_and_statements_are_left_alone(self):
        for q in ("how many ncrs were issued this month", "any ncrs issued this week", "mirs issued today",
                  "what to submit today", "what do we have to submit this week", "what needs to be submitted today",
                  "we submitted today", "overall status of rfis and ncrs", "summary of inspections",
                  "سلمنا المواد اليوم", "ارسلنا المخططات امس", "ايش لازم نقدم اليوم", "ايش المقدم والمعتمد هذا الاسبوع"):
            self.assertIsNone(SA.parse(q, TODAY), q)

    def test_small_talk_is_not_an_overview(self):
        for q in ("how are we doing", "how are we doing today", "how are we doing on site today", "where do we stand",
                  "شو الوضع", "كيف الوضع", "كيف الوضع اليوم", "ايش الوضع"):
            self.assertIsNone(SA.parse(q, TODAY), q)
        for q in ("how are we doing on the plaza?", "where do we stand on the submittals", "كيف الوضع في المشروع"):
            self.assertEqual(self.kind(q), "overview", q)


class TestReviewTypes(unittest.TestCase):
    """M-2: a type word that is accepted is also applied, for both kinds."""

    def types(self, q):
        return SA.parse(q, TODAY).types

    def test_type_filters(self):
        self.assertEqual(self.types("overall status of material submittals"), "MAT")
        self.assertEqual(self.types("overall status of ms"), "MS")
        self.assertEqual(self.types("overall status of the drawings"), "SD")
        self.assertEqual(self.types("الوضع العام للمواد"), "MAT")
        self.assertEqual(self.types("how many shop drawings were submitted this week"), "SD")
        self.assertEqual(self.types("كم مخطط قدمنا هذا الشهر"), "SD")


class TestReviewDates(unittest.TestCase):
    """LOW: leap day, two-digit years, "since <period word>", the year in the label."""

    def test_leap_day_never_crashes(self):
        self.assertIsNone(SA.parse("what was submitted since 29 Feb", Dt(2028, 1, 10)) and None)
        self.assertIsNone(SA.parse("ايش المقدم منذ 29/2", Dt(2028, 1, 10)) and None)

    def test_two_digit_year_and_since_period_words(self):
        self.assertEqual(SA.parse("what was submitted since 1 Nov 25", TODAY).start, "2025-11-01")
        a = SA.parse("what was submitted since yesterday", TODAY)
        self.assertEqual((a.start, a.end), ("2026-11-12", "2026-11-13"))           # yesterday AND today
        self.assertEqual(SA.parse("what was submitted since last week", TODAY).start, "2026-11-02")

    def test_since_label_keeps_another_year(self):
        a = SA.parse("what was submitted since 3 Nov 2025", TODAY)
        self.assertEqual(SA.period_text(a, "en"), "since 3 Nov 2025")
        self.assertEqual(SA.period_text(SA.parse("what was submitted since 3 Nov", TODAY), "en"), "since 3 Nov")


class TestReviewStates(Case):
    """HIGH-1: every submitted revision says its real state; "under review" only for the latest open one."""
    rows = ROWS + [R("0330", "0", "On hold item", Dt(2026, 11, 10), "", "On hold"),
                   R("0331", "0", "Odd status item", Dt(2026, 11, 10), "", "see remarks"),
                   R("0332", "0", "NA item", Dt(2026, 11, 10), "", "N/A"),
                   R("0333", "0", "Superseded item", Dt(2026, 11, 9), "", ""),
                   ("", "1", "", Dt(2026, 11, 11), "", "UR")]

    def test_real_states(self):
        res = self.tr.submissions("admin", Dt(2026, 11, 9), TODAY)
        by = {(i["key"], i["rev_num"]): i for i in res["items"]}
        self.assertEqual(by[("MAT-ZLA-0330", 0)]["state"], "hold")
        self.assertEqual(by[("MAT-ZLA-0331", 0)]["state"], "unclear")
        self.assertEqual(by[("MAT-ZLA-0332", 0)]["state"], "na")
        self.assertEqual((by[("MAT-ZLA-0333", 0)]["state"], by[("MAT-ZLA-0333", 0)]["newer_rev"]), ("superseded", 1))
        self.assertEqual(by[("MAT-ZLA-0333", 1)]["state"], "open")
        a = SA.parse("what was submitted this week", TODAY)
        text = SA.answer(self.tr, a, full=True, limit=2000)["text"]
        self.assertIn("On Hold Item — 10 Nov, on hold", text)
        self.assertIn("Odd Status Item — 10 Nov, a status the log does not explain", text)
        self.assertIn("NA Item — 10 Nov, not applicable", text)
        self.assertIn("Superseded Item — 9 Nov, Rev 01 logged since", text)
        self.assertEqual(text.count("under review"), 1)                           # only the latest open revision

    def test_mail_ahead_is_said(self):
        res = self.tr.submissions("admin", Dt(2026, 11, 1), TODAY)
        by = {i["key"]: i for i in res["items"]}
        self.assertEqual(by["MAT-ZLA-0304"]["state"], "mail_ahead")              # the pending answer says the same
        self.assertEqual(by["MAT-ZLA-0310"]["state"], "open")


class TestReviewWording(Case):
    """HIGH-2 and LOW wording: no bare letters, singular forms, far-future dates."""
    rows = ROWS + [R("0340", "0", "Typo year", Dt(2062, 11, 16), "", "UR"),
                   R("0341", "0", "Planned", Dt(2026, 11, 16), "", "UR"),
                   ("ZZ-TEST-RFI-ZLA-AA-BB-0342", "0", "One RFI", Dt(2026, 11, 10), Dt(2026, 11, 12), "R")]

    def test_no_bare_letters_in_the_overview(self):
        for lang, q in (("en", "overall status"), ("ar", "الوضع العام للمستندات")):
            text = SA.answer(self.tr, SA.parse(q, TODAY))["text"]
            body = re.sub(r"\*?[A-Z]{2,4}-[A-Z]{2,4}-\d+\S*", "", text)
            body = re.sub(r"Code [A-D](?![A-Za-z])", "", body).replace("MASTER LOGS", "").replace("KESTREL", "")
            self.assertIsNone(re.search(r"(?<![A-Za-z0-9\-])(A|B|C|D|R|UR|W|FI)(?![A-Za-z0-9\-])", body), text)
        self.assertIn("RFIs responded:* 1", SA.answer(self.tr, SA.parse("overall status of rfis", TODAY))["text"])

    def test_far_future_dates_are_not_a_range(self):
        text = SA.answer(self.tr, SA.parse("what's pending with the consultant", TODAY))["text"]
        self.assertIn("2 more are dated after today (upcoming).", text)
        self.assertNotIn("2062", text)

    def test_singular_forms(self):
        text = SA.answer(self.tr, SA.parse("what was submitted since 10 Nov", TODAY))["text"]
        self.assertTrue(text.startswith("📤 *1 submitted since 10 Nov*\n📊 *Summary:* 1 RFI"), text)
        one = SA.render_overview({"total": 1, "buckets": {"B": 1}, "by_type": {"SD": {"n": 1, "B": 1}},
                                  "with_consultant": 0, "over14": 0, "consultant": "KESTREL"})
        self.assertTrue(one.startswith("📊 *1 submittal in MASTER LOGS*"), one)


class TestReviewLength(Case):
    """900 characters on a large register, English and Arabic, normal and LIST."""
    rows = [R(f"{1000 + i:04d}", "0", f"Item number {i} with a long descriptive title for testing",
              Dt(2026, 11, 9) + _dt.timedelta(days=i % 5), "", "UR", typ=("SD", "MAT", "MS", "TEC", "PRQ")[i % 5])
            for i in range(200)]

    def test_length(self):
        for q in ("overall status", "what was submitted this week", "الوضع العام للمستندات", "ايش اللي انقدم هذا الاسبوع"):
            a = SA.parse(q, TODAY)
            self.assertLessEqual(len(SA.answer(self.tr, a)["text"]), D.MAX_CHARS, q)
            self.assertLessEqual(len(SA.answer(self.tr, a, full=True, limit=980)["text"]), 980, q)


class TestReviewRound2(unittest.TestCase):
    """Fable round 2: negation, statements / plans, mixed-language types, day thresholds, odd years, Arabic since."""

    def test_negated_statements_and_plans_are_left_alone(self):
        for q in ("what was not submitted this week", "which submittals were not submitted this month",
                  "any drawings not submitted this week", "ايش ما انقدم هذا الاسبوع", "ايش اللي ما تقدم هذا الشهر",
                  "we submitted the drawings today", "please submit the drawings today",
                  "kindly submit all documents this week", "what do we submit today", "قدمنا المستندات اليوم",
                  "ارسلنا المستندات اليوم", "قدمنا المواد في هذا الاسبوع", "summary of submittals over 30 days",
                  "overall status of submittals more than 30 days", "what was submitted since 1/11/202"):
            self.assertIsNone(SA.parse(q, TODAY), q)

    def test_mixed_language_and_spaced_types_apply(self):
        for q, want in (("ملخص MAT", "MAT"), ("ملخص materials", "MAT"), ("ملخص shop drawings", "SD"),
                        ("ايش انقدم من materials هذا الاسبوع", "MAT"), ("summary of pre qual", "PRQ")):
            self.assertEqual(SA.parse(q, TODAY).types, want, q)

    def test_arabic_since_period_runs_to_today(self):
        a = SA.parse("ايش انقدم منذ امس", TODAY)
        self.assertEqual((a.kind, a.start, a.end), ("submitted", "2026-11-12", "2026-11-13"))
        self.assertEqual(SA.parse("ايش انقدم منذ الاسبوع الماضي", TODAY).start, "2026-11-02")


class TestOverviewNeverInventsZero(Case):
    rows = ROWS

    def test_failed_pending_read_is_unavailable(self):
        self.tr.pending = lambda *a, **k: {"status": "unavailable", "display": "", "tool": "dc_pending"}
        self.assertEqual(self.tr.overview("admin")["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
