"""Arabic DC answers batch on SYNTHETIC data:
#1 an Arabic question gets an Arabic display, #15 Arabic topic words from an editable data file,
#12 five-letter prefixes (block ~ blockwork) ranked below direct hits, #13 supplier bracket, #16 "(was: ...)".
"""
from __future__ import annotations

import datetime as _dt
import json
import unittest

from zevbot.dc import arabic as AR
from zevbot.dc import display as DLIST
from zevbot.dc import arabic_text as AT
from zevbot.dc import display as D
from zevbot.dc.topic import TitleIndex, arabic_topic_query
from zevbot.responder import reply_language_mismatch, style_card
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_reply_language_and_bare_yes import AR_Q, EN_REPLY, SeqRunner
from tests.zevbot.test_responder_pilot import ResponderCase, stream_out
from tests.zevbot.test_dc_lookup import DCCase
from tests.fixtures.dc_synthetic import make_workbook

DT = _dt.date


class TestArabicTopicData(unittest.TestCase):
    def test_the_owners_examples_resolve(self):
        self.assertEqual(arabic_topic_query("هل تم تقديم الكويلسل؟"), "quillcell")
        self.assertEqual(arabic_topic_query("حالة العشب الصناعي"), "artificial grass")
        self.assertEqual(arabic_topic_query("ايش صار على الانارة الخارجية"), "lighting external")

    def test_phrases_proclitics_and_fillers(self):
        self.assertEqual(arabic_topic_query("ايش صار على العزل المائي"), "waterproofing")
        self.assertEqual(arabic_topic_query("هل تم اعتماد بالمولد"), "generator")          # بال = with the
        self.assertEqual(arabic_topic_query("عزل مائي للسطح"), "waterproofing roof")      # لل = for the
        self.assertEqual(arabic_topic_query("هل تم تقديم الكويلسل للاستشاري؟"), "quillcell")   # the consultant: a filler

    def test_spelling_variants_fold(self):
        for q in ("إنارة", "اناره", "الانارة", "الإنارة"):
            self.assertEqual(arabic_topic_query(q), "lighting", q)

    def test_unknown_word_is_never_guessed(self):
        self.assertEqual(arabic_topic_query("لوحة التحكم"), "لوحة التحكم")
        self.assertEqual(arabic_topic_query("لوحة التحكم MAT-ZZZ-0001"), "MAT-ZZZ-0001")   # a reference still decides

    def test_the_data_file_is_editable_and_complete(self):
        data = json.loads(AR.DATA_FILE.read_text(encoding="utf-8"))
        self.assertGreater(len(data["topics"]), 150)
        for key in ("fillers", "drop", "topics", "_readme"):
            self.assertIn(key, data)
        self.assertTrue(all(isinstance(v, str) and v.strip() for v in data["topics"].values()))

    def test_a_new_file_and_config_entries_change_the_answer(self):
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp()) / "t.json"
        tmp.write_text(json.dumps({"fillers": ["ايش"], "drop": [], "topics": {"مظلات": "canopy", "كلب": "dog"}},
                                  ensure_ascii=False), encoding="utf-8")
        data = AR.load_data(tmp)
        self.assertEqual(AR.arabic_topic_query("ايش مظلات", data=data), "canopy")
        self.assertEqual(AR.arabic_topic_query("ايش كويلسل", data=data), "ايش كويلسل")          # not in this file: unknown
        self.assertEqual(AR.arabic_topic_query("ايش كويلسل", {"كويلسل": "quillcell"}, data=data), "quillcell")  # config entry
        self.assertEqual(AR.load_data(tmp.parent / "missing.json").topics, {})                 # unreadable: empty, no crash


class TestDataFileShipsWithTheCommit(unittest.TestCase):
    """Fable review: the word list sat under a git-ignored data/ folder and loaded as empty lists in a clean checkout."""

    def test_the_file_is_not_ignored_by_git(self):
        import shutil
        import subprocess
        git = shutil.which("git")
        if not git:
            self.skipTest("git not available")
        rel = AR.DATA_FILE.resolve().relative_to(AR.DATA_FILE.resolve().parents[2]).as_posix()
        out = subprocess.run([git, "check-ignore", "-q", rel], cwd=AR.DATA_FILE.resolve().parents[2])
        self.assertEqual(out.returncode, 1, f"{rel} is ignored by .gitignore: it would not be committed")

    def test_the_default_data_has_the_words(self):
        self.assertGreater(len(AR.DEFAULT.topics), 150)
        self.assertGreater(len(AR.DEFAULT.fillers), 40)

    def test_a_missing_or_broken_file_is_logged_loudly(self):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        with self.assertLogs("zevbot.dc.arabic", level="ERROR") as cm:
            self.assertEqual(AR.load_data(d / "nope.json").topics, {})
        self.assertIn("NOT loaded", cm.output[0])
        (d / "bad.json").write_text("{ not json", encoding="utf-8")
        with self.assertLogs("zevbot.dc.arabic", level="ERROR"):
            AR.load_data(d / "bad.json")
        (d / "empty.json").write_text('{"topics": {}}', encoding="utf-8")
        with self.assertLogs("zevbot.dc.arabic", level="ERROR") as cm:
            AR.load_data(d / "empty.json")
        self.assertIn("no topics", cm.output[0])


def card(reply, question=AR_Q):
    """Free-form model text comes out as a house-style card (19 Nov); the words stay the model's."""
    return style_card(reply, question, 1000)


class TestArabicFallback(ResponderCase):
    """Fable review: when the language retry fails, a Document Control answer falls back to the DC service's Arabic."""
    EN_DC = "Quillcell: *SD-GEO-0001* Rev 1, approved as noted (B) on 3 Nov."   # a reference the DC parser knows
    AR_TEXT = "نعم، تم التقديم 12 Oct.\n*ZZ-TEST-SD-GEO-AA-BB-0001: معتمد مع ملاحظات*"

    def build(self, runner, fallback, role_map=None, **cfg):
        r = self.responder(runner, **({"roles": role_map} if role_map else {}), **cfg)
        r.dc_fallback = fallback
        return r

    def test_still_english_after_the_retry_uses_the_service_text(self):
        calls = []
        runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out("Still English, sorry.")))
        r = self.build(runner, lambda q, key: calls.append((q, key)) or self.AR_TEXT)
        ans = r.answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(self.AR_TEXT)))
        self.assertEqual(len(runner.calls), 2)                                   # still one retry at most
        self.assertEqual(calls[0][0], AR_Q)
        hist = r.history.load(OWNER)
        self.assertEqual([h.get("assistant") or h.get("reply") for h in hist][-1:], [card(self.AR_TEXT)])

    def test_a_failed_retry_uses_the_service_text(self):
        runner = SeqRunner((0, stream_out(self.EN_DC)), None)                       # the retry times out
        ans = self.build(runner, lambda q, key: self.AR_TEXT).answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(self.AR_TEXT)))

    def test_no_time_for_a_retry_still_uses_the_service_text(self):
        calls = []

        def run(cmd, env, timeout, stdin_text=None):
            calls.append(timeout)
            self.clock.t += 85
            return (0, stream_out(self.EN_DC))
        ans = self.build(run, lambda q, key: self.AR_TEXT, claude_timeout_s=90).answer(OWNER, AR_Q)
        self.assertEqual((ans.status, ans.reply, len(calls)), ("ok", card(self.AR_TEXT), 1))

    def test_a_good_retry_needs_no_fallback(self):
        from tests.zevbot.test_reply_language_and_bare_yes import AR_REPLY
        called = []
        runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out(AR_REPLY)))
        ans = self.build(runner, lambda q, key: called.append(1) or self.AR_TEXT).answer(OWNER, AR_Q)
        self.assertEqual(ans.reply, card(AR_REPLY))
        self.assertEqual(called, [])

    def test_not_a_document_control_answer_keeps_the_first_reply(self):
        runner = SeqRunner((0, stream_out("Sure, I can help with that.")), (0, stream_out("Still English.")))
        ans = self.build(runner, lambda q, key: self.AR_TEXT).answer(OWNER, AR_Q)    # no reference in the reply
        self.assertEqual(ans.reply, card("Sure, I can help with that."))

    def test_a_role_without_dc_rights_keeps_the_first_reply(self):
        runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out("Still English.")))
        ans = self.build(runner, lambda q, key: self.AR_TEXT, role_map={SECOND: "director"}).answer(SECOND, AR_Q)
        self.assertEqual((ans.status, ans.reply), ("ok", card(self.EN_DC)))

    def test_a_bad_fallback_keeps_the_first_reply(self):
        for bad in (lambda q, k: None, lambda q, k: "English text again, with SD-GEO-0001", lambda q, k: "",
                    lambda q, k: (_ for _ in ()).throw(RuntimeError("boom"))):
            runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out("Still English.")))
            ans = self.build(runner, bad).answer(OWNER, AR_Q)
            self.assertEqual((ans.status, ans.reply), ("ok", card(self.EN_DC)))

    def test_the_fallback_text_is_capped_and_masked(self):
        long_text = "نعم " * 600 + "\n*ZZ-TEST-SD-GEO-AA-BB-0001: معتمد*"
        runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out("Still English.")))
        ans = self.build(runner, lambda q, key: long_text).answer(OWNER, AR_Q)
        self.assertLessEqual(len(ans.reply), 1000)

    def test_the_default_fallback_asks_the_real_dc_service(self):
        from tests.fixtures.dc_synthetic import FRESH_SYNC, make_gmail_index
        wb = make_workbook(self.tmp / "fb_master.xlsx")
        gi = make_gmail_index(self.tmp / "fb_gmail.sqlite", FRESH_SYNC)
        paths = {"master_logs": str(wb), "gmail_index": str(gi), "dc_discrepancies": str(self.tmp / "fb_disc.sqlite")}
        runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out("Still English.")))
        r = self.responder(runner, paths=paths)                                  # no injected fallback: the default one
        ans = r.answer(OWNER, AR_Q)
        self.assertEqual(ans.status, "ok")
        self.assertIsNone(reply_language_mismatch(AR_Q, ans.reply))
        self.assertIn("ZZ-TEST-SD-GEO-AA-BB-0001", ans.reply)                    # the DC service's answer, in Arabic

    def test_the_fallback_must_be_about_the_same_items(self):
        other = "\u0646\u0639\u0645\u060c \u0645\u0639\u062a\u0645\u062f.\n*ZZ-TEST-MAT-ZLA-AA-BB-0007: \u0645\u0639\u062a\u0645\u062f*"
        runner = SeqRunner((0, stream_out(self.EN_DC)), (0, stream_out("Still English.")))
        ans = self.build(runner, lambda q, key: other).answer(OWNER, AR_Q)         # MAT-ZLA-0007, not SD-GEO-0001
        self.assertEqual((ans.status, ans.reply), ("ok", card(self.EN_DC)))

    def test_the_default_fallback_never_uses_not_found(self):
        from tests.fixtures.dc_synthetic import FRESH_SYNC, make_gmail_index
        wb = make_workbook(self.tmp / "fb2_master.xlsx")
        gi = make_gmail_index(self.tmp / "fb2_gmail.sqlite", FRESH_SYNC)
        paths = {"master_logs": str(wb), "gmail_index": str(gi), "dc_discrepancies": str(self.tmp / "fb2_disc.sqlite")}
        q = "\u0647\u0644 \u062a\u0645 \u062a\u0642\u062f\u064a\u0645 \u0627\u0644\u0632\u062c\u0627\u062c\u061f"   # glass: nothing logged
        runner = SeqRunner((0, stream_out("Glass: *SD-GEO-0001* is not it, sorry.")), (0, stream_out("Still English.")))
        r = self.responder(runner, paths=paths)
        ans = r.answer(OWNER, q)
        self.assertEqual(ans.reply, card("Glass: *SD-GEO-0001* is not it, sorry."))   # the not_found text never replaces it

    def test_english_questions_never_use_it(self):
        called = []
        runner = SeqRunner((0, stream_out("نعم، تم التقديم. *HVP-TEST-SD-0001* معتمد")))
        self.build(runner, lambda q, key: called.append(1) or "x").answer(OWNER, "is quillcell submitted?")
        self.assertEqual(called, [])


class TestArabicText(unittest.TestCase):
    def test_card_lines(self):
        en = ("*Quillcell: approved as noted* \U0001F7E1\n• *Ref:* ZZ-TEST-SD-GEO-AA-BB-0001 (Rev 1)\n"
              "• *Title:* Quillcell slope protection (was: Quill cell slope)\n• *Submitted:* 12 Oct 2026 (email 11 Oct, 5:42 PM)\n"
              "• *Returned:* Not yet\n• *Status:* Approved as noted\n• *Earlier:* Rev 0 revise & resubmit\n"
              "• *Source:* MASTER LOGS and email (checked 13 Nov 2026)\nMail checked up to 12 Nov 21:20")
        ar = AT.translate(en).split("\n")
        self.assertEqual(ar[0], "*Quillcell: معتمد مع ملاحظات* \U0001F7E1")
        self.assertEqual(ar[1], "• *المرجع:* ZZ-TEST-SD-GEO-AA-BB-0001 (مراجعة 1)")
        self.assertEqual(ar[2], "• *العنوان:* Quillcell slope protection (سابقاً: Quill cell slope)")
        self.assertEqual(ar[3], "• *التقديم:* 12 Oct 2026 (بريد 11 Oct, 5:42 PM)")
        self.assertEqual(ar[4], "• *الإرجاع:* لم يعد بعد")
        self.assertEqual(ar[5], "• *الحالة:* معتمد مع ملاحظات")
        self.assertEqual(ar[6], "• *سابقاً:* مراجعة 0 مطلوب تعديل وإعادة تقديم")
        self.assertEqual(ar[7], "• *المصدر:* MASTER LOGS والبريد (تم الفحص 13 Nov 2026)")
        self.assertEqual(ar[8], "آخر فحص للبريد حتى 12 Nov 21:20")

    def test_list_lines_keep_keys_titles_and_dates(self):
        en = ("*7 items match 'Quillcell'.* Newest 5:\n"
              "*MAT-LAN-0042* HDPE Quillcell (Danube) — Rev 02 returned 12 Nov, revise & resubmit\n"
              "*MS-LAN-0023* Installation of Submitted Works — submitted 30 Oct, under review\n"
              "*SD-LAN-0001* Layout — withdrawn 3 Nov\n*NCR-HSE-0006* Pending — Open, response submitted 5 Nov\n"
              "MASTER LOGS not updated yet for MAT-LAN-0042 Rev 02 (from email).\nSend a reference for full details.")
        ar = AT.translate(en).split("\n")
        self.assertEqual(ar[0], "*7 بنداً مطابقاً لـ 'Quillcell'.* الأحدث 5:")
        self.assertEqual(ar[1], "*MAT-LAN-0042* HDPE Quillcell (Danube) — مراجعة 02 عاد 12 Nov، مطلوب تعديل وإعادة تقديم")
        self.assertEqual(ar[2], "*MS-LAN-0023* Installation of Submitted Works — تم التقديم 30 Oct، قيد المراجعة")  # title intact
        self.assertEqual(ar[3], "*SD-LAN-0001* Layout — مسحوب 3 Nov")
        self.assertEqual(ar[4], "*NCR-HSE-0006* Pending — مفتوح، تم تقديم الرد 5 Nov")
        self.assertEqual(ar[5], "لم يُحدَّث MASTER LOGS بعد لـ MAT-LAN-0042 مراجعة 02 (من البريد).")
        self.assertEqual(ar[6], "أرسل رقم المرجع للتفاصيل.")

    def test_a_title_with_a_dash_keeps_its_dash_and_the_state_is_translated(self):
        line = "*MAT-LAN-0042* HDPE Quillcell — Roll Type (Danube) — Rev 02 returned 12 Nov, revise & resubmit"
        self.assertEqual(AT.translate(line), "*MAT-LAN-0042* HDPE Quillcell — Roll Type (Danube) — "
                                             "مراجعة 02 عاد 12 Nov، "
                                             "مطلوب تعديل وإعادة تقديم")

    def test_not_found_ambiguous_and_refusals(self):
        self.assertEqual(AT.translate("Nothing found for 'X' in the Document Control logs.\nClosest titles:\n"
                                      "• SD-GEO-0001 Quillcell slope\nMail checked up to 9 Nov 10:00 (قبل 20 ساعة)"),
                         "لم أجد 'X' في سجلات مراقبة الوثائق.\nأقرب العناوين:\n• SD-GEO-0001 Quillcell slope\n"
                         "آخر فحص للبريد حتى 9 Nov 10:00 (قبل 20 ساعة)")
        self.assertEqual(AT.translate(D.AMBIGUOUS),
                         "❓ *أي وثيقة تقصد؟*\n\n_أرسل كلمة من العنوان (مثل quillcell) أو رقم المرجع._")
        self.assertEqual(AT.translate(D.rev_question("SD-GEO-0001", ["Rev 0", "Rev 1"])),
                         "❓ *أي مراجعة تقصد؟*\n📄 *المرجع:* SD-GEO-0001\n📌 *المراجعات:* مراجعة 0، مراجعة 1\n\n"
                         "_أرسل رقم المرجع مع المراجعة المطلوبة._")
        self.assertTrue(AT.has_arabic(AT.translate(D.REFUSED)))
        self.assertEqual(AT.translate("Email mentions it, but it is not in MASTER LOGS."),
                         "البريد يذكره لكنه غير موجود في MASTER LOGS.")

    def test_arabic_lines_and_unknown_lines_are_left_alone(self):
        verdict = "نعم، تم التقديم 3 Nov وما زال قيد المراجعة."
        self.assertEqual(AT.translate(verdict), verdict)
        self.assertEqual(AT.translate("Something new we never wrote"), "Something new we never wrote")
        self.assertEqual(AT.translate(""), "")

    def test_update_block(self):
        en = ("*Quillcell: latest update*\n*ZZ-TEST-SD-GEO-AA-BB-0001 Rev 1* · Quillcell slope\n"
              "• Latest: Not approved on 24 Oct 2026 (email from KESTREL, 4:30 PM)\n• MASTER LOGS: not returned yet\n"
              "MASTER LOGS has not logged this return. Email shows KESTREL returned it on 24 Oct 2026: Not approved.")
        ar = AT.translate(en).split("\n")
        self.assertEqual(ar[0], "*Quillcell: آخر تحديث*")
        self.assertEqual(ar[1], "*ZZ-TEST-SD-GEO-AA-BB-0001 مراجعة 1* · Quillcell slope")
        self.assertEqual(ar[2], "• الأحدث: غير معتمد في 24 Oct 2026 (بريد من KESTREL، 4:30 PM)")
        self.assertEqual(ar[3], "• MASTER LOGS: لم يعد بعد")
        self.assertEqual(ar[4], "MASTER LOGS لم يسجل هذا الإرجاع. البريد يُظهر أن KESTREL أعاده في 24 Oct 2026: غير معتمد.")


class TestArabicService(DCCase):
    def test_an_arabic_question_gets_an_arabic_display(self):
        res = self.ask("هل تم تقديم الكويلسل؟")
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["lang"], "ar")
        self.assertIn("ZZ-TEST-SD-GEO-AA-BB-0001", res["display"])               # the reference stays Latin
        self.assertGreaterEqual(AT.arabic_share(res["display"]), 0.3)
        self.assertIsNone(reply_language_mismatch("هل تم تقديم الكويلسل؟", res["display"]))   # the responder's own check
        self.assertIn("*Submitted:* 12 Oct 2026", self.svc.last_display_en)      # the English text is kept
        self.assertNotIn("display_en", res)                                       # ... but is not in the result
        self.assertIn("📅 *التقديم:* 12 Oct 2026", res["display"])

    def test_english_questions_are_unchanged(self):
        res = self.ask("is quillcell submitted?")
        self.assertNotIn("lang", res)
        self.assertIsNone(self.svc.last_display_en)
        self.assertIsNotNone(reply_language_mismatch("هل تم تقديم الكويلسل؟", res["display"]))   # English for Arabic: mismatch

    def test_one_stray_arabic_letter_is_not_an_arabic_question(self):
        from zevbot.dc import answers as A
        self.assertEqual(A.text_lang("is quillcell submitted? ك"), "en")
        self.assertEqual(A.text_lang("حالة وش صار SD-GEO-0001"), "ar")   # refs are not English words
        self.assertEqual(A.text_lang("status of SD-GEO-0001 شو صار"), "en")        # English words win
        self.assertEqual(A.text_lang("هل تم تقديم quillcell"), "ar")
        res = self.ask("is quillcell submitted? ك", "stray")
        self.assertNotIn("lang", res)
        self.assertEqual(res["display"].splitlines()[0].split("*")[1][:3], "Yes")

    def test_not_found_and_ambiguous_are_arabic_too(self):
        hit = self.ask("هل تم تقديم الخرسانة؟")                                   # concrete: "Concrete pour sequence"
        self.assertEqual(hit["status"], "found")
        self.assertIn("ZZ-TEST-MS-STR-AA-BB-0004", hit["display"])
        nf = self.ask("هل تم تقديم الزجاج؟", "glass")                              # glass: in the data file, no such title
        self.assertEqual(nf["status"], "not_found")
        self.assertTrue(AT.has_arabic(nf["display"]))
        amb = self.ask("ايش صار على شيئ غريب", "fresh")
        self.assertEqual(amb["status"], "ambiguous")
        self.assertTrue(AT.has_arabic(amb["display"]))
        self.assertGreaterEqual(AT.arabic_share(amb["display"]), 0.5)

    def test_owner_entries_from_config_work(self):
        svc = self.service(dc={"arabic_topics": {"حفرة": "quillcell"}})
        self.assertEqual(svc.lookup("هل تم تقديم الحفرة؟", "admin", "c1")["status"], "found")
        self.assertEqual(self.ask("هل تم تقديم الحفرة؟", "c2")["status"], "ambiguous")


class TestFollowUpNeverCarriesOver(DCCase):
    """Fable re-review: after a quillcell answer, an Arabic question about something else (a known word, an unknown word,
    a negated question) was answered with the quillcell card and its verdict."""

    @staticmethod
    def verdict(res):
        import re
        lines = res["display"].splitlines()
        first = re.sub(r"^\S{1,4} \*(.*)\*$", r"", lines[0])                # a single answer: the heading is the verdict
        if lines[1].startswith("💬 *"):                                  # a list: the Answer row under the heading
            first = re.sub(r"^\S{1,4} \*[^*]+:\* ", "", lines[1])
        return first if re.match(r"^(Yes|No[:,]|Not (yet|sure)|Mixed|Submitted|\u0646\u0639\u0645|\u0644\u0627[\u060c:]|"
                                 r"\u0644\u064a\u0633 \u0628\u0639\u062f|\u0644\u0633\u062a)", first) else None

    def first_quillcell(self, sender):
        res = self.ask("\u0647\u0644 \u062a\u0645 \u062a\u0642\u062f\u064a\u0645 \u0627\u0644\u0643\u0648\u064a\u0644\u0633\u0644\u061f", sender)
        self.assertEqual(res["status"], "found")
        self.assertIn("SD-GEO", res["display"])

    def test_negated_question_about_another_topic(self):
        self.first_quillcell("n1")
        res = self.ask("\u0647\u0644 \u0644\u0645 \u064a\u062a\u0645 \u0627\u0639\u062a\u0645\u0627\u062f "
                       "\u0627\u0644\u0623\u0628\u0648\u0627\u0628\u061f", "n1")      # were the doors not approved?
        self.assertNotIn("SD-GEO", res["display"])                                # never the previous item
        self.assertIsNone(self.verdict(res), res["display"])
        self.assertIn(res["status"], ("not_found", "ambiguous"))                   # no doors in the synthetic log

    def test_unknown_word_asks_instead_of_reusing_the_last_item(self):
        self.first_quillcell("u1")
        res = self.ask("\u0647\u0644 \u062a\u0645 \u0627\u0639\u062a\u0645\u0627\u062f "
                       "\u0627\u0644\u0643\u0631\u0627\u0633\u064a\u061f", "u1")      # chairs: not in the word list
        self.assertEqual(res["status"], "ambiguous")
        self.assertNotIn("SD-GEO", res["display"])

    def test_a_real_follow_up_still_works(self):
        self.first_quillcell("r1")
        res = self.ask("\u0647\u0644 \u062a\u0645 \u0627\u0639\u062a\u0645\u0627\u062f\u0647\u061f", "r1")  # was it approved?
        self.assertEqual(res["status"], "found")
        self.assertIn("SD-GEO", res["display"])
        en = self.ask("is quillcell submitted?", "r2")
        self.assertEqual(self.ask("is it approved?", "r2")["status"], "found")

    def test_negated_questions_get_the_plain_fact(self):
        from zevbot.dc import answers as A
        for q in ("isn't quillcell approved?", "is quillcell not approved?", "wasn't it returned?",
                  "is there no approval for quillcell?",
                  "\u0647\u0644 \u0644\u0645 \u064a\u062a\u0645 \u0627\u0639\u062a\u0645\u0627\u062f \u0627\u0644\u0643\u0648\u064a\u0644\u0633\u0644\u061f"):
            self.assertTrue(A.is_negated(q), q)
        self.assertFalse(A.is_negated("is quillcell rejected?"))                   # "rejected" is not a negation
        self.assertFalse(A.is_negated("is quillcell approved?"))
        for q, sender in (("isn't quillcell approved?", "neg1"), ("is there no approval for quillcell?", "neg2")):
            res = self.ask(q, sender)
            self.assertEqual(res["status"], "found")
            self.assertEqual(res["display"].splitlines()[0], "🟡 *Approved as noted 20 Oct*")   # the fact, not "Yes, ..."
        ar = self.ask("\u0647\u0644 \u0644\u0645 \u064a\u062a\u0645 \u0627\u0639\u062a\u0645\u0627\u062f "
                      "\u0627\u0644\u0643\u0648\u064a\u0644\u0633\u0644\u061f", "neg3")
        self.assertEqual(ar["display"].splitlines()[0], "🟡 *\u0645\u0639\u062a\u0645\u062f \u0645\u0639 "
                                                        "\u0645\u0644\u0627\u062d\u0638\u0627\u062a 20 Oct*")

    def test_plain_fact_strips_only_the_polarity(self):
        from zevbot.dc import answers as A
        for yes_no, fact in (("Yes, submitted 3 Nov, still under review.", "Submitted 3 Nov, still under review."),
                             ("No, revise & resubmit (12 Nov).", "Revise & resubmit (12 Nov)."),
                             ("Not yet, still under review (submitted 3 Nov).", "Still under review (submitted 3 Nov)."),
                             ("Not yet: submitted 3 Nov, not returned.", "Submitted 3 Nov, not returned."),
                             ("No: none of the 3 is approved (3 withdrawn or cancelled).",
                              "None of the 3 is approved (3 withdrawn or cancelled)."),
                             ("Mixed: 1 of 4 approved (1 as noted).", "1 of 4 approved (1 as noted)."),
                             ("Yes, all 2 are approved.", "All 2 are approved."),
                             ("Yes for 2 of 3 (1 under review); 1 have no submission date logged.",
                              "Submitted: 2 of 3 (1 under review); 1 have no submission date logged."),
                             ("Not sure: nothing is logged for it yet (the log may be behind).",
                              "Not sure: nothing is logged for it yet (the log may be behind).")):
            self.assertEqual(A.plain_fact(yes_no), fact, yes_no)
        self.assertEqual(A.plain_fact("\u0646\u0639\u0645\u060c \u0645\u0639\u062a\u0645\u062f 20 Oct.", "ar"),
                         "\u0645\u0639\u062a\u0645\u062f 20 Oct.")
        self.assertEqual(A.plain_fact("\u0644\u0627\u060c \u063a\u064a\u0631 \u0645\u0639\u062a\u0645\u062f (20 Oct).", "ar"),
                         "\u063a\u064a\u0631 \u0645\u0639\u062a\u0645\u062f (20 Oct).")


class TestTimelineNeverCarriesOver(DCCase):
    """Fable round 3: dc_timeline had its own follow-up recall with no guard for a new or unknown topic."""

    def setUp(self):
        super().setUp()
        res = self.ask("\u0647\u0644 \u062a\u0645 \u062a\u0642\u062f\u064a\u0645 \u0627\u0644\u0643\u0648\u064a\u0644\u0633\u0644\u061f", "t1")
        self.assertEqual(res["status"], "found")

    def tl(self, q):
        return self.svc.timeline(q, "admin", "t1")

    def test_history_of_the_doors(self):
        res = self.tl("\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u0623\u0628\u0648\u0627\u0628")   # history of the doors
        self.assertNotIn("Quillcell", res["display"])
        self.assertNotIn("SD-GEO", res["display"])
        self.assertIn(res["status"], ("not_found", "ambiguous"))                  # no doors in the synthetic log

    def test_history_and_timeline_of_an_unknown_word(self):
        for q in ("\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u0643\u0631\u0627\u0633\u064a",
                  "\u0627\u0644\u062c\u062f\u0648\u0644 \u0627\u0644\u0632\u0645\u0646\u064a \u0644\u0644\u0643\u0631\u0627\u0633\u064a"):
            res = self.tl(q)
            self.assertEqual(res["status"], "ambiguous", q)
            self.assertNotIn("Quillcell", res["display"], q)

    def test_a_real_timeline_follow_up_still_works(self):
        res = self.tl("\u062a\u0627\u0631\u064a\u062e\u0647")                                   # its history
        self.assertEqual(res["status"], "found")
        self.assertIn("Quillcell", res["display"])
        res = self.tl("\u0627\u0644\u062c\u062f\u0648\u0644 \u0627\u0644\u0632\u0645\u0646\u064a")   # the timeline
        self.assertEqual(res["status"], "found")

    def test_the_words_are_fillers(self):
        self.assertEqual(AR.unknown_words("\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u0623\u0628\u0648\u0627\u0628"), [])
        self.assertEqual(AR.unknown_words("\u0627\u0644\u062c\u062f\u0648\u0644 \u0627\u0644\u0632\u0645\u0646\u064a"), [])
        self.assertEqual(AR.unknown_words("\u0627\u0644\u062c\u062f\u0648\u0644"), ["\u0627\u0644\u062c\u062f\u0648\u0644"])  # alone: not a filler


class TestPrefixAndRanking(DCCase):
    def setUp(self):
        super().setUp()
        rows = [("ZZ-TEST-MAT-ZBL-AA-BB-0001", "0", "Block Pavers Grey", DT(2026, 9, 1), DT(2026, 9, 10), "B"),
                ("ZZ-TEST-MAT-ZBL-AA-BB-0002", "0", "Blockwork Mortar Mix", DT(2026, 10, 20), "", "UR"),
                ("ZZ-TEST-MAT-ZBL-AA-BB-0003", "0", "Block Edging Units", DT(2026, 8, 1), DT(2026, 8, 9), "A"),
                ("ZZ-TEST-MAT-ZBL-AA-BB-0004", "0", "Blocks Retaining Wall", DT(2026, 10, 25), "", "UR")]
        make_workbook(self.wb, rows=rows)
        self.svc = self.service()

    def test_a_five_letter_word_finds_the_longer_word(self):
        res = self.ask("block status")
        self.assertEqual(res["status"], "multiple")
        for key in ("MAT-ZBL-0001", "MAT-ZBL-0002", "MAT-ZBL-0003", "MAT-ZBL-0004"):
            self.assertIn(key, res["display"])                                   # blockwork is found by "block"

    def test_direct_hits_rank_above_prefix_only_hits_even_when_older(self):
        res = self.ask("block status")
        lines = [ln for ln in res["display"].splitlines() if ln.startswith("• *MAT-ZBL-")]
        order = [ln.split("*")[1].rstrip(":") for ln in lines]
        self.assertLess(order.index("MAT-ZBL-0001"), order.index("MAT-ZBL-0002"))   # Block (old) before Blockwork (new)
        self.assertLess(order.index("MAT-ZBL-0003"), order.index("MAT-ZBL-0002"))

    def test_four_letter_words_stay_exact_and_a_lone_prefix_hit_is_a_suggestion(self):
        idx = TitleIndex([("MAT-ZZZ-0001", "Blockwork Mortar", "MAT"), ("MAT-ZZZ-0002", "Plant Pots", "MAT"),
                          ("MAT-ZZZ-0003", "Planter Boxes", "MAT")])
        self.assertEqual(idx.match("plan")[0], [])                              # 4 letters: no prefix match
        self.assertEqual(idx.match("block")[0], [])                             # one prefix-only title: a suggestion
        self.assertEqual(idx.match("block")[1][0][0], "MAT-ZZZ-0001")
        hits = idx.match("plant")[0]
        self.assertEqual(hits, ["MAT-ZZZ-0002", "MAT-ZZZ-0003"])                 # "Plant Pots" is direct, listed first
        self.assertEqual(idx.last_prefix_only, {"MAT-ZZZ-0003"})                 # Planter is reached by prefix only


class TestPrefixOnlyHits(DCCase):
    """Fable review: a prefix-only hit is never an answer and never part of a verdict."""

    @staticmethod
    def verdict(res):
        """The verdict of an answer, or None (an answer that starts with 'Nothing found' has none)."""
        import re
        lines = res["display"].splitlines()
        first = re.sub(r"^\S{1,4} \*(.*)\*$", r"", lines[0])
        if lines[1].startswith("💬 *"):
            first = re.sub(r"^\S{1,4} \*[^*]+:\* ", "", lines[1])
        return first if re.match(r"^(Yes|No[:,]|Not (yet|sure)|Mixed|Submitted)", first) else None

    def rows(self, spec):
        make_workbook(self.wb, rows=[(f"ZZ-TEST-MAT-ZPF-AA-BB-{i:04d}", "0", title, DT(2026, 10, 1), DT(2026, 10, 9), st)
                                     for i, (title, st) in enumerate(spec, 1)])
        self.svc = self.service()

    def test_no_direct_hit_gives_suggestions_only_even_with_several_titles(self):
        idx = TitleIndex([("MAT-ZZZ-0001", "Planter Boxes", "MAT"), ("MAT-ZZZ-0002", "Planting Soil Mix", "MAT")])
        idx2 = TitleIndex([("MAT-ZZZ-0001", "Signage Panels", "MAT"), ("MAT-ZZZ-0002", "Signal Cable", "MAT")])
        hits, close, _ = idx2.match("signa")
        self.assertEqual(hits, [])                                                # two prefix-only titles: no answer
        self.assertEqual(sorted(k for k, _ in close), ["MAT-ZZZ-0001", "MAT-ZZZ-0002"])

    def test_service_says_nothing_found_with_closest_titles(self):
        self.rows([("Signage Panels", "B"), ("Signal Cable", "B")])
        res = self.ask("is signa approved?")
        self.assertNotEqual(res["status"], "found")
        self.assertIsNone(self.verdict(res))
        self.assertIn("Closest titles", res["display"])
        self.assertIn("Signage", res["display"])

    def test_a_verdict_never_counts_prefix_only_keys(self):
        self.rows([("Planter Boxes", "B"), ("Planting Soil", "B"), ("Plant Pots", "C")])   # direct: Planting (stem), Plant
        res = self.ask("is the plant approved?")
        self.assertEqual(res["status"], "multiple")
        self.assertIn("MAT-ZPF-0001", res["display"])                             # Planter is still listed ...
        self.assertIsNone(self.verdict(res), res["display"].splitlines()[0])      # a verdict over 2 of 3 lines: none
        self.rows([("Planter Boxes", "B"), ("Planter Soil", "B")])
        res = self.ask("is the plant approved?")
        self.assertIsNone(self.verdict(res), res["display"].splitlines()[0])
        self.assertIn("Closest titles", res["display"])

    def test_fable_repro_planter_revise_and_plant_pots_approved(self):
        self.rows([("Planter Boxes", "C"), ("Plant Pots", "B")])                  # Planter: prefix-only, revise
        res = self.ask("is the plant approved?")
        self.assertEqual(res["status"], "multiple")
        self.assertIsNone(self.verdict(res), res["display"].splitlines()[0])      # never "Yes" above a revise line
        self.assertIn("Planter Boxes", res["display"])

    def test_fable_repro_planter_and_planting_soil(self):
        self.rows([("Planter Boxes", "B"), ("Planting Soil", "B")])
        res = self.ask("is the plant approved?")
        self.assertIsNone(self.verdict(res), res["display"].splitlines()[0])

    def test_a_list_of_direct_hits_still_gets_its_verdict(self):
        self.rows([("Plant Pots", "B"), ("Plant Trays", "A")])
        res = self.ask("is the plant approved?")
        self.assertEqual(self.verdict(res), "Yes, all 2 are approved (1 as noted).")

    def test_the_old_word_start_fallback_gives_no_verdict_either(self):
        self.rows([("Signage Panels", "B"), ("Signal Cable", "B"), ("Signalling Poles", "B")])
        res = self.ask("is sig approved?")                                        # 3 letters: the old word-start fallback
        self.assertIsNone(self.verdict(res), res["display"].splitlines()[0])
        self.assertIn("Closest titles", res["display"])


class TestSupplierBracket(unittest.TestCase):
    def test_split_supplier(self):
        for title, base, sup in (
                ("Steel Doors & Frames - M/s Task FZC", "Steel Doors & Frames", "Task"),
                ("Pre-Qualification for supply of HDPE Quillcell by M/s.Danube Building Materials FZCO",
                 "Pre-Qualification for supply of HDPE Quillcell", "Danube"),
                ("Material Submittal for Sanitaryware by Ms Prime Tech. Trading Est. LLC",
                 "Material Submittal for Sanitaryware", "Prime Tech"),
                ("Light Fittings Supply by M/s Al Madam Aluminium LLC", "Light Fittings Supply", "Al Madam Aluminium"),
                ("Method Statement for MS work", "Method Statement for MS work", ""),
                ("Steel Doors", "Steel Doors", "")):
            self.assertEqual(D.split_supplier(title), (base, sup), title)

    def test_the_bracket_is_kept_only_when_it_fits(self):
        t = "Material Submittal of Supply of HDPE Quillcell - M/s Danube Building Materials FZCO"
        self.assertEqual(D.short_title(t, 38), "HDPE Quillcell (Danube)")
        self.assertEqual(D.short_title(t, 14), "HDPE Quillcell")                    # too narrow for the bracket: dropped
        long_t = "Material Submittal of Supply of Hard Landscape Paving Blocks and Edging Units Grey - M/s Danube FZCO"
        out = D.short_title(long_t, 38)
        self.assertNotIn("(", out)                                             # does not fit: no bracket, clipped as before
        self.assertLessEqual(len(out), 38)


class TestWasTitle(DCCase):
    def setUp(self):
        super().setUp()
        rows = [("ZZ-TEST-MAT-ZRN-AA-BB-0001", "0", "Geomesh Edging Units", DT(2026, 9, 1), DT(2026, 9, 10), "C"),
                ("", "1", "Kerb Restraint System", DT(2026, 10, 12), DT(2026, 10, 20), "B"),
                ("ZZ-TEST-MAT-ZRN-AA-BB-0002", "0", "Geomesh Slope Mat", DT(2026, 10, 1), "", "UR")]
        make_workbook(self.wb, rows=rows)
        self.svc = self.service()

    def test_list_line_names_the_old_title(self):
        res = self.ask("geomesh status")
        self.assertEqual(res["status"], "multiple")
        lines = {k: DLIST.list_item(res["display"], k) for k in ("MAT-ZRN-0001", "MAT-ZRN-0002")}
        self.assertIn("Kerb Restraint System (was: Geomesh Edging Units)", lines["MAT-ZRN-0001"])
        self.assertNotIn("was:", lines["MAT-ZRN-0002"])                          # matched by its current title

    def test_card_names_the_old_title(self):
        res = self.ask("geomesh edging")
        self.assertEqual(res["status"], "found")
        self.assertIn("*Title:* Kerb Restraint System (was: Geomesh Edging Units)", res["display"])

    def test_no_was_when_the_current_title_matches_or_for_a_reference(self):
        self.assertNotIn("was:", self.ask("kerb restraint")["display"])
        self.assertNotIn("was:", self.ask("MAT-ZRN-0001")["display"])

    def test_arabic_card_keeps_the_old_title(self):
        make_workbook(self.wb, rows=[("ZZ-TEST-MAT-ZRN-AA-BB-0001", "0", "Geomesh Edging Units", DT(2026, 9, 1),
                                      DT(2026, 9, 10), "C"), ("", "1", "Kerb Restraint System", DT(2026, 10, 12),
                                                              DT(2026, 10, 20), "B")])
        svc = self.service(dc={"arabic_topics": {"جيوميش": "geomesh"}})
        res = svc.lookup("هل تم تقديم الجيوميش؟", "admin", "w1")
        self.assertIn("(سابقاً: Geomesh Edging Units)", res["display"])


if __name__ == "__main__":
    unittest.main()
