"""One card system for every Document Control message (owner, 19 Nov: "proper heading, bold heading, one or two emojis,
structured neatly, organized properly, professional and standard, not messy, not a whole paragraph").

Every DC card builder runs through the house-style checker (zevbot/housestyle.py problems(strict=True)), in English and in
Arabic: the bold heading with one or two emojis is the FIRST line, labelled rows, lists going down one item per line, whole
titles (never cut with the ellipsis mark), an italic footer, no line over 160 characters except a title, a modest
number of emojis. Synthetic data only (the suite's ZZ-TEST register); no phone number, no network.
"""
from __future__ import annotations

import datetime as _dt
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot import housestyle as HS
from zevbot.dc import answers as A
from zevbot.dc import arabic as AR
from zevbot.dc import display as D
from zevbot.dc import numbers as N
from zevbot.dc import submittal_ask as SA
from zevbot.dc.arabic_text import translate
from zevbot.dc.service import OUT_OF_SCOPE, DCService
from zevbot.dc.submittals import SubmittalTracker
from tests.zevbot import test_submittals as TS
from tests.fixtures.dc_synthetic import FRESH_SYNC, NOW, make_gmail_index, make_workbook

Dt = _dt.date
AR_LETTER = re.compile("[؀-ۿ]")
ENGLISH_LABEL = re.compile(r"\*(?:Ref|Title|Submitted|Returned|Withdrawn|Status|Earlier|Source|Note|Summary|Latest|Check|Answer|"
                           r"Types|Mail|Counted|Searched|Asked|Revisions|By type|Closest titles|Received by consultant):\*")
LONG_TITLE = ("Supply and installation of the lightweight quillcell slope protection system for the north embankment "
              "including infill, anchors and all temporary works")


def check(case: unittest.TestCase, text: str, what: str, ar: bool = False) -> None:
    case.assertEqual(HS.problems(text, strict=True), [], f"{what}\n{text}")
    case.assertEqual(len(re.findall(r"\n\n\n", text)), 0, f"{what}: two blank lines in a row\n{text}")
    if ar:
        case.assertRegex(text, AR_LETTER, f"{what}: not Arabic\n{text}")
        case.assertIsNone(ENGLISH_LABEL.search(text), f"{what}: an English label in the Arabic card\n{text}")


class StyleCase(TS.Case):
    """The suite's ZZ-TEST register plus one long-titled item and enough MAT items for a paged LIST."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-style-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "copies").mkdir()
        rows = list(TS.ROWS) + [TS.R("0300", "0", LONG_TITLE, Dt(2026, 10, 1), Dt(2026, 10, 20), "B", disc="ZGE", typ="SD")]
        rows += [TS.R(f"{400 + i:04d}", "0", f"Planting bed number {i}", Dt(2026, 10, 1), "", "UR", disc="ZPL")
                 for i in range(1, 46)]
        self.wb = make_workbook(self.tmp / "master_logs.xlsx", rows)
        self.gi = make_gmail_index(self.tmp / "gmail_index.sqlite", self.sync, TS.MAILS)
        self.svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gi),
                                        "dc_discrepancies": str(self.tmp / "state" / "discrepancies.sqlite")},
                              "dc": {}}, clock=lambda: NOW, tmp_dir=str(self.tmp / "copies"),
                             state_dir=self.tmp / "state" / "sessions")
        self.tr = SubmittalTracker(self.svc)

    def ask(self, q: str, sender: str = "style") -> str:
        return self.svc.lookup(q, "admin", sender)["display"]


class TestEveryCardIsHouseStyle(StyleCase):
    def lookups(self) -> dict[str, str]:
        out = {}
        for q in ("status of MAT-ZLA-0201", "status of SD-ZLA-0203", "status of MAT-ZLA-0206", "status of MAT-ZLA-0213",
                  "status of SD-ZLA-0216", "status of SD-ZGE-0300", "is MAT-ZLA-0201 approved?",
                  "is SD-ZLA-0300 approved?", "any update on MAT-ZLA-0204", "any update on planting bed",
                  "planting bed", "irrigation", "material submittals under review", "how many material submittals",
                  "how many shop drawings approved", "zzzzqq", "how about the zebra",
                  "status of MAT-ZLA-0201 rev 7", "approved shop drawings", "planting beds approved"):
            out[q] = self.ask(q, "s-" + str(len(out)))
        out["LIST"] = self.ask("LIST", "s-list")
        return out

    def test_every_lookup_answer_is_a_card_in_english(self):
        for q, text in self.lookups().items():
            check(self, text, q)

    def test_every_lookup_answer_is_a_card_in_arabic(self):
        for q, text in self.lookups().items():
            ar = translate(text)
            check(self, ar, "ar: " + q, ar=bool(AR_LETTER.search(ar)))

    def test_an_arabic_question_gets_an_arabic_card(self):
        for q in ("حالة MAT-ZLA-0201", "هل MAT-ZLA-0201 معتمد؟", "حالة SD-ZLA-0203"):
            res = self.svc.lookup(q, "admin", "s-ar")
            check(self, res["display"], q, ar=True)

    def test_the_fixed_messages(self):
        for name in ("REFUSED", "WRITE_REFUSAL", "UNAVAILABLE", "AMBIGUOUS", "NO_MORE"):
            text = getattr(D, name)
            check(self, text, name)
            check(self, translate(text), "ar " + name, ar=True)
        check(self, OUT_OF_SCOPE, "out of scope")
        check(self, AR.OUT_OF_SCOPE_AR, "out of scope ar", ar=True)

    def test_which_document_do_you_mean_has_a_heading_and_a_footer(self):
        text = D.AMBIGUOUS
        lines = text.split("\n")
        self.assertRegex(lines[0], r"^\S{1,4} \*[^*]+\*$")
        self.assertRegex(lines[-1], r"^_.+_$")

    def test_choose_and_rev_question_and_not_found(self):
        for text in (D.choose([("SD-ARC-0012", LONG_TITLE), ("MS-STR-0012", "Short")], 2),
                     D.choose([("SD-ARC-0012", "a"), ("MS-STR-0012", "b"), ("MAT-STR-0012", "c")], 7),
                     D.rev_question("MAT-ZLA-0201", ["Rev 00", "Rev 01"]),
                     D.not_found("pipe", [("MAT-ZLA-0201", LONG_TITLE)], {"fresh": True}, mailed=True),
                     D.not_found("pipe", [], {"fresh": False, "last_sync": None})):
            check(self, text, text.split("\n")[0])
            check(self, translate(text), "ar " + text.split("\n")[0], ar=True)

    def test_numbers_texts(self):
        for lang in ("en", "ar"):
            for text in (N.ask_text("12", "SD-ARC-0012", lang), N.ask_many_text(["12", "33"], "SD-ARC-0012", lang),
                         N.choices_text("12", [("SD-ARC-0012", LONG_TITLE), ("MS-STR-0012", "")], lang)):
                check(self, text, lang + " " + text.split("\n")[0], ar=lang == "ar")

    def test_timeline_card(self):
        for q in ("timeline of SD-ZLA-0203", "history of MAT-ZLA-0201"):
            res = self.svc.timeline(q, "admin", "s-tl")
            check(self, res["display"], q)
            check(self, translate(res["display"]), "ar " + q, ar=True)

    def test_counts_zero_and_list_in_both_languages(self):
        recs = [{"key": f"MAT-ZLA-{i:04d}", "ref_type": "MAT", "status_raw": "UR", "sent": "2026-10-01", "returned": "",
                 "title": "t", "code_pending": False} for i in range(1, 6)]
        recs += [{"key": "SD-ZLA-0001", "ref_type": "SD", "status_raw": "B", "sent": "2026-10-01",
                  "returned": "2026-10-10", "title": "t", "code_pending": False}]
        for lang in ("en", "ar"):
            for filters in ({"statuses": ("A", "B")}, {"statuses": ("UR",)}, {}, {"statuses": ("C", "D")}):
                f = {"ref_type": None, "discipline": None, "open_only": False, "submittals": False, "pending": False,
                     **filters}
                check(self, A.counts_text(recs, f, lang), f"counts {lang} {filters}", ar=lang == "ar")
                check(self, A.zero_text(f, lang), f"zero {lang} {filters}", ar=lang == "ar")
            check(self, A.zero_text({"statuses": ("A",)}, lang, "quillcell", 12), f"zero of {lang}", ar=lang == "ar")
            check(self, A.full_list_text(recs, lang=lang), f"list {lang}", ar=lang == "ar")


class TestSubmittalCards(StyleCase):
    def asks(self):
        today = NOW and _dt.date(2026, 11, 9)
        for q in ("what's pending with the consultant", "what is pending with the consultant over 30 days", "what came back this month",
                  "what came back today", "what was approved this month", "what was rejected this month",
                  "what was rejected this week", "overall status", "overall status of shop drawings",
                  "what was submitted this month", "what was submitted yesterday",
                  "ايش المعلق عند الاستشاري اكثر من 14 يوم", "ايش اللي رجع هذا الشهر", "الوضع العام"):
            ask = SA.parse(q, today)
            self.assertIsNotNone(ask, q)
            for full in (False, True):
                res = SA.answer(self.tr, ask, full)
                if res is not None:
                    yield f"{q} full={full}", ask.lang, res["text"]

    def test_pending_returns_overview_submissions_are_cards(self):
        n = 0
        for what, lang, text in self.asks():
            check(self, text, what, ar=lang == "ar")
            n += 1
        self.assertGreaterEqual(n, 20)

    def test_the_other_language_too(self):
        today = _dt.date(2026, 11, 9)
        for q in ("what's pending with the consultant", "what came back this month", "overall status",
                  "what was approved this month", "what was submitted this month"):
            ask = SA.parse(q, today)
            ar = SA.Ask.from_json({**ask.to_json(), "lang": "ar"}) if hasattr(ask, "to_json") else None
            if ar is None:
                continue
            res = SA.answer(self.tr, ar)
            check(self, res["text"], "ar " + q, ar=True)

    def test_titles_are_whole(self):
        res = self.tr.returns("admin", _dt.date(2026, 10, 1), _dt.date(2026, 11, 9), "returned")
        self.assertNotIn("…", res["display"])
        self.assertIn(D.clean_title(LONG_TITLE), res["display"])

    def test_lists_go_down(self):
        res = self.tr.pending("admin", 0, limit=None)
        for ln in res["display"].split("\n"):
            self.assertLessEqual(len(set(re.findall(r"\b[A-Z]{2,4}-[A-Z]{2,4}-\d{4}\b", ln))), 1, ln)


class TestListFamilies(StyleCase):
    def test_list_is_one_reference_per_line_and_paged_with_more(self):
        self.ask("planting beds", "p1")                      # 45 items: a topic list the LIST belongs to
        pages, seen = [], []
        text = self.ask("LIST", "p1")
        for _ in range(6):
            pages.append(text)
            seen += re.findall(r"^• (\S+)$", text, re.M)
            if "MORE" not in text.rsplit("\n", 1)[-1]:
                break
            text = self.ask("MORE", "p1")
        self.assertGreaterEqual(len(pages), 2, "a 45-item LIST is paged")
        for p in pages:
            check(self, p, "LIST page")
            for ln in p.split("\n"):
                self.assertLessEqual(len(re.findall(r"\b[A-Z]{2,4}-[A-Z]{2,4}-\d{4}\b", ln)), 1, ln)
            self.assertLessEqual(len(p), 1000)
        self.assertEqual(len(seen), len(set(seen)), "no key twice")
        self.assertGreaterEqual(len(seen), 45)
        self.assertIn("MORE", pages[0].rsplit("\n", 1)[-1])
        self.assertNotIn("MORE", pages[-1].rsplit("\n", 1)[-1])

    def test_counts_have_a_heading_emoji_and_an_italic_footer(self):
        text = self.ask("how many material submittals are under review")
        lines = text.split("\n")
        self.assertRegex(lines[0], r"^\S{1,4} \*[^*]+\*$")
        self.assertRegex(lines[-1], r"^_Reply LIST to see all \d+\._$")

    def test_a_topic_list_is_labelled_rows_and_whole_titles(self):
        text = self.ask("planting bed")
        check(self, text, "topic list")
        self.assertRegex(text.split("\n")[0], r"^\S{1,4} \*Planting bed — \d+ items\*$")
        self.assertIn("• *Status:* ", text)
        self.assertRegex(text.rsplit("\n", 1)[-1], r"^_Showing 1–\d+ of \d+\. Reply MORE")
        page2 = self.ask("MORE")
        check(self, page2, "topic MORE page")
        self.assertLessEqual(len(page2.split("\n", 1)[0]), 160)

    def test_the_status_card_heading_is_the_first_line(self):
        text = self.ask("is MAT-ZLA-0201 approved?")
        lines = text.split("\n")
        self.assertRegex(lines[0], r"^\S{1,4} \*[^*]+\*$")
        self.assertTrue(lines[0].split("*")[1].startswith(("Yes", "No", "Not")), lines[0])
        for ln in lines[1:]:
            self.assertFalse(ln.startswith("• "), "icon rows, not bullet rows: " + ln)
        for label in ("Ref", "Title", "Submitted", "Returned", "Status"):
            self.assertRegex(text, rf"(?m)^\S{{1,4}} \*{label}:\* ")
        self.assertRegex(lines[-1], r"^_Source: .+_$")

    def test_the_status_card_shows_the_whole_title(self):
        text = self.ask("status of SD-ZGE-0300")
        self.assertIn(D.clean_title(LONG_TITLE), text)
        self.assertNotIn("…", text)

    def test_few_emojis(self):
        for q in ("status of MAT-ZLA-0201", "planting bed", "LIST", "how many material submittals"):
            text = self.ask(q)
            self.assertLessEqual(len(re.findall(r"[\U0001F000-\U0001FAFF←-⯿⌀-⏿]️?", text)), HS.MAX_EMOJI, text)


class TestCompactIconSet(unittest.TestCase):
    def test_one_icon_per_kind_of_row(self):
        for label in ("Submitted", "Returned", "Withdrawn", "Earlier", "Received by consultant"):
            self.assertEqual(HS.icon_for(label), HS.ICON_DATE)
        self.assertEqual(HS.icon_for("Ref"), HS.ICON_REF)
        self.assertEqual(HS.icon_for("Title"), HS.ICON_TITLE)
        self.assertEqual(HS.icon_for("Status"), HS.ICON_STATE)
        self.assertEqual(HS.icon_for("الإرجاع"), HS.ICON_DATE)
        self.assertLessEqual(len(set(HS.COMPACT.values())), 8)

    def test_the_checker_catches_the_old_shapes(self):
        self.assertTrue(HS.problems("*Quillcell: withdrawn* 🚫\n• *Ref:* X", strict=True))              # heading not first
        self.assertTrue(HS.problems("🔎 *A*\nplain line", strict=True))
        self.assertTrue(HS.problems("🔎 *A*\n📝 *Title:* cut…\n\n_x_", strict=True))
        self.assertTrue(HS.problems("🔎 *A*\n" + "ℹ️ *Note:* " + "x" * 170, strict=True))
        self.assertEqual(HS.problems("🔎📊 *A*\n📝 *Title:* " + "x" * 170 + "\n\n_ok_", strict=True), [])


class TestSymbolEmojiAndBullets(unittest.TestCase):
    def test_symbol_emoji_with_vs16_are_counted(self):
        self.assertEqual(len(HS._EMOJI.findall("🔎 *A*\nℹ️ *Note:* x\n⚠️ *Warn:* y")), 3)
        self.assertEqual(len(HS._EMOJI.findall("🔎 *A*\nℹ️ *Note:* x")), 2)     # the old regex missed ℹ️
        seven = "🔎 *A*\n" + "\n".join(f"ℹ️ *Note {i}:* x" for i in range(6))     # 1 + 6 = 7: within the limit
        self.assertEqual(HS.problems(seven, strict=True), [])
        eight = seven + "\nℹ️ *Note 6:* x"                                         # 8: over the limit
        self.assertIn("emoji count", HS.problems(eight, strict=True))

    def test_a_model_reply_keeps_its_trademark_signs_but_loses_its_emoji(self):
        from zevbot.responder import _strip_md
        self.assertEqual(_strip_md("Foo™"), "Foo™")
        self.assertEqual(_strip_md("Acme® and Bar© and No№ 5"), "Acme® and Bar© and No№ 5")
        self.assertEqual(_strip_md("📅 Due ℹ️ soon ⚠️ now ✅"), "Due soon now")

    def test_an_emoji_on_a_bullet_is_a_problem(self):
        self.assertTrue(HS.problems("🔎 *A*\n📅 *Earlier:*\n• 📅 Rev 0 revise & resubmit", strict=True))
        self.assertEqual(HS.problems("🔎 *A*\n📅 *Earlier:*\n• Rev 0 revise & resubmit", strict=True), [])

    def test_the_status_card_with_an_earlier_block_passes_the_checker(self):
        import datetime as dt
        rec = {"ref": "MAT-ZLA-0201", "title": "Procurement tracker", "rev_num": 1, "rev": "1",
               "sent": dt.date(2026, 10, 20), "returned": dt.date(2026, 10, 30), "status_raw": "B", "ref_type": "MAT",
               "source": "MASTER LOGS", "was": None, "withdrawn": None, "consultant_received": None,
               "returned_raw": "", "sent_source": "submitted"}
        earlier = [{"rev_num": 0, "rev": "0", "sent": dt.date(2026, 9, 1), "returned": dt.date(2026, 9, 10),
                    "status_raw": "C", "ref_type": "MAT", "source": "MASTER LOGS"}]
        card = D.single(rec, "Status", earlier, dt.date(2026, 11, 9), {"fresh": True, "last_sync": None}, "", "")
        self.assertIn("\n📅 *Earlier:*\n• Rev 0 revise & resubmit", card)
        self.assertEqual(HS.problems(card, strict=True), [], card)

    def test_the_stale_mail_note_is_never_dropped_for_the_emoji_budget(self):
        """Pending Rev 1 with an earlier Rev 0 and mail last synced 1 Nov: the card is over the emoji budget, so the
        Earlier row goes; the data-age Note stays (a stale answer never goes out without its warning)."""
        import datetime as dt
        rec = {"ref": "MAT-ZLA-0201", "title": "Procurement tracker", "rev_num": 1, "rev": "1",
               "sent": dt.date(2026, 10, 20), "returned": None, "status_raw": "UR", "ref_type": "MAT",
               "source": "MASTER LOGS", "was": None, "withdrawn": None, "consultant_received": None,
               "returned_raw": "", "sent_source": "submitted"}
        earlier = [{"rev_num": 0, "rev": "0", "sent": dt.date(2026, 9, 1), "returned": dt.date(2026, 9, 10),
                    "status_raw": "C", "ref_type": "MAT", "source": "MASTER LOGS"}]
        info = {"fresh": False, "last_sync": dt.datetime(2026, 11, 1, 6, 0, tzinfo=dt.timezone.utc)}
        card = D.single(rec, "Status", earlier, dt.date(2026, 11, 9), info, "", "")
        self.assertIn("ℹ️ *Note:* Email data last updated 1 Nov 2026; this answer uses MASTER LOGS only.", card)
        self.assertNotIn("Earlier", card)
        self.assertEqual(HS.problems(card, strict=True), [], card)


if __name__ == "__main__":
    unittest.main()
