"""Smarter DC answers on SYNTHETIC data: verdict first (I15), counts first with LIST (I13), data age (I16).

Every verdict states only what the record holds; otherwise it says "Not sure" and why. Arabic questions get
Arabic lines (references, codes and dates stay Latin).
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import unittest

from zevbot.dc import answers as A
from tests.zevbot.test_dc_lookup import Clock, DCCase
from tests.fixtures.dc_synthetic import FRESH_SYNC, NOW, make_gmail_index, make_workbook

TODAY = _dt.date(2026, 11, 12)


def rec(**kw):
    r = {"key": "MAT-ZZZ-0001", "ref": "ZZ-TEST-MAT-ZZZ-AA-BB-0001", "ref_type": "MAT", "rev": "0", "rev_num": 0,
         "title": "Thing", "sent": "", "returned": "", "status_raw": "", "code_pending": False, "has_log": True,
         "has_email": False, "withdrawn": ""}
    r.update(kw)
    return r


class TestYesNoKind(unittest.TestCase):
    def test_yes_no_questions(self):
        for q, kind in (("is quillcell submitted?", "submitted"), ("did we submit quillcell", "submitted"),
                        ("has the quillcell been sent?", "submitted"), ("is MAT-LAN-0009 approved?", "approved"),
                        ("was it approved", "approved"), ("is it approved as noted?", "approved"),
                        ("did they return the quillcell?", "returned"), ("is it withdrawn?", "withdrawn"),
                        ("is NCR-HSE-0006 closed?", "closed"), ("is the RFI replied?", "responded"),
                        ("is it still under review?", "under_review"), ("is it rejected?", "rejected"),
                        ("هل تم تقديم الكويلسل؟", "submitted"), ("هل تم اعتماد الكويلسل", "approved"),
                        ("هل رجع الكويلسل؟", "returned")):
            self.assertEqual(A.yes_no_kind(q), kind, q)

    def test_other_questions_have_no_verdict(self):
        for q in ("which submittals are approved?", "when was it returned?", "what is the status of quillcell",
                  "any update on quillcell", "quillcell", "show approved items", "who approved it?",
                  "ايش صار على الكويلسل", "متى تم اعتماد الكويلسل"):
            self.assertIsNone(A.yes_no_kind(q), q)


class TestSingleVerdict(unittest.TestCase):
    def v(self, kind, lang="en", **kw):
        return A.single_verdict(kind, rec(**kw), TODAY, lang)

    def test_submitted(self):
        s = dict(sent="2026-11-03")
        self.assertEqual(self.v("submitted", status_raw="UR", **s), "Yes, submitted 3 Nov, still under review.")
        self.assertEqual(self.v("submitted", sent="2026-10-12", returned="2026-10-20", status_raw="B"),
                         "Yes, submitted 12 Oct, returned 20 Oct: approved as noted.")
        self.assertEqual(self.v("submitted", sent="2026-10-12", status_raw="C"),
                         "Yes, submitted 12 Oct; revise & resubmit, return date not logged.")
        self.assertEqual(self.v("submitted", **s), "Yes, submitted 3 Nov, not returned yet.")
        self.assertEqual(self.v("submitted", status_raw="W", **s), "Submitted 3 Nov, but withdrawn.")
        self.assertEqual(self.v("submitted", sent="2026-10-12", returned="2026-10-20", code_pending=True),
                         "Yes, submitted 12 Oct; email shows a return on 20 Oct, code not logged yet.")
        self.assertEqual(self.v("submitted", sent="2026-10-12", status_raw="zz?"),
                         "Yes, submitted 12 Oct; the log status is not clear.")

    def test_submitted_without_a_submission_date_is_not_a_no(self):
        self.assertEqual(self.v("submitted"), "Not sure: nothing is logged for it yet (the log may be behind).")
        self.assertEqual(self.v("submitted", status_raw="A", returned="2026-10-20"),
                         "Yes, it has a status (approved), but the submission date is not logged.")

    def test_approved(self):
        r = dict(sent="2026-10-12", returned="2026-10-20")
        self.assertEqual(self.v("approved", status_raw="A", **r), "Yes, approved 20 Oct.")
        self.assertEqual(self.v("approved", status_raw="B", **r), "Yes, approved as noted 20 Oct.")
        self.assertEqual(self.v("approved", status_raw="C", **r), "No, revise & resubmit (20 Oct).")
        self.assertEqual(self.v("approved", status_raw="D", **r), "No, not approved (20 Oct).")
        self.assertEqual(self.v("approved", status_raw="UR", sent="2026-11-03"),
                         "Not yet, still under review (submitted 3 Nov; 9 days with the consultant, no approval date known).")
        self.assertEqual(self.v("approved", sent="2026-11-03"), "Not yet: submitted 3 Nov, not returned.")
        self.assertEqual(self.v("approved", status_raw="W", sent="2026-11-03"), "No, it was withdrawn.")
        self.assertEqual(self.v("approved", returned="2026-10-20", code_pending=True),
                         "Not sure: email shows a return on 20 Oct, but the code is not logged yet.")
        self.assertEqual(self.v("approved", status_raw="what"), "Not sure: the log status is not clear.")
        self.assertEqual(self.v("approved"), "Not sure: nothing is logged for it yet (the log may be behind).")
        self.assertEqual(self.v("approved", status_raw="A"), "Yes, approved.")                 # no date: no date said

    def test_returned_withdrawn_and_the_rest(self):
        self.assertEqual(self.v("returned", sent="2026-10-12", returned="2026-10-20", status_raw="B"),
                         "Yes, returned 20 Oct: approved as noted.")
        self.assertEqual(self.v("returned", status_raw="UR", sent="2026-11-03"),
                         "No, not returned yet (submitted 3 Nov).")
        self.assertEqual(self.v("withdrawn", status_raw="W", withdrawn="2026-11-03"), "Yes, withdrawn 3 Nov.")
        self.assertEqual(self.v("withdrawn", status_raw="UR", sent="2026-11-03"),
                         "No, it is not withdrawn (status: under review).")
        self.assertEqual(self.v("responded", ref_type="RFI", status_raw="R", returned="2026-10-20"),
                         "Yes, responded 20 Oct.")
        self.assertEqual(self.v("closed", ref_type="NCR", status_raw="C", returned="2026-10-20"), "Yes, closed 20 Oct.")
        self.assertEqual(self.v("closed", ref_type="NCR", status_raw="O"), "No, it is open.")
        self.assertEqual(self.v("under_review", status_raw="UR", sent="2026-11-03"), "Yes, under review since 3 Nov.")
        self.assertEqual(self.v("rejected", status_raw="D", returned="2026-10-20"), "Yes, not approved 20 Oct.")

    def test_arabic_lines(self):
        s = self.v("submitted", "ar", sent="2026-11-03", status_raw="UR")
        self.assertEqual(s, "نعم، تم التقديم 3 Nov وما زال قيد المراجعة.")
        self.assertEqual(self.v("approved", "ar", status_raw="A", sent="2026-10-12", returned="2026-10-20"),
                         "نعم، معتمد 20 Oct.")
        self.assertTrue(self.v("approved", "ar").startswith("لست متأكداً"))
        for text in (s, self.v("returned", "ar", status_raw="UR", sent="2026-11-03")):
            self.assertTrue(A.is_arabic(text))


class TestListVerdict(unittest.TestCase):
    def test_submitted_over_a_list(self):
        recs = [rec(key="A-X-1", sent="2026-11-03", status_raw="UR"),
                rec(key="A-X-2", sent="2026-10-12", returned="2026-10-20", status_raw="B")]
        self.assertEqual(A.verdict("submitted", recs, TODAY), "Yes, all 2 are submitted (1 under review, 1 returned).")
        recs.append(rec(key="A-X-3"))
        self.assertEqual(A.verdict("submitted", recs, TODAY),
                         "Yes for 2 of 3 (1 under review, 1 returned); 1 have no submission date logged.")
        self.assertEqual(A.verdict("submitted", [rec(), rec(key="A-X-2")], TODAY),
                         "Not sure: no submission date is logged for these 2.")

    def test_approved_over_a_list(self):
        mk = lambda raw, **k: rec(status_raw=raw, sent="2026-10-12", returned="2026-10-20", **k)  # noqa: E731
        self.assertEqual(A.verdict("approved", [mk("A"), mk("B")], TODAY), "Yes, all 2 are approved (1 as noted).")
        self.assertEqual(A.verdict("approved", [mk("A"), mk("A")], TODAY), "Yes, all 2 are approved.")
        self.assertEqual(A.verdict("approved", [mk("A"), mk("C"), mk("UR")], TODAY),
                         "Mixed: 1 of 3 approved (1 revise or not approved, 1 still waiting).")
        self.assertEqual(A.verdict("approved", [mk("C"), mk("UR")], TODAY),
                         "Not yet: none of the 2 is approved (1 revise or not approved, 1 still waiting).")

    def test_no_verdict_for_other_kinds_over_a_list(self):
        self.assertIsNone(A.verdict("withdrawn", [rec(), rec(key="A-X-2")], TODAY))
        self.assertIsNone(A.verdict(None, [rec()], TODAY))
        self.assertIsNone(A.verdict("approved", [], TODAY))


class TestCountsAndAge(unittest.TestCase):
    def test_counts_text(self):
        recs = [rec(key=f"MAT-ZZZ-{i:04d}", status_raw="UR") for i in range(5)] + \
               [rec(key=f"SD-ZZZ-{i:04d}", ref_type="SD", status_raw="UR") for i in range(3)]
        text = A.counts_text(recs, {"status": "UR", "ref_type": None, "open_only": False})
        self.assertEqual(text, "📊 *8 items are under review*\n• *Material submittals:* 5\n• *Shop drawings:* 3\n\n"
                               "_Reply LIST to see all 8._")
        one_type = A.counts_text([rec(status_raw="O", ref_type="NCR"), rec(key="N-X-2", status_raw="UR", ref_type="NCR")],
                                 {"status": None, "ref_type": "NCR", "open_only": True})
        self.assertIn("📊 *2 NCRs are still waiting for a decision*", one_type)
        self.assertIn("• *Open:* 1", one_type)

    def test_full_list_fits_and_says_what_is_left(self):
        recs = [rec(key=f"MAT-ZZZ-{i:04d}", status_raw="UR") for i in range(150)]
        text = A.full_list_text(recs, 600)
        self.assertLessEqual(len(text), 600)
        self.assertTrue(text.startswith("📊 *All 150, newest first, by type*"))
        self.assertRegex(text.splitlines()[-1], r"^_Showing 1–\d+ of 150\. Reply MORE for the next \d+\._$")
        short = A.full_list_text(recs[:5], 600)
        self.assertNotIn("MORE", short)
        self.assertIn("• MAT-ZZZ-0004", short)
        self.assertEqual(len(re.findall(r"^• MAT-ZZZ-\d+$", text, re.M)), len(text.split("\n")) - 4)   # one per line
        shown = len(re.findall(r"^• MAT-ZZZ-\d+$", text, re.M))
        second, _n = A.full_list_page(recs, 600, "en", shown)            # the MORE page continues, never repeats
        self.assertNotIn(f"MAT-ZZZ-{shown - 1:04d}", second)
        self.assertIn(f"MAT-ZZZ-{shown:04d}", second)

    def test_age_parts(self):
        self.assertEqual(A.age_parts(20, 3, "en"), (None, None))                 # under 24 h: no line
        self.assertEqual(A.age_parts(30, 3, "en"), ("Note: MASTER LOGS was last saved 30 h ago, so the newest changes may not show yet.", None))
        self.assertEqual(A.age_parts(1, 30, "en"), (None, "30 h"))
        self.assertEqual(A.age_parts(60, 26, "en"),
                         ("Note: MASTER LOGS was last saved 2 days ago, so the newest changes may not show yet.", "26 h"))
        self.assertEqual(A.age_parts(24, 24, "en"), (None, None))               # not older than the threshold
        self.assertEqual(A.age_parts(None, None, "en"), (None, None))           # unknown: no line, no guess
        self.assertEqual(A.age_parts(20, 3, "en", threshold_h=24), (None, None))
        self.assertTrue(A.age_parts(30, None, "ar")[0].startswith("ملاحظة: آخر حفظ"))
        self.assertEqual(A.age_line(30, 30, "en"), "Note: MASTER LOGS was last saved 30 h ago and email was last "
                         "checked 30 h ago, so the newest changes may not show yet.")             # ONE line for both


# ---------------------------------------------------------------- through the service
def _rows(spec):
    """(ref, rev, title, sent, returned, status) rows for make_workbook from (type, n, status) tuples."""
    out = []
    for typ, n, status in spec:
        ret = _dt.date(2026, 10, 20) if status in ("A", "B", "C") else ""
        out.append((f"ZZ-TEST-{typ}-ZZA-AA-BB-{n:04d}", "0", f"Widget Item {typ} {n}", _dt.date(2026, 10, 12), ret, status))
    return out


class TestServiceAnswers(DCCase):
    def setUp(self):
        super().setUp()
        spec = [("MAT", i, "UR") for i in range(1, 6)] + [("SD", i, "UR") for i in range(1, 5)] + \
               [("MS", i, "UR") for i in range(1, 4)] + [("MAT", 7, "A"), ("SD", 9, "C")]
        make_workbook(self.wb, rows=_rows(spec))
        self.svc = self.service()

    def test_verdict_first_for_a_yes_no_question(self):
        res = self.ask("is MAT-ZZA-0007 approved?")
        self.assertEqual(res["status"], "found")
        lines = res["display"].splitlines()
        self.assertEqual(lines[0], "✅ *Yes, approved 20 Oct*")             # the verdict IS the heading
        self.assertTrue(lines[1].startswith("📄 *Ref:*"))
        res = self.ask("is MAT-ZZA-0001 approved?")
        self.assertEqual(res["display"].splitlines()[0], "⏳ *Not yet, still under review (submitted 12 Oct; 28 days with the consultant, no approval date known)*")

    def test_no_verdict_for_other_questions(self):
        for q in ("MAT-ZZA-0007", "what is the status of MAT-ZZA-0007", "when was MAT-ZZA-0007 returned?",
                  "any update on MAT-ZZA-0007"):
            first = self.ask(q)["display"].splitlines()[0]
            self.assertFalse(first.split("*")[1].startswith(("Yes", "No", "Not")), (q, first))

    def test_a_verdict_over_a_list_counts_every_match_not_only_the_shown(self):
        res = self.ask("are the widgets approved?")              # 14 items, 1 approved, 1 revise, 12 waiting
        self.assertEqual(res["display"].splitlines()[0], "🔎 *Widgets — 14 items*")
        self.assertEqual(res["display"].splitlines()[1],
                         "💬 *Answer:* Mixed: 1 of 14 approved (1 revise or not approved, 12 still waiting).")

    def test_answers_stay_inside_one_message(self):
        for q in ("is MAT-ZZA-0007 approved?", "which submittals are still under review?", "LIST", "open items"):
            self.assertLessEqual(len(self.ask(q)["display"]), 900, q)

    def test_counts_first_then_list(self):
        res = self.ask("which submittals are still under review?")
        self.assertEqual(res["display"].splitlines(),
                         ["📊 *12 items are under review*", "• *Material submittals:* 5", "• *Method statements:* 3",
                          "• *Shop drawings:* 4", "", "_Reply LIST to see all 12._"])
        self.assertEqual(res["count"], 12)
        self.assertEqual(res["matches"], [])                      # no newest-5 dump
        self.assertIn("LIST", res["note"])
        full = self.ask("LIST")
        self.assertTrue(full["display"].startswith("📊 *All 12, newest first, by type*"))
        for key in ("MAT-ZZA-0001", "MS-ZZA-0003", "SD-ZZA-0004"):
            self.assertIn(key, full["display"])
        self.assertNotIn("MAT-ZZA-0007", full["display"])         # the approved one is not under review

    def test_a_short_broad_answer_is_still_a_list(self):
        res = self.ask("which method statements are under review?")      # 3 items: no counts needed
        self.assertIn(" — 3 items*", res["display"])
        self.assertNotIn("Reply LIST", res["display"])

    def test_list_without_a_previous_question_asks(self):
        self.assertEqual(self.svc.lookup("LIST", "admin", "nobody")["status"], "ambiguous")

    def test_open_items_are_open(self):
        spec = [("NCR", 1, "O"), ("NCR", 2, "UR"), ("NCR", 3, "C"), ("NCR", 4, "X")] + [("NCR", 10 + i, "O") for i in range(9)]
        make_workbook(self.wb, rows=_rows(spec))
        svc = self.service()
        res = svc.lookup("open NCRs", "admin", "o1")
        self.assertIn("• *Open:* 10", res["display"])              # closed and cancelled ones are not open
        self.assertIn("• *Under review:* 1", res["display"])
        self.assertNotIn("Closed", res["display"])
        self.assertNotIn("Cancelled", res["display"])

    def test_arabic_question_gets_arabic_lines(self):
        res = self.ask("هل تم تقديم MAT-ZZA-0001؟")
        first = res["display"].splitlines()[0]
        self.assertTrue(first.split("*")[1].startswith("نعم"), first)       # the Arabic verdict is the heading
        self.assertIn("ZZ-TEST-MAT-ZZA-AA-BB-0001", res["display"])           # the card keeps the reference
        counts = self.ask("ايش المقدم قيد المراجعة", sender="ar0")
        self.assertIn(counts["status"], ("ambiguous", "multiple"))   # an unmapped Arabic question never guesses
        self.ask("which submittals are still under review?", sender="ar1")
        full = self.svc.lookup("القائمة", "admin", "ar1")
        self.assertTrue(full["display"].startswith("📊 *كل الـ 12"), full["display"][:40])


class TestServiceDataAge(DCCase):
    def saved(self):
        return os.path.getmtime(self.wb)

    def at(self, t, sync=None):
        self.clock.t = t
        if sync:
            self.gi = make_gmail_index(self.tmp / f"gm_{int(t)}.sqlite", sync)
        return self.service(dc={"gmail_max_age_hours": 100000}, gmail_index=str(self.gi))

    def iso(self, t):
        return _dt.datetime.fromtimestamp(t, _dt.timezone.utc).isoformat(timespec="seconds")

    def test_fresh_data_has_no_age_line(self):
        res = self.ask("is quillcell submitted?")
        self.assertNotIn("ago", res["display"])
        self.assertIsNone(res["data_age"]["line"])

    def test_old_mail_extends_the_mail_line_without_a_new_line(self):
        t = self.saved() - 1000                           # the workbook is newer than the test clock: logs are fresh
        svc = self.at(t, self.iso(t - 30 * 3600))
        res = svc.lookup("MS-STR-0004", "admin", "a1")        # not returned yet: its card has the mail line
        lines = res["display"].splitlines()
        self.assertEqual(lines[-3], "ℹ️ *Note:* email was last checked 30 h ago, so the newest changes may not show yet.")
        self.assertRegex(lines[-1], r"^_Source: ")                  # the footer stays last
        self.assertEqual(sum(1 for ln in lines if "ago" in ln), 1)
        self.assertFalse(any(ln.startswith("Mail checked up to") for ln in lines))
        done = svc.lookup("SD-GEO-0001", "admin", "a1b")
        self.assertEqual(done["display"].splitlines()[-3], "ℹ️ *Note:* email was last checked 30 h ago, so the newest changes may not show yet.")
        fresh = self.at(t + 1, self.iso(t - 20 * 3600)).lookup("SD-GEO-0001", "admin", "a1c")   # 20 h: under 24 h
        self.assertNotIn("ago", fresh["display"])

    def test_old_workbook_adds_one_line(self):
        t = self.saved() + 30 * 3600
        svc = self.at(t, self.iso(t - 2 * 3600))
        res = svc.lookup("SD-GEO-0001", "admin", "a2")
        self.assertEqual(res["display"].splitlines()[-3], "ℹ️ *Note:* MASTER LOGS was last saved 30 h ago, so the newest changes may not show yet.")
        self.assertNotIn("(2 h ago)", res["display"])                             # the mail is 2 h old: no suffix

    def test_both_old_and_arabic(self):
        t = self.saved() + 30 * 3600
        svc = self.at(t, self.iso(t - 25 * 3600))
        res = svc.lookup("MS-STR-0004", "admin", "a3")
        self.assertEqual(res["display"].splitlines()[-3], "ℹ️ *Note:* MASTER LOGS was last saved 30 h ago and email was last checked 25 h ago, so the newest changes may not show yet.")                # one note for both
        self.assertEqual(sum(1 for ln in res["display"].splitlines() if "ago" in ln), 1)
        ar = svc.lookup("هل تم تقديم MS-STR-0004؟", "admin", "a4")
        self.assertEqual(ar["display"].splitlines()[-3], "ℹ️ *ملاحظة:* آخر حفظ لـ MASTER LOGS كان قبل 30 ساعة وآخر فحص "
                         "للبريد قبل 25 ساعة، لذلك قد لا تظهر أحدث التغييرات بعد.")


class TestReviewFixes(DCCase):
    """Fable review of 84b4c1c."""

    def setUp(self):
        super().setUp()
        spec = [("MAT", i, "UR") for i in range(1, 6)] + [("SD", i, "UR") for i in range(1, 5)] + \
               [("MS", i, "UR") for i in range(1, 4)] + [("MAT", 7, "A"), ("SD", 9, "C")]
        make_workbook(self.wb, rows=_rows(spec))
        self.svc = self.service()

    # 1. LIST answers in the language the counts were asked in
    def test_list_reply_keeps_the_language_of_the_counts(self):
        counts = self.ask("\u0627\u064a\u0634 \u0627\u0644\u0645\u0642\u062f\u0645\u0627\u062a \u0642\u064a\u062f \u0627\u0644\u0645\u0631\u0627\u062c\u0639\u0629", "ar1")
        self.assertIn("\u0627\u0643\u062a\u0628 LIST", counts["display"])           # the offer is in Arabic
        full = self.svc.lookup("LIST", "admin", "ar1")                                # a bare Latin LIST
        self.assertTrue(full["display"].startswith("📊 *\u0643\u0644 \u0627\u0644\u0640 12"), full["display"][:30])
        english = self.ask("which submittals are still under review?", "en1")
        self.assertTrue(self.svc.lookup("LIST", "admin", "en1")["display"].startswith("📊 *All 12"), english["display"][:20])
        other = self.svc.lookup("LIST", "admin", "ar1")                                # per sender, still Arabic
        self.assertTrue(other["display"].startswith("📊 *\u0643\u0644"))
        # an Arabic LIST word after English counts is answered in Arabic
        self.ask("which submittals are still under review?", "en2")
        self.assertTrue(self.svc.lookup("\u0627\u0644\u0642\u0627\u0626\u0645\u0629", "admin", "en2")["display"]
                        .startswith("📊 *\u0643\u0644"))

    def test_memory_keeps_the_language_in_the_file_too(self):
        from zevbot.dc.topic import FileTopicMemory
        mem = FileTopicMemory(self.tmp / "mem.json", 1800, self.clock)
        mem.remember("s", "topic", None, "ar")
        self.assertEqual(FileTopicMemory(self.tmp / "mem.json", 1800, self.clock).recall_lang("s"), "ar")
        mem.remember("s2", "topic")                                                  # old callers: no language
        self.assertIsNone(mem.recall_lang("s2"))

    # 4. a request for the status is not a yes/no question
    def test_requests_for_the_status_get_no_verdict(self):
        for q in ("can you send me MAT-ZZA-0007 status?", "could you give me the status of MAT-ZZA-0007",
                  "please send MAT-ZZA-0007 status?", "would you show me MAT-ZZA-0007?", "send me MAT-ZZA-0007 status?"):
            self.assertIsNone(A.yes_no_kind(q), q)
            first = self.ask(q)["display"].splitlines()[0]
            self.assertFalse(first.split("*")[1].startswith(("Yes", "No", "Not")), (q, first))
        self.assertEqual(A.yes_no_kind("is MAT-ZZA-0007 approved?"), "approved")        # real questions still work
        self.assertEqual(A.yes_no_kind("MAT-ZZA-0007 submitted?"), "submitted")


class TestWithdrawnInLists(unittest.TestCase):
    def w(self, key="A-X-1", **kw):
        return rec(key=key, status_raw="W", sent="2026-10-12", **kw)

    # 2. withdrawn items are not "still waiting"
    def test_approved_over_withdrawn_items(self):
        recs = [self.w(f"A-X-{i}") for i in range(3)]
        self.assertEqual(A.verdict("approved", recs, TODAY),
                         "No: none of the 3 is approved (3 withdrawn or cancelled).")
        mixed = recs + [rec(key="A-X-9", status_raw="UR", sent="2026-11-03"),
                        rec(key="A-X-8", status_raw="A", sent="2026-10-12", returned="2026-10-20")]
        self.assertEqual(A.verdict("approved", mixed, TODAY),
                         "Mixed: 1 of 5 approved (3 withdrawn or cancelled, 1 still waiting).")
        cancelled = [rec(key="A-X-1", ref_type="NCR", status_raw="X"), rec(key="A-X-2", status_raw="C", ref_type="MAT",
                                                                           sent="2026-10-12", returned="2026-10-20")]
        self.assertNotIn("waiting", A.verdict("approved", cancelled, TODAY))

    def test_only_review_or_blank_items_wait(self):
        recs = [rec(key="A-X-1", status_raw="UR", sent="2026-11-03"), rec(key="A-X-2", sent="2026-11-03"),
                rec(key="A-X-3", ref_type="RFI", status_raw="R", returned="2026-10-20", sent="2026-10-12")]
        v = A.verdict("approved", recs, TODAY)
        self.assertEqual(v, "Not yet: none of the 3 is approved (2 still waiting, 1 other).")

    # an unreadable status is "unclear", never a firm No
    def test_unclear_statuses_lead_with_not_sure(self):
        bad = [rec(key="A-X-1", status_raw="ZZQ", sent="2026-10-12"), rec(key="A-X-2", status_raw="ZZQ", sent="2026-10-12")]
        self.assertEqual(A.verdict("approved", bad, TODAY), "Not sure: none of the 2 is clearly approved (2 unclear).")
        self.assertEqual(A.single_verdict("approved", bad[0], TODAY), "Not sure: the log status is not clear.")
        mixed = [bad[0], rec(key="A-X-3", status_raw="UR", sent="2026-11-03")]
        self.assertEqual(A.verdict("approved", mixed, TODAY),
                         "Not sure: none of the 2 is clearly approved (1 still waiting, 1 unclear).")
        withd = [bad[0], self.w("A-X-4")]
        self.assertTrue(A.verdict("approved", withd, TODAY).startswith("Not sure"))
        ar = A.verdict("approved", bad, TODAY, "ar")
        self.assertTrue(ar.startswith("لست متأكداً"))
        part = [rec(key="A-X-5", status_raw="A", sent="2026-10-12", returned="2026-10-20"), bad[0]]
        self.assertEqual(A.verdict("approved", part, TODAY), "Mixed: 1 of 2 approved (1 unclear).")
        # known non-approval statuses (an RFI reply) still allow a firm Not yet / No
        rfi = [rec(key="A-X-6", ref_type="RFI", status_raw="R", sent="2026-10-12", returned="2026-10-20")]
        self.assertEqual(A.verdict("approved", rfi * 2, TODAY), "No: none of the 2 is approved (2 other).")

    # 3. a withdrawn item with a sent date was submitted
    def test_submitted_over_withdrawn_items(self):
        recs = [rec(key="A-X-1", sent="2026-11-03", status_raw="UR"), self.w("A-X-2"), rec(key="A-X-3")]
        self.assertEqual(A.verdict("submitted", recs, TODAY),
                         "Yes for 1 of 3 (1 under review); 1 withdrawn; 1 have no submission date logged.")
        self.assertEqual(A.verdict("submitted", [self.w("A-X-1"), self.w("A-X-2")], TODAY),
                         "No: all 2 were withdrawn.")
        only = [self.w("A-X-1"), rec(key="A-X-2")]
        self.assertEqual(A.verdict("submitted", only, TODAY),
                         "Not sure: no active submission date is logged for these 2.")
        ar = A.verdict("approved", [self.w("A-X-1"), self.w("A-X-2")], TODAY, "ar")
        self.assertTrue(A.is_arabic(ar) and "2" in ar)


if __name__ == "__main__":
    unittest.main()


class TestClosedCount(DCCase):
    def setUp(self):
        super().setUp()
        spec = [("NCR", i, "Closed") for i in range(1, 8)] + [("NCR", i, "Open") for i in range(8, 11)]
        make_workbook(self.wb, rows=_rows(spec))
        self.svc = self.service()

    def test_how_many_closed_is_headed_with_the_closed_number(self):
        head = self.ask("how many NCRs are closed?")["display"].splitlines()[0]
        self.assertIn("*7 of 10 NCRs are closed*", head)

    def test_how_many_alone_keeps_the_total(self):
        self.assertIn("*10 NCRs*", self.ask("how many NCRs?", sender="s2")["display"].splitlines()[0])

    def test_a_negated_question_is_headed_with_the_not_closed_number(self):
        asks = ["how many NCRs are not closed?", "how many NCRs are not yet closed?", "how many NCRs aren't closed?",
                "how many NCRs have not been closed?", "how many NCRs are still to be closed?",
                "كم عدد تقارير NCR غير المغلقة؟"]
        for i, q in enumerate(asks):
            head = self.ask(q, sender=f"n{i}")["display"].splitlines()[0]
            self.assertRegex(head, r"3 of 10 NCRs are not closed|3 من 10 .*غير مغلق", q)

    def test_a_type_with_no_closed_status_keeps_the_earlier_heading(self):
        for typ, st in (("RFI", "Responded"), ("SD", "B")):
            make_workbook(self.wb, rows=_rows([(typ, i, st) for i in range(1, 11)]))
            self.svc = self.service()
            head = self.ask(f"how many {'RFIs' if typ == 'RFI' else 'shop drawings'} are closed?", sender=typ)["display"]
            self.assertNotIn("closed", head.splitlines()[0], typ)
            self.assertIn("10", head.splitlines()[0])

    def test_arabic(self):
        head = self.ask("كم عدد تقارير NCR المغلقة؟", sender="s4")["display"].splitlines()[0]
        self.assertIn("7 من 10", head)


class TestDuplicateLogRows(DCCase):
    def _ask(self, *statuses, sender="s1"):
        rows = []
        for st in statuses:
            ret = _dt.date(2026, 10, 20) if st in ("A", "B", "C") else ""
            rows.append(("ZZ-TEST-MAT-ZZA-AA-BB-0001", "0", "Widget Item", _dt.date(2026, 10, 12), ret, st))
        make_workbook(self.wb, rows=rows)
        self.svc = self.service()
        return self.ask("MAT-ZZA-0001", sender=sender)["display"]

    def test_a_note_when_the_two_rows_differ(self):
        text = self._ask("B", "C")
        self.assertIn("more than once", text)
        self.assertEqual(text.count("*Note:*"), 1, text)
        self.assertRegex(text, r"(?i)status:\* approved as noted")          # the same row still wins

    def test_returned_beside_unreturned(self):
        text = self._ask("UR", "B")
        self.assertIn("more than once", text)
        self.assertRegex(text, r"(?i)status:\* approved as noted")

    def test_no_note_when_they_agree(self):
        self.assertNotIn("more than once", self._ask("B", "B"))

    def test_arabic(self):
        self._ask("B", "C")
        self.assertIn("أكثر من مرة", self.ask("ما حالة MAT-ZZA-0001؟", sender="s2")["display"])
