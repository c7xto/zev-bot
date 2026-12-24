"""Lane D-A (director questions): status words and codes, discipline filters, mail reading, out-of-scope, topic lists,
director wording, short references. SYNTHETIC fixtures only (invented refs, titles and mails)."""
from __future__ import annotations

import datetime as _dt
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import arabic_text as AT
from zevbot.dc import display as DLIST
from zevbot.dc import guard as G
from zevbot.dc.service import OUT_OF_SCOPE, DCService, out_of_scope, query_filters
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

D = _dt.date
P = "ZZ-TEST-"
NOW = _dt.datetime(2026, 11, 14, 10, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()
SYNC = "2026-11-14T09:30:00+04:00"


def R(t, d, n, rev, title, sent, ret, st, recv=""):
    return (f"{P}{t}-{d}-AA-BB-{n:04d}" if title is not None else "", rev, title or "", sent, ret, st, recv)


ROWS = [
    # shop drawings, landscape: two approved as noted, one Code A, one Code C, two under review (one dated upcoming)
    R("SD", "LAN", 1, "0", "Seat wall details", D(2026, 9, 1), D(2026, 9, 20), "B"),
    R("SD", "LAN", 2, "0", "Bench details", D(2026, 9, 2), D(2026, 9, 21), "B"),
    R("SD", "LAN", 3, "0", "Pergola details", D(2026, 9, 3), D(2026, 9, 22), "A"),
    R("SD", "LAN", 4, "0", "Irrigation layout", D(2026, 9, 4), D(2026, 9, 23), "C"),
    R("SD", "LAN", 5, "0", "Lighting layout", D(2026, 10, 1), "", "UR"),
    R("SD", "LAN", 6, "0", "Kerb layout", D(2026, 11, 16), "", "UR"),                 # dated after today
    R("SD", "ELE", 7, "0", "Landscape lighting cable", D(2026, 10, 2), "", "UR"),      # electrical, landscape title
    R("MAT", "LAN", 8, "0", "Irrigation pipes", D(2026, 9, 5), D(2026, 9, 25), "D"),
    R("MAT", "LAN", 9, "0", "Fitness equipment supply", D(2026, 7, 1), D(2026, 7, 20), "C"),
    R(None, None, 0, "1", None, D(2026, 8, 1), D(2026, 8, 25), "B"),                   # MAT-LAN-0009 rev 1 decided
    R("SAM", "LAN", 1, "0", "Fitness equipment trail", D(2026, 9, 18), "", "UR"),      # the sample, same week as a mail
    R("MAT", "LAN", 10, "0", "Planting soil", D(2026, 10, 3), "", "UR"),               # log UR, mail returned C
    R("SD", "LAN", 11, "0", "Planter details", D(2026, 10, 30), "", "UR"),             # a reminder mail before it
    R("RFI", "LAN", 12, "0", "Irrigation chamber query", D(2026, 10, 1), "", "HOLD"),
    R("RFI", "LAN", 13, "0", "Irrigation valve query", D(2026, 10, 2), D(2026, 10, 9), "R"),
    R("WIR", "LAN", 14, "0", "Irrigation trench inspection", D(2026, 10, 3), D(2026, 10, 4), "A"),
    R("WIR", "LAN", 15, "0", "Irrigation backfill inspection", D(2026, 10, 5), D(2026, 10, 6), "A"),
    R("TEC", "LAN", 9, "0", "Engineering logs", D(2026, 9, 1), D(2026, 9, 10), "B"),
]


def mail(mid, date, ref, rev, direction, st=None, subj=None):
    return (mid, date, subj or f"x {ref}_{rev} {direction}", [ref], rev, st, direction, "Synthetic mail.")


MAILS = [
    mail("m9s1", "2026-08-01T10:00:00+04:00", "MAT-LAN-0009", "01", "submission"),
    mail("m9s3", "2026-09-18T10:00:00+04:00", "MAT-LAN-0009", "03", "submission"),       # really the sample's mail
    mail("m10r", "2026-10-20T10:00:00+04:00", "MAT-LAN-0010", "0", "return", {"MAT-LAN-0010": {"rev": "0", "status": "C"}}),
    mail("m11r", "2026-10-23T10:00:00+04:00", "SD-LAN-0011", "00", "return"),          # a reminder before the submission
    mail("m11s", "2026-10-30T10:00:00+04:00", "SD-LAN-0011", "00", "submission"),
    mail("m12r", "2026-10-25T10:00:00+04:00", "RFI-LAN-0012", "00", "return"),         # the hold notice, no decision
]


class Case(unittest.TestCase):
    rows, mails = ROWS, MAILS

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-dc-director-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        wb = make_workbook(self.tmp / "ml.xlsx", rows=self.rows)
        self.gi = make_gmail_index(self.tmp / "gi.sqlite", last_sync=SYNC, mails=self.mails)
        (self.tmp / "c").mkdir()
        self.svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(self.gi),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}, "dc": {"consultant_name": "QQ"}},
                             clock=lambda: NOW, tmp_dir=str(self.tmp / "c"), state_dir=self.tmp / "st")

    def ask(self, q):
        return self.svc.lookup(q, "admin", "s1")


class TestStatusWords(Case):
    """#2: approved = Code A + B (split shown), rejected = Code C + D, "code X", 0 instead of nothing found."""

    def test_filters(self):
        self.assertEqual(query_filters("how many materials approved?")["statuses"], {"A", "B"})
        self.assertEqual(query_filters("how many submittals rejected?")["statuses"], {"C", "D"})
        self.assertEqual(query_filters("shop drawings code C")["statuses"], {"C"})
        self.assertEqual(query_filters("approved as noted")["statuses"], {"B"})
        self.assertEqual(query_filters("not approved")["statuses"], {"D"})
        self.assertTrue(query_filters("submittals rejected")["submittals"])

    def test_approved_shows_the_a_b_split(self):
        text = self.ask("how many landscape shop drawings approved so far?")["display"]
        self.assertIn("📊 *3 landscape shop drawings are approved (Code A or B)*", text)
        self.assertIn("• *Approved as noted (Code B):* 2", text)
        self.assertIn("• *Approved (Code A):* 1", text)

    def test_rejected_is_c_and_d_separately_and_never_inspections(self):
        text = self.ask("how many submittals rejected?")["display"]
        self.assertIn("• *Revise & resubmit (Code C):*", text)
        self.assertIn("• *Not approved (Code D):* 1", text)
        self.assertNotIn("Inspection", text)

    def test_code_letter_question(self):
        res = self.ask("how many shop drawings are code C?")
        self.assertIn("SD-LAN-AA-BB-0004", res["display"])        # the one Code C shop drawing

    def test_zero_is_a_count_not_nothing_found(self):
        res = self.ask("how many samples are code D?")
        self.assertEqual(res["status"], "multiple")
        self.assertTrue(res["display"].startswith("📊 *0 "), res["display"])
        self.assertNotIn("Nothing found", res["display"])


class TestDisciplineAndMergedStatus(Case):
    """#5: discipline + type + status combine; a title word keeps the status filter; one (merged) status."""

    def test_discipline_type_status(self):
        text = self.ask("how many landscape shop drawings still under review?")["display"]
        # SD-LAN-0005, 0006, 0011: never SD-ELE-0007 (electrical, though its title says landscape)
        self.assertTrue(text.startswith("📊 *3 landscape shop drawings are under review*"), text)

    def test_title_word_keeps_the_status_filter(self):
        res = self.ask("irrigation shop drawings code C")
        self.assertIn("SD-LAN-AA-BB-0004", res["display"])
        res = self.ask("irrigation shop drawings code D")
        self.assertTrue(res["display"].startswith("📊 *0 of the"), res["display"])

    def test_the_merged_status_is_the_one_counted(self):
        text = self.ask("how many materials code C")["display"]   # log UR, the return mail says C
        self.assertIn("MAT-LAN-AA-BB-0010", text)
        ur = self.ask("which materials under review")["display"]
        self.assertNotIn("MAT-LAN-0010", ur)


class TestMailReading(Case):
    """#7: withdrawal mails, reminders, the guard, samples, upcoming dates."""

    def test_withdrawal_subject_at_import(self):
        from scripts import gmail_import as GI
        m = {"id": "w1", "date": "2026-10-28T10:00:00+04:00", "subject": "Withdrawal of Material Submittal MAT-LAN-0099",
             "from": "x@company.test", "to": "y@consultant.test"}
        rec, _ = GI.normalise(m, {}, {"consultant.test"}, {"company.test"}, "2026-11-14T00:00:00")
        self.assertEqual(rec["direction"], "withdrawal")

    def test_sync_fixes_withdrawals_already_indexed(self):
        from zevbot.dc.sync import fix_withdrawal_direction
        gi = make_gmail_index(self.tmp / "gi2.sqlite", last_sync=SYNC, mails=[
            mail("w", "2026-10-28T10:00:00+04:00", "MAT-LAN-0099", "01", "submission",
                 subj="Withdrawal of Material Submittal MAT-LAN-0099"),
            mail("s", "2026-10-28T09:00:00+04:00", "MAT-LAN-0099", "01", "submission")])
        con = sqlite3.connect(gi)
        try:
            self.assertEqual(fix_withdrawal_direction(con), 1)
            self.assertEqual(fix_withdrawal_direction(con), 0)          # idempotent
            self.assertEqual(con.execute("select direction from gmail where message_id='w'").fetchone()[0], "withdrawal")
        finally:
            con.close()

    def test_a_reminder_before_the_submission_is_not_a_return(self):
        text = self.ask("SD-LAN-0011")["display"]
        self.assertIn("Returned:* Not yet", text)
        self.assertIn("Under review", text)

    def test_a_hold_notice_is_not_a_return(self):
        text = self.ask("RFI-LAN-0012")["display"]
        self.assertIn("On hold", text)
        self.assertNotIn("code not logged", text)

    def test_guard_rejects_returned_before_submitted(self):
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        r = self.svc._resolved("SD-LAN-0001", ctx)
        rec = r.revs[-1]
        rec_bad = dict(rec, sent="2026-09-20", returned="2026-09-01")
        bad = G.check({"status": "found", "display": "x", "matches": [{"ref": rec["ref"], "rev": rec["rev"], "status": "Approved as noted"}]},
                      {"SD-LAN-0001": type(r)("SD-LAN-0001", [rec_bad], r.events, [])}, self.svc._ref_keys(ctx))
        self.assertIn("returned_before_submitted", [v["rule"] for v in bad])

    def test_a_sample_mail_is_not_a_new_revision_of_the_material(self):
        text = self.ask("MAT-LAN-0009")["display"]
        self.assertIn("(Rev 1)", text)
        self.assertNotIn("(Rev 3)", text)
        self.assertIn("belongs to SAM-LAN-0001", text)

    def test_a_date_after_today_is_upcoming_never_a_fact(self):
        text = self.ask("SD-LAN-0006")["display"]
        self.assertIn("dated 16 Nov 2026 (upcoming)", text)
        self.assertNotIn("Submitted:* 16 Nov", text)
        listed = self.ask("which landscape shop drawings under review")["display"]
        self.assertIn("SD-LAN-0006", listed)
        self.assertIn("dated 16 Nov (upcoming)", DLIST.list_item(listed, "SD-LAN-0006"))
        self.assertNotIn("submitted 16 Nov", listed)
        self.assertEqual(self.svc.lookup("was SD-LAN-0006 submitted?", "admin", "s2")["display"].splitlines()[0],
                         "📤 *Not yet: it is dated 16 Nov (upcoming)*")


class TestOutOfScope(Case):
    """#8: cost, programme, manpower, other projects: one plain line, never closest titles."""

    def test_detection(self):
        for q in ("what's the cost of the playground equipment?", "how many workers on site today?",
                  "programme completion date for landscape?", "shop drawings on the Al Mamsha project?",
                  "كم تكلفة الألعاب"):
            self.assertTrue(out_of_scope(q), q)
        for q in ("quillcell status", "status of the plaza project", "irrigation shop drawings"):
            self.assertFalse(out_of_scope(q), q)

    def test_answer(self):
        res = self.ask("what's the cost of the irrigation pipes?")
        self.assertEqual(res["display"], OUT_OF_SCOPE)
        self.assertNotIn("Closest", res["display"])

    def test_weak_matches_get_no_closest_titles(self):
        res = self.ask("zzyzx qwerty")
        self.assertNotIn("Closest titles", res["display"])


class TestTopicLists(Case):
    """#9: submittals first, inspection requests last and only as a count, one summary line, verdicts on submittals."""

    def test_inspections_only_as_a_count(self):
        text = self.ask("irrigation")["display"]
        self.assertNotIn("WIR-LAN-0014", text)
        self.assertIn("2 inspection requests (counted, not listed)", text)
        summary = text.splitlines()[2]                                 # heading, type split, then the summary
        self.assertTrue(summary.endswith(".") and "submittals:" in summary, summary)

    def test_verdict_counts_submittals_only(self):
        text = self.ask("irrigation approved?")["display"]
        first = text.splitlines()[1].split("*Answer:* ")[1]    # the verdict is the Answer row under the heading
        self.assertNotIn("4 of", first)                     # the WIRs (Code A) and the RFI are not counted
        self.assertTrue(first.startswith(("No", "Not")), first)


class TestDirectorWording(Case):
    """#12: Code letters, plain words for undecided states, On hold, days with the consultant."""

    def test_code_letters_and_days(self):
        text = self.ask("SD-LAN-0001")["display"]
        self.assertIn("Status:* Approved as noted (Code B)", text)
        text = self.ask("SD-LAN-0005")["display"]
        self.assertIn("Under review (44 days with QQ, no approval date known)", text)

    def test_no_not_recorded_words(self):
        for q in ("SD-LAN-0011", "RFI-LAN-0012", "how many RFIs still open?"):
            text = self.ask(q)["display"]
            self.assertNotIn("Not recorded yet", text)
            self.assertNotIn("decision not recorded", text)
        self.assertIn("On hold", self.ask("how many RFIs still open?")["display"])

    def test_arabic_keeps_the_new_words(self):
        ar = AT.translate("• *Status:* Awaiting decision")
        self.assertIn("بانتظار", ar)


class TestShortRefs(Case):
    """#13: "LAN-0009" offers the matching refs across types."""

    def test_several_types(self):
        res = self.ask("LAN-0009")
        self.assertEqual(res["status"], "ambiguous")
        self.assertEqual(sorted(o["ref"] for o in res["options"]), ["MAT-LAN-0009", "TEC-LAN-0009"])

    def test_one_type(self):
        res = self.ask("LAN-0005")
        self.assertEqual(res["status"], "found")
        self.assertIn("SD-LAN-AA-BB-0005", res["display"])


# review round 1 (Fable on the D-A WIP): its own discipline code (GEN) so the counts above stay as they are
EXTRA = [
    R("MS", "GEN", 16, "0", "Labour camp layout", D(2026, 9, 1), D(2026, 9, 9), "B"),          # a register title
    R("SD", "GEN", 17, "0", "Gate details", D(2026, 10, 1), "", "UR"),                           # B2: logged sent
    R("MAT", "GEN", 18, "0", "Shade sail fabric", D(2026, 8, 1), D(2026, 8, 20), "C"),           # B3: decided Rev 0
    R("SAM", "GEN", 19, "0", "Shade sail fabric sample", D(2026, 10, 1), "", "UR"),              # its sample, same day
    R("SD", "GEN", 20, "0", "Fence details", D(2026, 9, 1), D(2026, 9, 10), "C"),                # M5: reissued by mail
    R("SD", "GEN", 21, "0", "Bollard details", D(2026, 10, 5), "", ""),                          # M6: no status yet
    R("SD", "STR", 22, "0", "Canopy columns", D(2026, 9, 1), D(2026, 9, 10), "C"),               # M7: STR exists
    R("SD", "ARC", 23, "0", "Structural steel canopy", D(2026, 10, 6), "", "UR"),                # M7: a title word
    R("SD", "GEN", 24, "0", "Signage details", "", D(2026, 10, 1), "B"),                         # M8: no sent date
    R("SD", "GEN", 26, "0", "External bench details", D(2026, 9, 2), D(2026, 9, 12), "B"),       # "landscape" ~ external
]
EXTRA_MAILS = [
    mail("g17r", "2026-10-10T10:00:00+04:00", "SD-GEN-0017", "00", "return", {"SD-GEN-0017": {"rev": "00", "status": "C"}}),
    mail("g17x", "2026-10-20T10:00:00+04:00", "SD-GEN-0017", "00", "submission"),     # the only submission mail: a re-send
    mail("g18s", "2026-10-01T09:00:00+04:00", "MAT-GEN-0018", "01", "submission"),     # Rev 1: the NEXT revision
    mail("g20s", "2026-10-12T10:00:00+04:00", "SD-GEN-0020", "01", "submission"),      # Rev 1 after the C return
    mail("g24s", "2026-10-10T10:00:00+04:00", "SD-GEN-0024", "00", "submission"),      # sent after the logged return
]


class TestReviewRound1(Case):
    rows, mails = ROWS + EXTRA, MAILS + EXTRA_MAILS

    def test_out_of_scope_is_not_over_broad(self):
        for q in ("completion certificate status", "programme submittal", "payment certificate approved?",
                  "handover documents", "total amount of submittals", "status of the plaza project",
                  "irrigation for this project", "الأعمال المدنية"):
            self.assertFalse(out_of_scope(q), q)
        for q in ("how many workers on site today?", "is the paving approved for the Riverside project?",
                  "كم عدد العمال", "what is the budget"):
            self.assertTrue(out_of_scope(q), q)
        res = self.ask("labour camp")                          # a register title holds "labour": a register question
        self.assertNotEqual(res["status"], "out_of_scope")
        self.assertIn("MS-GEN-AA-BB-0016", res["display"])

    def test_a_genuine_return_survives_a_later_resend(self):
        text = self.ask("SD-GEN-0017")["display"]
        self.assertIn("10 Oct", text)                          # the return mail of 10 Oct (Code C) stays a return
        self.assertIn("revise & resubmit", text.lower())
        tl = self.svc.timeline("SD-GEN-0017", "admin", "t17")
        kinds = [e["kind"] for r in tl["revisions"] for e in r["events"]]
        self.assertIn("returned", kinds)                       # the record and the timeline agree

    def test_a_resubmission_after_code_c_with_its_sample_stays_open(self):
        text = self.ask("MAT-GEN-0018")["display"]
        self.assertIn("(Rev 1)", text)                         # Rev 0 Code C: Rev 1 is the item's own resubmission
        self.assertNotIn("belongs to", text)                   # though its sample was logged the same day
        self.assertIn("MAT-GEN-AA-BB-0018", self.ask("which materials awaiting a decision")["display"])

    def test_count_fallback_keeps_a_real_topic_word(self):
        res = self.ask("which pergola irrigation shop drawings under review")   # both words are title words
        self.assertEqual(res["status"], "not_found", res["display"])   # never "all shop drawings under review"
        self.assertIn("pergola irrigation", res["display"].lower())

    def test_a_reissued_item_is_pending(self):
        text = self.ask("which shop drawings awaiting a decision")["display"]
        self.assertIn("SD-GEN-0020", text)                     # log Code C, Rev 1 mailed after the return
        self.assertNotIn("SD-GEN-0020", self.ask("which shop drawings under review")["display"])  # = UR only, as shown

    def test_under_review_is_ur_only(self):
        self.assertNotIn("SD-GEN-0021", self.ask("which shop drawings under review")["display"])

    def test_pending_is_code_ur_only(self):
        for q in ("which shop drawings pending", "which shop drawings are not yet approved"):
            f = query_filters(q)
            self.assertEqual(f["statuses"], {"UR"}, q)
            self.assertFalse(f["pending"], q)
            self.assertNotIn("SD-GEN-0021", self.ask(q)["display"], q)   # no status yet: "awaiting", not "pending"

    def test_awaiting_includes_a_submission_with_no_status(self):
        text = self.ask("which shop drawings awaiting a decision")["display"]
        self.assertIn("SD-GEN-0021", text)

    def test_discipline_word_that_is_a_title_word(self):
        res = self.ask("structural steel shop drawings under review")
        self.assertIn("SD-ARC-AA-BB-0023", res["display"])     # never a false "0"
        self.assertFalse(res["display"].startswith("0 "), res["display"])

    def test_a_log_return_with_no_sent_date_is_not_cut_by_the_guard(self):
        res = self.ask("SD-GEN-0024")
        self.assertNotIn("guard", res)
        self.assertIn("Approved as noted", res["display"])

    def test_inspection_line_grammar(self):
        rows = ROWS + [R("WIR", "GEN", 25, "0", "Gate frame inspection", D(2026, 10, 3), D(2026, 10, 4), "A")]
        from zevbot.dc import display as DD
        self.assertIn("1 inspection request (counted, not listed)", DD.multiple(
            [{"key": "WIR-GEN-0025", "ref": "x", "ref_type": "WIR", "rev": "0", "title": "t", "status_raw": "A"},
             {"key": "SD-GEN-0020", "ref": "y", "ref_type": "SD", "rev": "0", "title": "u", "status_raw": "C"}],
            2, "gate", {"fresh": False}, D(2026, 11, 14)))
        self.assertEqual(len(rows), len(ROWS) + 1)

    def test_arabic_lines(self):
        self.assertEqual(AT.translate("Also 2 inspection requests match."), "وأيضاً 2 من طلبات الفحص مطابقة.")
        self.assertIn("قادم", AT.translate("• *Submitted:* dated 16 Nov 2026 (upcoming)"))
        self.assertIn("من المقدمات", AT.translate("2 submittals: 1 approved, 1 under review."))
        ar = self.svc.lookup("هل تم تقديم SD-LAN-0006؟", "admin", "ar1")["display"]
        self.assertTrue(ar.startswith("📤 *ليس بعد: بتاريخ 16 Nov (قادم)*"), ar)
        ar = self.svc.lookup("كم مخطط تنفيذي معتمد", "admin", "ar2")["display"]
        self.assertIn("(Code B)", ar)                          # the A / B split in Arabic too
        self.assertIn("(Code A)", ar)

    def test_a_resubmission_after_a_withdrawal_stays_a_submission(self):
        from scripts import gmail_import as GI
        from zevbot.dc.sync import fix_withdrawal_direction
        subj = "Resubmission of Material Submittal MAT-GEN-0099 after withdrawal"
        m = {"id": "r1", "date": "2026-10-28T10:00:00+04:00", "subject": subj,
             "from": "x@company.test", "to": "y@consultant.test"}
        rec, _ = GI.normalise(m, {}, {"consultant.test"}, {"company.test"}, "2026-11-14T00:00:00")
        self.assertEqual(rec["direction"], "submission")
        gi = make_gmail_index(self.tmp / "gi3.sqlite", last_sync=SYNC,
                              mails=[mail("r", "2026-10-28T10:00:00+04:00", "MAT-GEN-0099", "01", "submission", subj=subj)])
        con = sqlite3.connect(gi)
        try:
            self.assertEqual(fix_withdrawal_direction(con), 0)
        finally:
            con.close()

    def test_the_audit_reads_the_answer_resolver(self):
        from zevbot.dc import audit as AU
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        out = AU.audit(self.svc, ctx)
        self.assertIn("MAT-LAN-0009", out["refs"]["mail_for_other_ref"])   # the sample's mail is not Rev 3 there either
        self.assertNotIn("MAT-LAN-0009", out["guard"]["refs"])

    def test_a_discipline_word_with_a_synonym_is_still_the_filter(self):
        res = self.ask("how many landscape shop drawings still under review?")   # "landscape" -> token synexternal
        self.assertTrue(res["display"].startswith("📊 *3 landscape shop drawings are under review*"), res["display"])

    def test_upcoming_headline(self):
        text = self.ask("SD-LAN-0006")["display"]
        self.assertTrue(text.startswith("📤 *SD-LAN-0006: upcoming submission*"), text)

    def test_returned_with_no_code_says_so_on_the_status_line(self):
        rec = {"returned": "2026-09-15", "status_raw": "", "ref_type": "MAT"}
        from zevbot.dc import display as DD
        self.assertEqual(DD.status_words(rec), "Returned, code not logged yet")



# review round 2 (Fable on 3e6d27e): each shape it reproduced
EXTRA2 = [
    R("SD", "GEN", 30, "0", "Pump plinth details", "", "", ""),                        # B1: no log dates, no status
    R("MAT", "GEN", 31, "0", "Rubber crumb surface", D(2026, 7, 1), D(2026, 7, 20), "C"),  # B2: decided Rev 0
    R("SAM", "GEN", 32, "0", "Rubber crumb surface sample", D(2026, 10, 2), "", "UR"),     # B2: its sample
    R("SD", "GEN", 33, "0", "Door schedule details", D(2026, 9, 1), D(2026, 9, 9), "B"),   # B6
]
EXTRA2_MAILS = [
    mail("h30r", "2026-10-10T10:00:00+04:00", "SD-GEN-0030", "00", "return", {"SD-GEN-0030": {"rev": "00", "status": "C"}}),
    mail("h30s", "2026-10-20T10:00:00+04:00", "SD-GEN-0030", "00", "submission"),     # only a later re-send
    mail("h31a", "2026-08-01T10:00:00+04:00", "MAT-GEN-0031", "01", "submission"),
    mail("h31b", "2026-08-20T10:00:00+04:00", "MAT-GEN-0031", "01", "return", {"MAT-GEN-0031": {"rev": "01", "status": "C"}}),
    mail("h31c", "2026-10-01T10:00:00+04:00", "MAT-GEN-0031", "02", "submission"),     # its own chain moved on
]


class TestReviewRound2(Case):
    rows, mails = ROWS + EXTRA2, MAILS + EXTRA2_MAILS

    def test_a_return_with_a_decision_survives_mail_only_ordering(self):
        text = self.ask("SD-GEN-0030")["display"]
        self.assertIn("revise & resubmit", text.lower())
        self.assertNotIn("Awaiting decision", text)

    def test_a_mail_chain_of_its_own_is_never_the_samples(self):
        text = self.ask("MAT-GEN-0031")["display"]
        self.assertIn("(Rev 2)", text)
        self.assertNotIn("belongs to", text)
        self.assertIn("MAT-GEN-AA-BB-0031", self.ask("which materials awaiting a decision")["display"])

    def test_the_real_shape_still_goes_to_the_sample(self):
        self.assertIn("belongs to SAM-LAN-0001", self.ask("MAT-LAN-0009")["display"])

    def test_withdrawal_subjects(self):
        from zevbot.dc.sync import is_withdrawal_subject as W
        for s in ("Withdrawal of Material Submittal MAT-X-0001", "Withdraw the material submittal MAT-X-0001 Rev 01",
                  "RE: Withdrawal of Submission SD-X-0002"):
            self.assertTrue(W(s), s)
        for s in ("Submission of SD-X-0001 Rev 02 (Rev 01 withdrawn)", "SD-X-0001 Rev 02 - supersedes withdrawn Rev 01",
                  "MAT-X-0003 cash withdrawal machine kiosk", "Resubmission of MAT-X-0001 after withdrawal"):
            self.assertFalse(W(s), s)

    def test_no_verdict_states_a_future_date_as_fact(self):
        for q in ("is the kerb layout under review?", "was the kerb layout returned?", "is SD-LAN-0006 approved?"):
            first = self.ask(q)["display"].splitlines()[0]
            self.assertEqual(first, "📤 *Not yet: it is dated 16 Nov (upcoming)*", q)
        ar = self.svc.lookup("هل SD-LAN-0006 معتمد؟", "admin", "ar6")["display"].splitlines()[0]
        self.assertIn("قادم", ar)

    def test_landscape_lighting_keeps_the_exact_title(self):
        self.assertIn("SD-ELE-AA-BB-0007", self.ask("landscape lighting")["display"])

    def test_out_of_scope_words_need_their_context(self):
        for q in ("lighting schedule", "door schedule", "planting schedule status", "staff room details", "people counter"):
            self.assertFalse(out_of_scope(q), q)
        for q in ("how many staff on site?", "people on site today", "what is the programme completion date?"):
            self.assertTrue(out_of_scope(q), q)
        self.assertNotEqual(self.ask("door schedule")["status"], "out_of_scope")

    def test_not_yet_approved_is_not_approved_items(self):
        text = self.ask("which shop drawings are not yet approved")["display"]
        self.assertNotIn("SD-LAN-0001", text)                  # approved as noted: never listed

    def test_an_early_mail_with_a_decision_is_named_as_early(self):
        rows = ROWS + [R("SD", "GEN", 40, "0", "Kiosk details", D(2026, 10, 30), "", "UR")]
        mails = MAILS + [mail("k40", "2026-10-20T10:00:00+04:00", "SD-GEN-0040", "00", "return",
                              {"SD-GEN-0040": {"rev": "00", "status": "C"}})]
        wb = make_workbook(self.tmp / "ml40.xlsx", rows=rows)
        gi = make_gmail_index(self.tmp / "gi40.sqlite", last_sync=SYNC, mails=mails)
        svc = DCService({"paths": {"master_logs": str(wb), "gmail_index": str(gi),
                                   "dc_discrepancies": str(self.tmp / "d40.sqlite")}, "dc": {"consultant_name": "QQ"}},
                        clock=lambda: NOW, tmp_dir=str(self.tmp / "c"), state_dir=self.tmp / "st40")
        text = svc.lookup("any update on SD-GEN-0040", "admin", "k")["display"]
        self.assertIn("dated before the logged submission is not counted", text)
        self.assertNotIn("carries no decision", text)

    def test_no_false_no_email_line(self):
        text = self.svc.lookup("any update on RFI-LAN-0012", "admin", "u12")["display"]
        self.assertNotIn("No email found for this item.", text)
        self.assertIn("carries no decision", text)


if __name__ == "__main__":
    unittest.main()
