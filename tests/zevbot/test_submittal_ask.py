"""Phase 2 submittal questions on WhatsApp (zevbot/dc/submittal_ask.py, SubmittalTracker.returns, the router rule and the
pilot wiring) on SYNTHETIC fixtures. Clock: Fri 13 Nov 2026 12:00 Dubai (Dubai week: Monday 9 Nov .. today)."""
from __future__ import annotations

import datetime as _dt
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import display as D
from zevbot.dc import submittal_ask as SA
from zevbot.dc.cutoff import DUBAI
from zevbot.dc.service import DCService
from zevbot.dc.submittals import SubmittalTracker
from zevbot.router import Router
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_media_support import FakeInterceptor, MediaCase
from tests.fixtures.dc_synthetic import FRESH_SYNC, STALE_SYNC, make_gmail_index, make_workbook

Dt = _dt.date
TODAY = Dt(2026, 11, 13)                                                   # a Friday
CLOCK = _dt.datetime(2026, 11, 13, 12, 0, tzinfo=DUBAI).timestamp()
SYNC = "2026-11-13T06:00:00+00:00"                                         # 2 h before CLOCK


def R(num, rev, title, sent, ret, status, disc="ZLA", typ="MAT"):
    ref = f"ZZ-TEST-{typ}-{disc}-AA-BB-{num}" if title is not None else ""
    return (ref, rev, title or "", sent, ret, status)


ROWS = [
    R("0301", "0", "Rejected on Wednesday", Dt(2026, 11, 1), Dt(2026, 11, 11), "D", typ="SD"),
    R("0302", "0", "Approved as noted on Thursday", Dt(2026, 11, 2), Dt(2026, 11, 12), "B"),
    R("0303", "0", "Returned last week", Dt(2026, 10, 20), Dt(2026, 11, 5), "C", typ="SD"),
    R("0304", "0", "Returned by mail, rejected", Dt(2026, 11, 3), "", "UR"),
    R("0305", "0", "Returned by mail, no code", Dt(2026, 11, 3), "", "UR"),
    R("0306", "0", "Withdrawn this week", Dt(2026, 11, 3), Dt(2026, 11, 11), "W"),
    R("0307", "0", "Multi reference mail", Dt(2026, 11, 3), "", "UR"),
    R("0308", "0", "Approved today", Dt(2026, 11, 1), Dt(2026, 11, 13), "A", typ="SD"),
    R("0309", "0", "Pending forty days", Dt(2026, 10, 4), "", "UR"),
    R("0310", "0", "Pending ten days", Dt(2026, 11, 3), "", "UR"),
    R("0311", "0", "Returned with no status", Dt(2026, 11, 2), Dt(2026, 11, 12), ""),
]
MAILS = [
    ("m-304", "2026-11-12T10:00:00+04:00", "RE: 0304", ["MAT-ZLA-0304"], None,
     {"MAT-ZLA-0304": {"rev": "0", "status": "D"}}, "return", "x"),
    ("m-305", "2026-11-12T10:00:00+04:00", "RE: 0305", ["MAT-ZLA-0305"], "00", None, "return", "x"),
    ("m-307", "2026-11-12T10:00:00+04:00", "RE: two", ["MAT-ZLA-0307", "MAT-ZLA-0302"], "00", None, "return", "x"),
    ("m-399", "2026-11-12T10:00:00+04:00", "RE: 0399_01", ["SD-ZLA-0399"], "01", None, "return", "x"),
]


class Case(unittest.TestCase):
    sync = SYNC

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-ask-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "copies").mkdir()
        self.wb = make_workbook(self.tmp / "master_logs.xlsx", ROWS)
        self.gi = make_gmail_index(self.tmp / "gmail_index.sqlite", self.sync, MAILS)
        self.svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gi),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}, "dc": {}},
                             clock=lambda: CLOCK, tmp_dir=str(self.tmp / "copies"), state_dir=self.tmp / "s")
        self.tr = SubmittalTracker(self.svc)

    def week(self):
        return Dt(2026, 11, 9), TODAY

    def keys(self, res):
        return {i["key"] for i in res["items"]}


class TestParse(unittest.TestCase):
    def p(self, text):
        a = SA.parse(text, TODAY)
        return None if a is None else a.to_json()

    def test_english_pending(self):
        for q, days in [("what's pending with the consultant", 0), ("what's pending with the consultant >14 days", 14),
                        ("pending with Kestrel over 2 weeks", 14), ("which submittals are with the consultant for more "
                                                                  "than 30 days", 30),
                        ("overdue submittals", 0), ("anything outstanding with the consultant older than a month", 30),
                        ("submittals not yet returned by the consultant", 0), ("pending with consultant 21+ days", 21)]:
            a = self.p(q)
            self.assertEqual((a["kind"], a["min_days"], a["lang"]), ("pending", days, "en"), q)

    def test_english_periods(self):
        for q, kind, period, start, end in [
                ("what came back today", "returned", "today", "2026-11-13", "2026-11-13"),
                ("any returns yesterday?", "returned", "yesterday", "2026-11-12", "2026-11-12"),
                ("what was rejected this week", "rejected", "this_week", "2026-11-09", "2026-11-13"),
                ("what was rejected last week", "rejected", "last_week", "2026-11-02", "2026-11-08"),
                ("what was approved in the last 7 days", "approved", "days:7", "2026-11-07", "2026-11-13"),
                ("what was approved in the past week", "approved", "days:7", "2026-11-07", "2026-11-13"),
                ("what got returned this month", "returned", "this_month", "2026-11-01", "2026-11-13"),
                ("did anything come back today?", "returned", "today", "2026-11-13", "2026-11-13"),
                ("which submittals came back this week", "returned", "this_week", "2026-11-09", "2026-11-13"),
                ("what came back from the consultant today", "returned", "today", "2026-11-13", "2026-11-13"),
                ("what has come back this week", "returned", "this_week", "2026-11-09", "2026-11-13")]:
            a = self.p(q)
            self.assertEqual((a["kind"], a["period"], a["start"], a["end"]), (kind, period, start, end), q)

    def test_arabic(self):
        for q, kind, extra in [("ايش المعلق عند الاستشاري اكثر من 14 يوم", "pending", ("min_days", 14)),
                               ("المعلقة عند الاستشاري أكثر من اسبوعين", "pending", ("min_days", 14)),
                               ("المعلقة عند الاستشاري أكثر من ١٤ يوم", "pending", ("min_days", 14)),
                               ("شو اللي رجع اليوم", "returned", ("period", "today")),
                               ("هل رجع شي اليوم؟", "returned", ("period", "today")),
                               ("ايش اللي انرفض هذا الاسبوع", "rejected", ("period", "this_week")),
                               ("ايش المرفوض الاسبوع الماضي", "rejected", ("period", "last_week")),
                               ("ايش اللي اعتمدوه امس", "approved", ("period", "yesterday"))]:
            a = self.p(q)
            self.assertIsNotNone(a, q)
            self.assertEqual((a["kind"], a["lang"], a[extra[0]]), (kind, "ar", extra[1]), q)

    def test_not_a_list_question(self):
        """Left to the existing lookup: a reference, a yes/no question, a plain topic, no cue."""
        for q in ["status of MAT-LAN-0042", "is MAT-LAN-0042 returned today", "is quillcell approved this week?",
                  "what is pending", "which submittals are still under review?", "any update on quillcell",
                  "gate pass for a truck today", "hello", "was the consultant's reply good?", "is it pending with the consultant?",
                  "what time did the truck come back today", "did the workers come back today?",
                  "when did the driver get back this week", "who came back from the site today",
                  "هل المادة معتمدة اليوم؟", "شو وضع الكويلسيل", "تصريح بوابة اليوم"]:
            self.assertIsNone(self.p(q), q)

    def test_week_starts_on_monday(self):
        self.assertEqual(SA._period_window("this_week", 0, Dt(2026, 11, 9)), (Dt(2026, 11, 9), Dt(2026, 11, 9)))
        self.assertEqual(SA._period_window("this_week", 0, Dt(2026, 11, 15)), (Dt(2026, 11, 9), Dt(2026, 11, 15)))
        self.assertEqual(SA._period_window("last_week", 0, Dt(2026, 11, 9)), (Dt(2026, 11, 2), Dt(2026, 11, 8)))


class TestReturns(Case):
    def test_returned_this_week(self):
        res = self.tr.returns("admin", *self.week(), "returned")
        self.assertEqual(self.keys(res), {"SD-ZLA-0301", "MAT-ZLA-0302", "MAT-ZLA-0304", "MAT-ZLA-0305", "SD-ZLA-0308",
                                          "MAT-ZLA-0311"})
        by = {i["key"]: i for i in res["items"]}
        self.assertEqual(by["MAT-ZLA-0304"]["source"], "mail")            # not logged yet: from the mail
        self.assertEqual(by["MAT-ZLA-0304"]["status"], "Not approved")
        self.assertEqual(by["MAT-ZLA-0305"]["status"], "Returned, decision not recorded yet")
        self.assertEqual(by["MAT-ZLA-0311"]["status"], "Returned, decision not recorded yet")   # logged, no status
        self.assertNotIn("MAT-ZLA-0306", by)                              # a withdrawal is not a return
        self.assertNotIn("MAT-ZLA-0307", by)                              # multi-reference mail: no revision for it
        self.assertNotIn("SD-ZLA-0399", by)                               # not logged, revision from a subject only
        self.assertEqual(res["counts"]["skipped_rev_unknown"], 2)
        self.assertEqual([i["returned"] for i in res["items"]], sorted((i["returned"] for i in res["items"]),
                                                                       reverse=True))

    def test_rejected_never_guesses_a_decision(self):
        res = self.tr.returns("admin", *self.week(), "rejected")
        self.assertEqual(self.keys(res), {"SD-ZLA-0301", "MAT-ZLA-0304"})
        self.assertEqual({u["key"] for u in res["undecided"]}, {"MAT-ZLA-0305", "MAT-ZLA-0311"})
        self.assertEqual(len(res["all_returned"]), 4)                     # 0301 D, 0302 B, 0304 D, 0308 A

    def test_approved_counts_a_and_b(self):
        res = self.tr.returns("admin", *self.week(), "approved")
        self.assertEqual(self.keys(res), {"MAT-ZLA-0302", "SD-ZLA-0308"})

    def test_today_yesterday_last_week(self):
        self.assertEqual(self.keys(self.tr.returns("admin", TODAY, TODAY, "returned")), {"SD-ZLA-0308"})
        y = Dt(2026, 11, 12)
        self.assertEqual(self.keys(self.tr.returns("admin", y, y, "returned")),
                         {"MAT-ZLA-0302", "MAT-ZLA-0304", "MAT-ZLA-0305", "MAT-ZLA-0311"})
        self.assertEqual(self.keys(self.tr.returns("admin", Dt(2026, 11, 2), Dt(2026, 11, 8), "returned")),
                         {"SD-ZLA-0303"})

    def test_nothing_is_none(self):
        res = self.tr.returns("admin", Dt(2026, 9, 1), Dt(2026, 9, 2), "returned")
        self.assertEqual((res["status"], res["count"]), ("none", 0))

    def test_stale_mail_gives_log_returns_only(self):
        self.gi.unlink()
        make_gmail_index(self.gi, STALE_SYNC, MAILS)
        res = self.tr.returns("admin", *self.week(), "returned")
        self.assertEqual(self.keys(res), {"SD-ZLA-0301", "MAT-ZLA-0302", "SD-ZLA-0308", "MAT-ZLA-0311"})
        self.assertEqual(res["freshness"]["state"], "stale")

    def test_role_gate(self):
        for role in ("viewer", "site", None):
            self.assertEqual(self.tr.returns(role, *self.week())["status"], "refused")

    def test_is_read_only(self):
        import hashlib
        h = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()  # noqa: E731
        before = (h(self.wb), h(self.gi))
        self.tr.returns("admin", *self.week(), "returned")
        self.tr.pending("admin", 0)
        self.assertEqual((h(self.wb), h(self.gi)), before)


class TestRender(Case):
    def ask(self, text):
        return SA.parse(text, TODAY)

    def test_returned_verdict_first_english(self):
        res = self.tr.returns("admin", *self.week(), "returned")
        text = SA.render_returns(res, self.ask("what came back this week"), "en")
        lines = text.splitlines()
        self.assertEqual(lines[0], "📬 *6 came back this week*")
        self.assertIn("• 2 returned, decision not recorded yet", lines[2:6])        # a long summary goes down, one part per line
        self.assertIn("*MAT-ZLA-0304:*", text)
        self.assertIn("(email; MASTER LOGS not updated)", text)
        self.assertEqual(text.count("Send LIST"), 0)                       # 6 lines fit: no LIST offer
        self.assertIn("*Mail:* checked up to", text)
        self.assertEqual(lines[-1], "_Send a reference for the full status._")      # the italic footer is last

    def test_rejected_none_says_what_did_come_back(self):
        res = self.tr.returns("admin", Dt(2026, 11, 2), Dt(2026, 11, 8), "rejected")
        text = SA.render_returns(res, self.ask("what was rejected last week"), "en")
        self.assertTrue(text.startswith("❌ *No rejected submittals last week*"), text)
        self.assertIn("1 came back: 1 revise & resubmit (Code C)", text)

    def test_rejected_lists_and_reports_unknowns_as_unknown(self):
        res = self.tr.returns("admin", *self.week(), "rejected")
        text = SA.render_returns(res, self.ask("what was rejected this week"), "en")
        self.assertTrue(text.startswith("❌ *2 rejected this week*"), text)
        self.assertIn("2 came back with the decision not in the mail index", text)
        self.assertIn("Not counted as rejected.", text)

    def test_arabic_replies_keep_refs_and_dates_latin(self):
        res = self.tr.returns("admin", *self.week(), "rejected")
        text = SA.render_returns(res, self.ask("ايش اللي انرفض هذا الاسبوع"), "ar")
        self.assertTrue(text.startswith("❌ *2 مرفوض هذا الأسبوع*"), text)
        self.assertIn("*SD-ZLA-0301:*", text)
        self.assertIn("غير معتمد", text)
        self.assertRegex(text, r"\(1[12] Nov\)")
        pend = self.tr.pending("admin", 14, limit=None)
        ptext = SA.render_pending(pend, "ar")
        self.assertTrue(ptext.splitlines()[0].startswith("⏳ *1 عنصر عند KESTREL لأكثر من 14 يوم*"), ptext)
        self.assertIn("يوم (منذ", ptext)

    def test_list_offer_and_full_list(self):
        rows = [R(f"{400 + i:04d}", "0", f"Bulk item number {i}", Dt(2026, 9, 1) + _dt.timedelta(days=i), "", "UR")
                for i in range(30)]
        make_workbook(self.wb, rows)
        res = self.tr.pending("admin", 14, limit=None)
        text = SA.render_pending(res, "en")
        self.assertEqual(len(text.splitlines()), 1 + 1 + 1 + SA.MAX_LINES + 1 + 1)  # heading, mail row, blank, 8 items, blank, footer
        self.assertIn("Oldest 8 of 30 shown. Send LIST for all 30.", text)
        self.assertLessEqual(len(text), D.MAX_CHARS)
        full = SA.render_pending(res, "en", full=True, limit=980)
        self.assertLessEqual(len(full), 980)
        self.assertGreater(len(full.splitlines()), len(text.splitlines()))
        self.assertNotIn("Send LIST", full)
        self.assertIn("the message is full", full)
        ar = SA.render_pending(res, "ar")
        self.assertIn("اكتب LIST لعرض الكل (30)", ar)

    def test_no_raw_codes(self):
        res = self.tr.returns("admin", *self.week(), "returned")
        for lang in ("en", "ar"):
            text = SA.render_returns(res, self.ask("what came back this week"), lang)
            body = re.sub(r"\*?[A-Z]{2,4}-[A-Z]{2,4}-\d+\S*", "", text)
            body = re.sub(r"Code [A-D](?![A-Za-z])", "", body)       # director wording: the letter beside the words is fine
            self.assertIsNone(re.search(r"(?<![A-Za-z0-9\-])(A|B|C|D|UR|W|FI)(?![A-Za-z0-9\-])",
                                        body.replace("Rev ", "").replace("LIST", "")), text)

    def test_unavailable_data_is_none(self):
        self.wb.unlink()
        self.assertIsNone(SA.answer(self.tr, SA.parse("what's pending with the consultant", TODAY)))
        self.assertIsNone(SA.answer(self.tr, SA.parse("what came back today", TODAY)))


class TestAskMemory(unittest.TestCase):
    def test_ttl_clear_and_entry_ttl(self):
        t = [1000.0]
        with tempfile.TemporaryDirectory() as d:
            m = SA.AskMemory(Path(d) / "m.json", ttl=100, clock=lambda: t[0])
            m.put("a", {"kind": "ask"})
            m.put("b", {"kind": "digest", "ttl": 1000})
            self.assertEqual(m.get("a")["kind"], "ask")
            t[0] += 500
            self.assertIsNone(m.get("a"))                                 # expired
            self.assertEqual(m.get("b")["kind"], "digest")                # its own, longer ttl
            m.put("c", {"kind": "ask"})
            self.assertIsNone(m.get("a"))
            m.clear("b")
            self.assertIsNone(m.get("b"))
            self.assertNotIn("0000", (Path(d) / "m.json").read_text(encoding="utf-8"))   # a key, never a number


class TestRouterRule(unittest.TestCase):
    def setUp(self):
        self.r = Router({}, clock=lambda: CLOCK)

    def test_rule_for_dc_roles(self):
        for role in ("owner", "admin", "dc"):
            r = self.r.rule("what's pending with the consultant over 14 days", "", role)
            self.assertEqual((r.intent, r.rule), ("DC_LOOKUP", "submittal_list"), role)
            self.assertEqual(r.extra["ask"]["min_days"], 14)
        r = self.r.rule("what was rejected this week", "", "owner")
        self.assertEqual(r.extra["ask"]["start"], "2026-11-09")
        r = self.r.rule("ايش المعلق عند الاستشاري", "", "owner")
        self.assertEqual((r.rule, r.extra["ask"]["lang"]), ("submittal_list", "ar"))

    def test_roles_without_dc_rights_never_get_it(self):
        for role in ("site", "hse", "viewer", None):
            r = self.r.rule("what's pending with the consultant", "", role)
            self.assertNotEqual(getattr(r, "rule", ""), "submittal_list", role)

    STOLEN_BEFORE = [  # Fable review of f69aa81: these moved from GATEPASS (first five) or nothing to the list rule
        ("gate pass for the truck returned today", "GATEPASS"), ("gate pass for the delivery at Kestrel office", "GATEPASS"),
        ("gate pass approved today?", "GATEPASS"), ("تصريح خروج مواد مرتجع اليوم", "GATEPASS"),
        ("اعتمد التصريح اليوم", "GATEPASS"), ("موافق اليوم", None), ("approved today", None),
        ("I am with the consultant now", None), ("driver returned yesterday with the scaffolding", None),
        ("material returned today", None), ("what time did the driver return yesterday", None),
        ("I'm waiting for the consultant", None), ("meeting with kestrel tomorrow", None),
        ("he is at the consultant office today", None), ("we were rejected at the gate today", None),
        ("المورد رجع اليوم", None), ("المورد رد اليوم", None), ("انا مع الاستشاري الحين", None),
        ("السواق رجع امس", None), ("وافقوا اليوم", None), ("رفضوا التصريح اليوم", "GATEPASS"),
        ("the truck delivered the lighting poles yesterday but was the MS ever approved by the consultant", None),
        ("وين وصل الـ MS حق البلاط، رجعوه ولا للحين عند الاستشاري؟", None),
        ("send the approved drawings today", None),        # Fable review of 0e30f4b: an imperative, not a question
        ("send me what came back today", None),
    ]

    def test_gate_pass_and_chat_are_never_taken(self):
        for text, intent in self.STOLEN_BEFORE:
            for role in ("owner", "admin"):
                r = self.r.route(text, "", role, pending_approval=False)
                self.assertNotEqual(r.rule, "submittal_list", (text, role))
                if intent:
                    self.assertEqual(r.intent, intent, (text, role))
            self.assertIsNone(SA.parse(text, TODAY), text)

    def test_open_request_or_open_question_wins(self):
        q = "what's pending with the consultant"
        self.assertEqual(self.r.route(q, "", "owner").rule, "submittal_list")
        self.assertNotEqual(self.r.route(q, "", "owner", open_request=True).rule, "submittal_list")
        self.assertNotEqual(self.r.route(q, "", "owner", pending_ask="earlier message").rule, "submittal_list")

    def test_other_questions_keep_their_rules(self):
        for text, rule in [("status of MAT-LAN-0042", "dc_more"), ("is quillcell submitted?", "dc_pattern"),
                           ("any update on quillcell", "dc_pattern"), ("gate pass for a truck", "gatepass_words")]:
            self.assertEqual(self.r.rule(text, "", "owner").rule, rule, text)
        self.assertEqual(self.r.rule("yes", "", "owner").rule, "yes")        # approvals are decided first


# ---------------------------------------------------------------- the pilot: answered from code, no model
class StubModel:
    def __init__(self):
        self.calls = []

    def sender_key(self, jid):
        return "k" * 32

    def answer(self, sender_jid, text, attachments=None):
        from zevbot.responder import Answer
        self.calls.append(text)
        return Answer("ok", "Model answer.")


class TestPilot(MediaCase):
    def setUp(self):
        super().setUp()
        self.clock.t = CLOCK
        self.wb = make_workbook(self.tmp / "master.xlsx", ROWS)
        self.gi = make_gmail_index(self.tmp / "gmail.sqlite", SYNC, MAILS)
        self.cfg = self.mcfg(paths={"work_dir": str(self.work), "out_dir": str(self.out),
                                    "master_logs": str(self.wb), "gmail_index": str(self.gi),
                                    "dc_discrepancies": str(self.tmp / "disc.sqlite")},
                             roles={OWNER: "owner", SECOND: "site"})
        self.model = StubModel()
        self.p, self.ob = self.pilot(self.cfg, self.model)

    def ask(self, text, who=OWNER, mid=None):
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=who, mid=mid or f"A{self.clock.t}", content=text, ts=self.clock.t - 1))
        self.p.run_ready()
        return [d["payload"]["message"] for d in self.dry()[n:]]

    def test_pending_is_answered_from_code_in_one_message(self):
        out = self.ask("what's pending with the consultant over 14 days")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("⏳ *1 item with KESTREL over 14 days*"), out[0])
        self.assertEqual(self.model.calls, [])                              # no model call

    def test_arabic_question_gets_an_arabic_answer(self):
        out = self.ask("ايش اللي انرفض هذا الاسبوع")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("❌ *2 مرفوض هذا الأسبوع*"), out[0])
        self.assertEqual(self.model.calls, [])

    def test_list_follows_the_last_answer_and_other_text_ends_it(self):
        rows = [R(f"{500 + i:04d}", "0", f"Bulk item number {i}", Dt(2026, 9, 1) + _dt.timedelta(days=i), "", "UR")
                for i in range(30)]
        make_workbook(self.wb, rows)
        first = self.ask("what's pending with the consultant")
        self.assertIn("Send LIST for all 30.", first[0])
        full = self.ask("LIST")
        self.assertEqual(len(full), 1)
        self.assertGreater(len(full[0].splitlines()), len(first[0].splitlines()))
        self.assertLessEqual(len(full[0]), self.ob.max_chars)
        self.assertEqual(self.model.calls, [])
        self.ask("hello")                                                    # any other text ends the context
        self.ask("LIST")
        self.assertEqual(self.model.calls[-1], "LIST")                       # now the existing path (model) gets it

    def test_arabic_list_keeps_the_language(self):
        rows = [R(f"{600 + i:04d}", "0", f"Bulk item number {i}", Dt(2026, 9, 1) + _dt.timedelta(days=i), "", "UR")
                for i in range(30)]
        make_workbook(self.wb, rows)
        self.ask("المعلقة عند الاستشاري")
        full = self.ask("القائمة")
        self.assertEqual(len(full), 1)
        self.assertIn("يوم (منذ", full[0])

    def test_other_questions_still_go_to_the_model(self):
        self.ask("status of MAT-ZLA-0301")
        self.ask("is quillcell submitted?")
        self.assertEqual(len(self.model.calls), 2)

    def test_a_role_without_dc_rights_is_not_answered(self):
        out = self.ask("what's pending with the consultant", who=SECOND)
        self.assertNotIn("items with KESTREL", " ".join(out))

    def test_unreadable_data_falls_back_to_the_model(self):
        self.wb.unlink()
        self.ask("what's pending with the consultant")
        self.assertEqual(len(self.model.calls), 1)

    def test_router_log_has_no_text_by_default(self):
        self.ask("what's pending with the consultant")
        log = (self.state.path.parent / "router.jsonl")
        recs = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        sub = [r for r in recs if r["rule"] == "submittal_list"]
        self.assertEqual(len(sub), 1)
        self.assertNotIn("text", sub[0])
        self.assertEqual(sub[0]["outcome"], "submittals")


if __name__ == "__main__":
    unittest.main()
