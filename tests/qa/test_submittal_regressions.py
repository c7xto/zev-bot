"""Regressions of the transmittal / cover sheet / file request findings of the submittal QA run.
Every test here PASSES: the findings are fixed on claude/tx-qa-fixes. QA-03 (a spaced reference after a cue word) was
fixed on claude/qa18-qa03 (a submittal form cue word counts as a cover word); QA-06, QA-10, QA-11 and the DC style findings belong to the DC lane
(their tests stay on claude/submittal-qa). QA-18 (a swipe-reply keeps the quoted kind) is fixed on claude/qa18-qa03 (tests/qa/test_swipe_keeps_kind.py).

Nothing real: refs are the suite's synthetic MAT-LAN-0016 / 0050 rows, titles are invented. No WhatsApp send, no network,
no `claude -p` (a fake mail fetcher)."""
from __future__ import annotations

import re
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from zevbot import filereq as FR
from zevbot import housestyle as HS
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0
from tests.zevbot.helpers import SECOND

REF = "MAT-LAN-0016"
CS = T0.CS


def asked(text: str):
    """What the transmittal path reads out of a text: the strict parser or the lenient one (nothing = it falls to the
    chat model, which cannot send files)."""
    return TX.parse(text) or TX.parse_request(text, allow_noref=True)


def emojis(text: str) -> int:
    return len(HS._EMOJI.findall(text))


class TestParserGaps(unittest.TestCase):
    """QA-01..04, QA-14: a clear request reaches the file path; chit-chat and statements never do."""

    def test_qa01_every_example_the_bot_suggests_is_read_back_as_a_request(self):
        """The bot's own example lines, in English and Arabic: the 'Which submittal?' examples, the 'Send the reference,
        e.g.' footer of the topic card and the 'Ask e.g.' footer of the revisions list."""
        examples = []
        for lang, t in TX.TEXT.items():
            examples += list(t["n_ask_ex"])
            examples += re.findall(r"[“«\"](.+?)[”»\"]", t["f_topic_none"] + " " + t["f_all"])
        self.assertGreaterEqual(len(examples), 8)
        for example in examples:
            text = example.replace("MAT-LAN-0042", REF).replace("{key}", REF).replace(" rev N", " rev 1")
            self.assertIsNotNone(asked(text), text)

    def test_qa01_arabic_with_vowel_marks_is_read(self):
        self.assertEqual(TX.parse("صفحة الغلاف المعلّقة MAT-LAN-0016 rev 1").kind, CS.COMMENTED)

    def test_qa02_polite_and_extra_words_do_not_defeat_the_parser(self):
        for text in (f"pls send cover page of {REF} asap", f"can you send me the commented copy of {REF} today",
                     f"good morning, send the comment sheet of {REF}", f"need the transmittal for {REF} urgently",
                     f"send me commented copy {REF} for the meeting", f"cover page of {REF} thanks",
                     f"thanks, send the cover page of {REF}", f"send cover page {REF} plz",
                     f"hi send the full copy of {REF} now", f"kindly send the cover page of {REF} tomorrow morning"):
            self.assertIsNotNone(asked(text), text)

    def test_qa02_an_extra_word_never_turns_a_statement_or_an_instruction_into_a_request(self):
        for text in (f"thanks for the cover page of {REF}", f"I have the commented copy of {REF}",
                     f"the cover page of {REF} was sent today", f"send the cover page of {REF} to Ahmed",
                     f"what is the status of the cover page {REF}", f"cover page {REF} is wrong",
                     "send me the latest SD-LAN-0043 drawing and its transmittal",
                     f"send the cover page of {REF} and tell Ahmed", "good morning", "thanks",
                     f"the commented copy of {REF} is ready", f"the transmittal of {REF} arrived yesterday"):
            self.assertIsNone(asked(text), text)

    def test_qa03_a_cue_word_with_a_spaced_reference(self):
        self.assertIsNotNone(asked("submittal form MAT LAN 0016"))
        self.assertIsNotNone(asked("transmittal MAT LAN 16"))
        self.assertEqual(TX.parse_request("submittal form MAT LAN 16 rev 1", allow_noref=True).rev, 1)
        self.assertIsNotNone(asked("نموذج التقديم MAT LAN 0016"))
        for text in ("the submittal form MAT LAN 0016 was wrong", "status of submittal form MAT LAN 0016",
                     "I sent the submittal form MAT LAN 0016", "submittal form MAT LAN 0016 attached",
                     "submittal form MAT LAN 0016 and MAT LAN 0017", "submittal form"):
            self.assertIsNone(asked(text), text)

    def test_qa04_arabizi_requests(self):
        for text in (f"abi cover page {REF}", f"arsil el transmittal {REF}", f"abgha el commented copy {REF}",
                     f"ab3at el nuskha el mu3allaqa {REF}", f"ab3at li el ghilaf {REF}", f"abi nuskha kamila {REF}",
                     f"3atni el nuskha el jadida {REF}", f"ab3at el waraqa el mulahazat {REF}"):
            self.assertIsNotNone(asked(text), text)
        self.assertEqual(asked(f"ab3at el nuskha el mu3allaqa {REF}").kind, CS.COMMENTED)
        self.assertEqual(asked(f"abi nuskha kamila {REF}").kind, TX.FULL)
        self.assertTrue(TX.is_yes("aywa"))

    def test_qa04_ordinary_english_is_never_changed_by_the_arabizi_reader(self):
        for text in ("send the cover page of MAT-LAN-0016 to Kamil", "send al the cover page", "el nino"):
            self.assertEqual(TX.arabizi(text), text)

    def test_qa14_a_statement_about_a_submittal_is_not_a_topic_search(self):
        for text in ("the full submittal will be ready tomorrow", "the full submittal is ready", "full submittal done",
                     "thanks for the full submittal", "I sent the full submittal yesterday"):
            self.assertIsNone(TX.parse_topic(text), text)
            self.assertIsNone(asked(text), text)
        self.assertIsNotNone(TX.parse_topic("fresh cover page of quillcell"))
        self.assertIsNotNone(TX.parse_topic("pls send me the full submittal of quillcell asap"))

    def test_qa05_a_non_submittal_reference_is_recognised(self):
        for text in ("cover page of WIR-LAN-0016", "full submittal of WIR-LAN-0016", "commented copy of NCR-ARC-0003",
                     "صفحة الغلاف WIR-LAN-0016", "pls send me the transmittal of MIR-LAN-0007 asap"):
            self.assertIsNotNone(TX.non_submittal_request(text), text)
        for text in (f"cover page of {REF}", "status of WIR-LAN-0016", "WIR-LAN-0016",
                     "cover page of WIR-LAN-0016 and NCR-ARC-0003"):
            self.assertIsNone(TX.non_submittal_request(text), text)


class TestSpamAndRaces(T0.TestPilot):
    """QA-05, QA-07, QA-08, QA-12, QA-13, QA-15 and the review items on the suite's synthetic pilot (MAT-LAN-0016 rev 1
    returned, commented cover cached, no comment sheet; MAT-LAN-0050 rev 0 with nothing cached). The inherited tests are
    removed below; only the fixtures stay."""

    def make(self, tx=None):
        super().make(tx)
        self.p.od_progress_s = 3.0                                     # the real default: a quick lookup sends no card

    @staticmethod
    def _media(out):
        return [o for o in out if (o["payload"] or {}).get("media_path")]

    @staticmethod
    def _texts(out):
        return [o["payload"]["message"] for o in out if not (o["payload"] or {}).get("media_path")]

    # ---- QA-05
    def test_qa05_a_cover_request_for_a_non_submittal_type_is_one_clear_card(self):
        for text in ("cover page of WIR-LAN-0016", "full submittal of WIR-LAN-0016", "commented copy of NCR-ARC-0003",
                     "صفحة الغلاف WIR-LAN-0016"):
            self.model.calls.clear()
            out = self.ask(text)
            self.assertEqual(len(out), 1, (text, out))
            msg = out[0]["payload"]["message"]
            self.assertEqual(msg.splitlines()[0][2:], "*Cover sheets are for submittals*" if text.isascii()
                             else "*صفحات الغلاف للتقديمات فقط*", msg)
            self.assertEqual(HS.problems(msg), [], msg)
            self.assertNotIn("Which submittal", msg)
            self.assertEqual(self.model.calls, [], text)               # never the chat
            self.assertEqual(self._media(out), [])

    def test_qa05_the_card_for_a_non_owner_is_the_one_refusal(self):
        out = self.ask("cover page of WIR-LAN-0016", SECOND)
        self.assertEqual([o["payload"]["message"] for o in out], [TX.refused_text("en")])

    # ---- QA-07
    def test_qa07_a_plain_cover_request_is_not_three_messages(self):
        """A plain 'cover page of X' for a returned revision whose commented cover is cached sends the cover. It also
        sent a 'Fetching comment sheet' card and a 'Comment sheet not found' card: three messages for one request
        (owner rule: one message per event, the PDF with its caption)."""
        self.od_setup({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail(with_pdf=False)
        out = self.ask_od(f"cover page of {REF}")
        self.assertTrue(self._media(out))
        self.assertEqual(self._texts(out), [])

    def test_qa07_the_not_found_card_is_for_a_sheet_that_was_asked_for(self):
        self.od_setup({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail(with_pdf=False)
        plain = self.ask_od(f"commented copy of {REF}")                # the copy alone: the sheet was not asked for
        self.assertEqual((len(self._media(plain)), self._texts(plain)), (1, []))
        out = self.ask_od(f"commented copy with comment sheet of {REF}")
        self.assertEqual(len(self._media(out)), 1)
        self.assertEqual(self._texts(out), [])                          # 24 Nov: no separate card, one message
        cap = self._media(out)[0]["payload"]["message"]
        self.assertIn("• *Comment sheet:* Not in yet (checked Gmail)", cap.splitlines())

    def test_qa07_a_slow_lookup_sends_the_progress_card_once_then_the_file(self):
        gate = threading.Event()
        self.od_setup({"gmail_fetch": True})
        self.p.od_progress_s = 0.1
        inner = self.fake_mail(with_pdf=True)

        def slow(full, key, rev, **kw):
            gate.wait(10)
            return inner(full, key, rev, **kw)
        self.p.tx_fetcher = slow
        n = len(self.dry())
        self.ask("fresh cover page of MAT-LAN-0050")
        deadline = time.monotonic() + 5                                # wait for the event: the progress card is sent
        while time.monotonic() < deadline and not self._texts(self.dry()[n:]):
            time.sleep(0.01)
        mid = self._texts(self.dry()[n:])
        self.assertEqual([m.splitlines()[0] for m in mid], ["⏳ *Fetching fresh cover sheet*"])
        gate.set()
        self.p.wait_on_demand()
        out = self.dry()[n:]
        self.assertTrue(self._media(out))
        self.assertEqual(len(self._texts(out)), 1)                     # still only the one progress card

    def test_qa07_a_quick_lookup_sends_no_progress_card(self):
        self.od_setup({"gmail_fetch": True})
        self.p.od_progress_s = 3.0
        self.p.tx_fetcher = self.fake_mail(with_pdf=True)
        out = self.ask_od("fresh cover page of MAT-LAN-0050")
        self.assertEqual(self._texts(out), [])
        self.assertTrue(self._media(out))

    def test_qa07_a_cover_that_says_a_sheet_is_attached_still_gets_the_card_on_a_plain_request(self):
        import pymupdf
        p = T0.make_form(self.tmp / "refer.pdf", "HVP-PLAZA-MAT-LAN-NGB-KES-0016", 1, "commented")
        doc = pymupdf.open(str(p))
        doc[0].insert_text((60, 700), "Refer to the attached comment sheet.", fontsize=8)
        doc.saveIncr()
        doc.close()
        self.cache.put(("MAT", "LAN", 16), 1, CS.COMMENTED, p.read_bytes(), 1, TX.RANK_MAIL, str(p), 5.0)
        out = self.ask(f"cover page of {REF}")
        self.assertEqual(self._texts(out), [])                          # one message: the cover, its caption says it
        self.assertEqual(len(self._media(out)), 1)
        self.assertIn("The cover refers to an attached comment sheet", self._media(out)[0]["payload"]["message"])

    # ---- QA-08
    def test_qa08_a_second_request_while_a_lookup_runs_is_answered(self):
        """Two requests for one reference while the first lookup runs: the second (another kind) got its 'Fetching'
        card and then nothing, because the in-flight key ignores the kind (pilot._on_demand: flight)."""
        gate = threading.Event()
        self.od_setup({"gmail_fetch": True})
        calls = []
        inner = self.fake_mail(with_pdf=False, calls=calls)

        def slow(full, key, rev, **kw):
            gate.wait(10)
            return inner(full, key, rev, **kw)
        self.p.tx_fetcher = slow
        n = len(self.dry())
        self.ask("fresh cover page of MAT-LAN-0050")
        self.ask("full submittal of MAT-LAN-0050")
        gate.set()
        self.p.wait_on_demand()
        msgs = self._texts(self.dry()[n:])
        results = [m for m in msgs if re.search(r"not (?:found|available)", m.splitlines()[0])]
        self.assertEqual(len(results), 2, [m.splitlines()[0] for m in msgs])
        self.assertEqual(len(calls), 1, calls)                         # one Gmail lookup for the reference, shared

    def test_qa08_the_same_request_twice_is_one_lookup_and_one_answer(self):
        gate = threading.Event()
        self.od_setup({"gmail_fetch": True})
        calls = []
        inner = self.fake_mail(with_pdf=False, calls=calls)

        def slow(full, key, rev, **kw):
            gate.wait(10)
            return inner(full, key, rev, **kw)
        self.p.tx_fetcher = slow
        n = len(self.dry())
        self.ask("fresh cover page of MAT-LAN-0050")
        self.ask("fresh cover page of MAT-LAN-0050")
        gate.set()
        self.p.wait_on_demand()
        msgs = self._texts(self.dry()[n:])
        self.assertEqual(len([m for m in msgs if "not found" in m.splitlines()[0]]), 1, msgs)
        self.assertEqual(len(calls), 1)

    # ---- QA-12
    def test_qa12_a_pick_that_went_on_demand_is_used_up(self):
        """A numbered pick whose serve went on demand is not marked used (pilot._answer_transmittals marks a list
        served only when the serve returns 'kinds'), so a second '1' sends the same cover again."""
        self.od_setup({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail(with_pdf=False)
        self.ask_od("commented copy of irrigation")
        first = self.ask_od("1")
        again = self.ask_od("1")
        self.assertTrue(self._media(first))
        self.assertEqual(self._media(again), [])

    # ---- QA-13
    def _many(self, n=12):
        rows = [(f"HVP-PLAZA-MAT-LAN-NGB-KES-{k:04d}", f"MAT-LAN-{k:04d}", "MAT", "LAN", "Quillcell " + T0.LONG_TITLE, 0,
                 "2026-10-01", "", "UR") for k in range(100, 100 + n)]
        self.index = T0.make_index(self.tmp / "many.sqlite", rows)
        self.make()
        self.topic_rows_db()
        for k in range(100, 100 + n):
            ref = f"HVP-PLAZA-MAT-LAN-NGB-KES-{k:04d}"
            pdf = T0.make_form(self.tmp / f"m{k}.pdf", ref, 0, "signed")
            self.cache.put(("MAT", "LAN", k), 0, CS.FRESH_SIGNED, pdf.read_bytes(), 1, TX.RANK_LOCAL, str(pdf), pdf.stat().st_mtime)

    def test_qa13_a_capped_topic_list_says_how_many_more_and_more_shows_them(self):
        self._many(12)
        first = self._texts(self.ask("fresh cover page of quillcell"))[0]
        shown1 = TX.list_refs(first)
        self.assertTrue(1 <= len(shown1) < 12, shown1)
        left = 12 - len(shown1)
        self.assertIn(f"{left} more. Reply MORE to see them.", first)
        self.assertEqual(first.splitlines()[-1], "_Reply with the number, or MORE._")
        self.assertEqual(HS.problems(first, 3000), [], first)
        everything = list(shown1)
        page = first
        for _ in range(6):                                             # MORE pages until nothing is left
            out = self.ask("MORE")
            self.assertEqual(len(out), 1, out)
            page = out[0]["payload"]["message"]
            refs = TX.list_refs(page)
            self.assertTrue(refs, page)
            self.assertFalse(set(refs) & set(everything), "a page repeats an earlier one")
            everything += refs
            if "more. Reply MORE" not in page:
                self.assertEqual(page.splitlines()[-1], "_Reply with the number._")
                break
        self.assertEqual(sorted(everything), sorted(f"MAT-LAN-{k:04d}" for k in range(100, 112)))
        last = TX.list_refs(page)
        out = self.ask("1")                                            # a number now answers the NEWEST page
        names = [str(o["payload"].get("media_path") or "") for o in self._media(out)]
        self.assertTrue(names and f"-{last[0].rsplit('-', 1)[1]} " in names[0], (last, names))

    def test_qa13_more_with_nothing_to_continue_is_not_taken(self):
        self._many(3)
        self.ask("fresh cover page of quillcell")                        # three fit: no MORE offered
        self.model.calls.clear()
        self.ask("MORE")
        self.assertEqual(self.model.calls, ["MORE"])                   # not ours: the old path answers it

    def test_qa13_the_options_of_a_not_found_card_are_paged_too(self):
        rows = [("HVP-PLAZA-MAT-LAN-NGB-KES-0070", "MAT-LAN-0070", "MAT", "LAN", "Geogrid", r, "2026-10-01", "2026-10-09",
                 "C") for r in range(4)]
        self.index = T0.make_index(self.tmp / "opt.sqlite", rows)
        self.make()
        self.topic_rows_db()
        for r in range(4):
            for kind, src in ((CS.FRESH_SIGNED, "signed"), (CS.COMMENTED, "commented")):
                pdf = T0.make_form(self.tmp / f"o{r}{kind}.pdf", "HVP-PLAZA-MAT-LAN-NGB-KES-0070", r, src)
                self.cache.put(("MAT", "LAN", 70), r, kind, pdf.read_bytes(), 1, TX.RANK_LOCAL, str(pdf), pdf.stat().st_mtime)
        card = self._texts(self.ask("full submittal of MAT-LAN-0070 rev 3"))[0]
        self.assertIn("*Full submittal not available yet*", card.splitlines()[0])
        self.assertIn("3 more. Reply MORE to see them.", card)
        self.assertEqual(card.splitlines()[-1], "_Reply with the number, or MORE._")
        self.assertEqual(len(re.findall(r"^\d\. ", card, re.M)), 5)
        page = self._texts(self.ask("more"))[0]
        self.assertEqual(page.splitlines()[0][2:], "*More choices*")
        self.assertEqual(len(re.findall(r"^\d\. ", page, re.M)), 3)
        self.assertEqual(page.splitlines()[-1], "_Reply with the number._")
        self.assertEqual(HS.problems(page), [], page)
        out = self.ask("1")
        self.assertEqual(len(self._media(out)), 1, out)

    # ---- QA-14 through the pilot
    def test_qa14_chit_chat_about_a_submittal_gets_no_no_submittal_found_card(self):
        self.topic_rows()
        for text in ("the full submittal will be ready tomorrow", "the commented copy is ready"):
            self.model.calls.clear()
            out = self.ask(text)
            self.assertFalse([m for m in self._texts(out) if "No submittal found" in m], (text, out))
            self.assertEqual(self.model.calls, [text])                 # the chat answers it, nothing from the file path

    # ---- QA-15
    def test_qa15_the_card_does_not_say_the_cover_only_when_the_full_submittal_went_out(self):
        """A full copy of a returned revision with no comment sheet cached sends the full submittal, then a card that
        says 'Sent: The cover only' (pilot._serve_transmittal -> TX.comment_missing_text): untrue, 32 of 99 such cards in
        the QA run."""
        k = "HVP-PLAZA-MAT-LAN-NGB-KES-0016"
        pdf = T0.make_form(self.tmp / "full.pdf", k, 1, "signed", extra_pages=3)
        self.cache.put(("MAT", "LAN", 16), 1, TX.FULL, pdf.read_bytes(), 4, TX.RANK_LOCAL, str(pdf), pdf.stat().st_mtime)
        self.od_setup({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail(with_pdf=False)
        out = self.ask_od(f"full copy with comment sheet of {REF}")
        names = [str(o["payload"].get("media_path") or "") for o in self._media(out)]
        self.assertTrue(any("Full submittal" in n for n in names), names)
        self.assertEqual(self._texts(out), [])                          # one message: the PDF, its caption says the rest
        cap = self._media(out)[0]["payload"]["message"]
        self.assertNotIn("The cover only", cap)
        self.assertIn("Full submittal", cap.splitlines()[0])
        self.assertIn("• *Comment sheet:* Not in yet (checked Gmail)", cap.splitlines())

    def test_qa15_what_went_out_is_named_for_every_kind(self):
        rec = {"ref": "HVP-PLAZA-MAT-LAN-NGB-KES-0016", "title": "T", "status": "B", "returned": "2026-06-19", "type": "MAT"}
        for kinds, want in (([CS.COMMENTED], "Commented cover sheet"),
                            ([TX.FULL_RETURNED], "Full submittal (as returned, with comments)"),
                            ([CS.COMMENTED, TX.FULL], "Commented cover sheet; Full submittal (as submitted)")):
            card = TX.comment_missing_text("en", rec["ref"], 1, rec, None, False, kinds)
            self.assertIn(f"• *Sent:* {want}", card.splitlines())
        self.assertNotIn("*Sent:*", TX.comment_missing_text("en", rec["ref"], 1, rec, None, False, []))

    # ---- style: few emoji
    def test_style_transmittal_cards_carry_at_most_four_emoji(self):
        self.od_setup({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail(with_pdf=False)
        seen = []
        for text in (f"commented copy of {REF}", "fresh cover page of MAT-LAN-0050", f"comment sheet of {REF}",
                     "cover page of irrigation", "cover page of WIR-LAN-0016", f"full submittal rev 7 {REF}"):
            seen += [o["payload"]["message"] for o in self.ask_od(text)]
        self.assertGreaterEqual(len(seen), 6)
        for msg in seen:
            self.assertLessEqual(emojis(msg), 4, msg)
            self.assertEqual(emojis(msg.splitlines()[0]), 1, msg)      # exactly one in the heading
            self.assertEqual(HS.problems(msg, 3000), [], msg)
            self.assertEqual(HS.problems(msg, 3000, strict=True), [], msg)     # the DC lane's strict card check

    # ---- review items
    def test_review_a_refusal_to_another_role_is_once_per_ten_minutes_on_the_strict_path_too(self):
        first = self.ask("Get me the cover page of MAT-LAN-0016", SECOND)
        self.assertEqual([d["payload"]["message"] for d in first], [TX.refused_text("en")])
        self.model.calls.clear()
        again = self.ask("Get me the cover page of MAT-LAN-0016", SECOND)
        self.assertEqual(again, [])                                    # told a moment ago: silent, not the chat
        self.assertEqual(self.model.calls, [])
        topic = self.ask("fresh cover page of quillcell", SECOND)
        self.assertEqual(topic, [])
        self.clock.t += 601
        later = self.ask("Get me the cover page of MAT-LAN-0016", SECOND)
        self.assertEqual([d["payload"]["message"] for d in later], [TX.refused_text("en")])
        owner = self.ask(f"cover page of {REF}")                       # the owner is never throttled
        self.assertTrue(self._media(owner))

    def test_review_a_lookup_has_a_total_deadline_and_is_then_answered(self):
        gate = threading.Event()
        self.od_setup({"gmail_fetch": True})
        self.p.od_deadline_s = 0.3
        inner = self.fake_mail(with_pdf=True)

        def stuck(full, key, rev, **kw):
            gate.wait(20)
            return inner(full, key, rev, **kw)
        self.p.tx_fetcher = stuck
        n = len(self.dry())
        t0 = time.monotonic()
        self.ask("fresh cover page of MAT-LAN-0050")
        self.p.wait_on_demand(timeout=10)
        self.assertLess(time.monotonic() - t0, 8.0)                    # answered at the deadline, not when the fetch ends
        texts = self._texts(self.dry()[n:])
        card = [m for m in texts if "not found" in m.splitlines()[0]]
        self.assertEqual(len(card), 1, texts)
        self.assertIn("the lookup failed", card[0])                    # honest: the mail lookup did not finish
        gate.set()

    def test_review_the_default_deadline_is_under_the_outbox_refusal(self):
        self.assertLess(self.p.od_deadline_s, 600)
        self.assertLessEqual(self.p.od_deadline_s, self.p.outbox.max_age)


class TestStateFiles(unittest.TestCase):
    """The review items on the small state files: a unique temporary name per write, and a failed save is logged."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-state-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_every_write_has_its_own_temporary_name(self):
        names = []
        real = FR.os.replace

        def spy(src, dst):
            names.append(Path(src).name)
            return real(src, dst)
        picks = TX.TopicPicks(self.tmp / "p.json")
        with mock.patch.object(FR.os, "replace", spy):
            picks.put("a", "en", "", ["MAT-LAN-0001"])
            picks.put("a", "en", "", ["MAT-LAN-0002"])
        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0], names[1])
        self.assertTrue(all(n.endswith(".tmp") for n in names))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["p.json"])      # no temporary file is left

    def test_a_failed_save_is_logged_and_leaves_no_temporary_file(self):
        logs = []
        for cls in (TX.TopicPicks, TX.OptionPicks, TX.Proposals):
            logs.clear()
            obj = cls(self.tmp / f"{cls.__name__}.json", log=logs.append)
            with mock.patch.object(FR.os, "replace", side_effect=PermissionError("denied")):
                if cls is TX.TopicPicks:
                    obj.put("a", "en", "", ["MAT-LAN-0001"])
                elif cls is TX.OptionPicks:
                    obj.put("a", "en", ("MAT", "LAN", 1), "text", [])
                else:
                    obj.put("a", TX.TxAsk("en", ("MAT", "LAN", 1)), "text")
            self.assertEqual(len(logs), 1, (cls, logs))
            self.assertIn("state save failed", logs[0])
            self.assertIn("PermissionError", logs[0])
            self.assertNotIn(str(self.tmp), logs[0])                   # a file name, never a path
        self.assertEqual([p for p in self.tmp.iterdir() if p.name.endswith(".tmp")], [])

    def test_the_pick_memory_of_file_requests_logs_too(self):
        logs = []
        mem = FR.PickMemory(self.tmp / "f.json", log=logs.append)
        with mock.patch.object(FR.os, "replace", side_effect=OSError("disk")):
            mem.put("a", "en", "q", [self.tmp / "x.pdf"])
        self.assertEqual(len(logs), 1)


class TestCappedFileLists(unittest.TestCase):
    """QA-13 for the F9 lists (the pilot side is in tests/zevbot/test_filereq.py)."""

    def test_more_word(self):
        for t in ("more", "MORE", "More!", "next", "show me more", "المزيد", "ziyada"):
            self.assertTrue(FR.more_word(t), t)
        for t in ("more of the name", "1", "send me more files of SD-LAN-0043", "", "yes"):
            self.assertFalse(FR.more_word(t), t)


for _name in [n for n in dir(T0.TestPilot) if n.startswith("test")]:       # keep the fixtures, drop the inherited tests
    if _name not in TestSpamAndRaces.__dict__:
        setattr(TestSpamAndRaces, _name, None)


if __name__ == "__main__":
    unittest.main()
