"""24 Nov live bug (owner's chat): a page-count question and "one message per event".

1. "how many pages total for the C one" got "Pages: not logged" and a send offer; "check it yourself" became a "Send this?"
   card. Now: the files are found through the transmittal lookup, counted locally (PyMuPDF), and ONE card says the pages;
   "check it yourself" is the pending page count; nothing is ever sent unless asked.
2. A yes to "Full copy with comment sheet" sent FOUR messages ("Fetching comment sheet", "Still looking for full
   submittal", the PDF, "Comment sheet not found"). Now: at most ONE interim card (only when the lookup is slow), then ONE
   result: the PDF whose caption also says what is missing; nothing found is one "not found" card.

Synthetic data only: refs are the suite's invented MAT / SD rows, PDFs are small generated files, the Gmail fetcher is a
fake. No WhatsApp send, no network, no `claude -p`."""
from __future__ import annotations

import os
import threading
import time
import unittest
from pathlib import Path

import pymupdf

from zevbot import housestyle as HS
from zevbot import pagecount as PC
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0

CS = T0.CS
FULL54 = "HVP-PLAZA-SD-LAN-NGB-KES-0054"
FULL50 = "HVP-PLAZA-MAT-LAN-NGB-KES-0050"
REF54 = ("SD", "LAN", 54)
LIST = ("1. *MAT-LAN-0016*\n• *Title:* Irrigation items\n• *Status:* Rev 1 · Approved as Noted (Code B)\n"
        "2. *SD-LAN-0054*\n• *Title:* Park planting plan\n• *Status:* Rev 0 · Revise & Resubmit (Code C)")


def make_pdf(path: Path, pages: int) -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((60, 80), f"synthetic page {i + 1}", fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def head(msg: str) -> str:
    return msg.splitlines()[0]


class TestPageCounts(unittest.TestCase):
    """The counter itself: real PDFs, a cache keyed by path + mtime + size, never a crash on a bad file."""

    def setUp(self):
        import tempfile
        import shutil
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-pc-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_page_count_from_real_generated_pdfs(self):
        pc = PC.PageCounts()
        self.assertEqual(pc.count(make_pdf(self.tmp / "a.pdf", 12)), 12)
        self.assertEqual(pc.count(make_pdf(self.tmp / "b.pdf", 1)), 1)

    def test_an_unchanged_file_is_not_opened_again_and_a_changed_one_is(self):
        store = self.tmp / "counts.json"
        pc = PC.PageCounts(store)
        f = make_pdf(self.tmp / "a.pdf", 4)
        self.assertEqual((pc.count(f), pc.count(f), pc.count(f)), (4, 4, 4))
        self.assertEqual(pc.reads, 1)
        self.assertEqual(PC.PageCounts(store).count(f), 4)                    # kept across a restart: still no open
        again = PC.PageCounts(store)
        again.count(f)
        self.assertEqual(again.reads, 0)
        make_pdf(f, 7)
        os.utime(f, (time.time() + 5, time.time() + 5))                       # a new version of the same path
        self.assertEqual(pc.count(f), 7)
        self.assertEqual(pc.reads, 2)

    def test_a_missing_damaged_or_empty_file_is_none_never_a_crash(self):
        pc = PC.PageCounts()
        bad = self.tmp / "bad.pdf"
        bad.write_bytes(b"not a pdf at all")
        self.assertIsNone(pc.count(bad))
        self.assertIsNone(pc.count(self.tmp / "nope.pdf"))
        (self.tmp / "counts.json").write_text("{damaged", encoding="utf-8")
        self.assertEqual(PC.PageCounts(self.tmp / "counts.json").count(make_pdf(self.tmp / "c.pdf", 2)), 2)

    def test_h1_a_reference_and_a_loose_phrase_is_never_a_page_count(self):
        """Review H1: 'open the pdf of X and send me the cover page' became a count and the cover was never sent."""
        for text in ("open the pdf of SD-LAN-0054 and send me the cover page", "بعدها أرسل الغلاف SD-LAN-0054",
                     "open it", "check the file", "open the file of SD-LAN-0054", "check it yourself SD-LAN-0054",
                     "send me the cover page of SD-LAN-0054 and count the pages", "count them and send it",
                     "forward the pdf, I'll count the pages"):
            self.assertIsNone(PC.parse(text), text)

    def test_h1_an_arabic_follow_up_word_is_never_read_inside_another_word(self):
        for text in ("بعدها", "شكرا على المساعده", "قاعده", "مساعده", "بعدها نشوف", "ما فيه قاعده بالموضوع"):
            self.assertIsNone(PC.parse(text), text)
        self.assertTrue(PC.parse("عدها").follow)
        self.assertTrue(PC.parse("تحقق بنفسك").follow)
        self.assertFalse(PC.parse("كم صفحة في SD-LAN-0054").follow)
        self.assertIsNone(PC.parse("بكم صفحة"))                                           # not at the start of a word

    def test_m2_a_lowercase_a_is_the_article_never_code_a(self):
        self.assertEqual(PC.parse("how many pages total for the C one").code, "C")
        self.assertEqual(PC.parse("page count of code B").code, "B")
        for text in ("how many pages is a one", "how many pages in the a one", "page count of code a", "how many pages in a item"):
            self.assertEqual(PC.parse(text).code, "", text)

    def test_the_words(self):
        q = PC.parse("how many pages total for the C one")
        self.assertEqual((q.follow, q.code), (False, "C"))
        self.assertEqual(PC.parse("how many pages in the second one").ordinal, 1)
        for text in ("Check it yourself", "count them", "open it and check", "Check it yourself.", "please count it",
                     "check yourself!"):
            self.assertTrue(PC.parse(text).follow, text)
        self.assertFalse(PC.parse("count the pages of SD-LAN-0054").follow)             # a real count phrase: a question
        self.assertFalse(PC.parse("كم صفحة في SD-LAN-0043").follow)
        self.assertTrue(PC.parse("تحقق بنفسك").follow)
        for text in ("send me the commented copy of SD-LAN-0043", "thanks", "how long is the lead time",
                     "check the status of SD-LAN-0043", "open the gate"):
            self.assertIsNone(PC.parse(text), text)

    def test_bench_cases_agree_with_the_reader(self):
        import json
        path = Path(__file__).resolve().parents[2] / "bench" / "cases" / "pagecount.jsonl"
        cases = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertGreaterEqual(len(cases), 12)
        for c in cases:
            q = PC.parse(c["text"])
            if "pagecount_question" in c["tags"]:
                self.assertTrue(q is not None and not q.follow, c["id"])
            elif "pagecount_followup" in c["tags"]:
                self.assertTrue(q is not None and q.follow, c["id"])
            else:
                self.assertIsNone(q, c["id"])


class _Base(T0.TestPilot):
    """SD-LAN-0054 Rev 0 is the 'C one' (returned, a 12-page full submittal cached, no comment sheet); MAT-LAN-0016 is
    the other item of the quoted list (latest rev 1 = B); MAT-LAN-0050 has nothing cached."""

    def setUp(self):
        super().setUp()
        rows = list(T0.ROWS) + [
            (FULL54, "SD-LAN-0054", "SD", "LAN", "Park planting plan", 0, "2026-10-05", "2026-10-20", "C"),
            (FULL50, "MAT-LAN-0050", "MAT", "LAN", "Irrigation pipes and fittings", 0, "2026-10-02", "", "UR")]
        self.index = T0.make_index(self.tmp / "pc.sqlite", rows)
        self.make({})
        self.topic_rows_db()
        self.full54 = T0.make_form(self.tmp / "f54.pdf", FULL54, 0, "signed", extra_pages=11)        # 12 pages
        self.cache.put(REF54, 0, TX.FULL, self.full54.read_bytes(), 12, TX.RANK_LOCAL, str(self.full54), self.full54.stat().st_mtime)

    def make(self, tx=None):
        super().make(tx)
        self.p.od_progress_s = 10.0                                    # the real default: a quick lookup sends no card
        self.p.od_patience_s = 0.05                                    # the old second card would fire at once

    def remake(self, tx):
        self.make(tx)
        self.p.messages_db = self.msgdb                                # the new pilot reads the same stored chat

    @staticmethod
    def media(out):
        return [o for o in out if (o["payload"] or {}).get("media_path")]

    @staticmethod
    def texts(out):
        return [o["payload"]["message"] for o in out if not (o["payload"] or {}).get("media_path")]

    @staticmethod
    def caption(o):
        return o["payload"].get("caption") or o["payload"].get("message") or ""

    def fake_mail(self, with_pdf=False, gate=None, calls=None):
        pdf = T0.make_form(self.tmp / "m50.pdf", FULL50, 0, "signed").read_bytes()

        def fetch(full, key, rev, **kw):
            if calls is not None:
                calls.append(key)
            if gate is not None:
                gate.wait(10)
            return {"attachments": [(f"{full}_{rev:02d}.pdf", pdf)] if with_pdf else [], "links": [], "returned": []}
        return fetch

    def wait_for(self, n_before, count, timeout=6.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end and len(self.dry()) - n_before < count:
            time.sleep(0.02)
        return self.dry()[n_before:]


class TestPageCountCard(_Base):
    def test_the_c_one_of_a_quoted_list_is_counted_in_one_card_and_nothing_is_sent(self):
        bot = self.bot_said(LIST)
        out = self.ask_quoting("how many pages total for the C one", bot)
        self.assertEqual(len(out), 1, out)
        self.assertEqual(self.media(out), [])                                  # the file is never sent
        msg = out[0]["payload"]["message"]
        self.assertEqual(head(msg), f"{HS.ICON_COUNT} *Page count*")
        self.assertIn(f"*Ref:* {FULL54} Rev 0", msg)
        self.assertIn("*Pages total:* 12", msg)
        self.assertIn("*File:* Full submittal", msg)
        self.assertNotIn("Reply yes", msg)                                     # no send offer
        self.assertNotIn("not logged", msg)
        self.assertEqual(self.model.calls, [])                                 # never the chat model
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(HS.problems(msg), [], msg)

    def test_check_it_yourself_is_the_pending_page_count_not_a_send_offer(self):
        """The live failure: the follow-up became 'Send this? Kind: Full copy with comment sheet ... Reply yes'."""
        bot = self.bot_said(LIST)
        self.ask_quoting("how many pages total for the C one", bot)
        reads = self.p._page_counter().reads
        out = self.ask("Check it yourself")
        self.assertEqual(len(out), 1, out)
        msg = out[0]["payload"]["message"]
        self.assertEqual(head(msg), f"{HS.ICON_COUNT} *Page count*")
        self.assertIn("*Pages total:* 12", msg)
        self.assertNotIn("Send this?", msg)
        self.assertNotIn("Reply yes", msg)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.p._page_counter().reads, reads)                  # cached by path + mtime: not opened again
        self.assertEqual(self.p.proposals.__class__.__name__, "Proposals")
        out = self.ask("yes")                                                  # nothing was proposed: a yes sends nothing
        self.assertEqual(self.media(out), [])

    def test_check_it_yourself_with_no_page_question_before_it_is_not_taken(self):
        out = self.ask("Check it yourself")
        self.assertEqual(self.model.calls, ["Check it yourself"])              # the chat reads it, as before
        self.assertFalse([o for o in out if head(o["payload"]["message"]).endswith("*Page count*")])

    def test_a_named_reference_and_an_ordinal_pick_the_item(self):
        out = self.ask("how many pages in SD-LAN-0054")
        self.assertIn("*Pages total:* 12", out[0]["payload"]["message"])
        bot = self.bot_said(LIST)
        out = self.ask_quoting("how many pages in the second one", bot)
        self.assertIn(f"*Ref:* {FULL54} Rev 0", out[0]["payload"]["message"])

    def test_two_items_and_no_word_that_picks_one_is_one_question(self):
        bot = self.bot_said(LIST)
        out = self.ask_quoting("how many pages total", bot)
        self.assertEqual(len(out), 1, out)
        self.assertEqual(head(out[0]["payload"]["message"]), f"{HS.ICON_ASK} *Which submittal?*")
        self.assertEqual(self.model.calls, [])

    def test_a_pdf_that_is_two_files_gives_a_total_and_a_row_per_file(self):
        sheet = make_pdf(self.tmp / "cs.pdf", 3)
        self.cache.put_comment(REF54, 0, sheet.read_bytes(), 3, TX.RANK_LOCAL, str(sheet), sheet.stat().st_mtime, part="file")
        out = self.ask("how many pages in SD-LAN-0054")
        msg = out[0]["payload"]["message"]
        self.assertIn("*Pages total:* 15", msg)
        self.assertIn("*Full submittal (as submitted):* 12 pages", msg)
        self.assertIn("*Comment sheet:* 3 pages", msg)

    def test_the_comment_sheet_that_is_not_in_yet_is_a_row_with_where_it_was_looked(self):
        self.remake({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail()
        out = self.ask("how many pages in SD-LAN-0054")
        self.p.wait_on_demand()
        out = self.dry()
        msgs = [o["payload"]["message"] for o in out]
        self.assertEqual(len(msgs), 1, msgs)                                   # a quick lookup: no interim card either
        self.assertIn("*Pages total:* 12", msgs[0])
        self.assertIn("*Comment sheet:* Not in yet (checked Gmail)", msgs[0])
        self.assertEqual(self.media(out), [])

    def test_nothing_found_says_where_it_looked_in_one_card(self):
        self.remake({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail()
        self.ask("how many pages in MAT-LAN-0050")
        self.p.wait_on_demand()
        msgs = [o["payload"]["message"] for o in self.dry()]
        self.assertEqual(len(msgs), 1, msgs)
        self.assertEqual(head(msgs[0]), f"{HS.ICON_COUNT} *Page count*")                 # a count card, never a miss card
        self.assertIn("*Pages total:* Not available locally", msgs[0])
        self.assertIn("*Checked:* Gmail", msgs[0])
        self.assertNotIn("Available now", msgs[0])                                       # no numbered picks
        self.assertEqual(self.media(self.dry()), [])

    def test_m1_a_link_only_or_too_large_full_is_a_count_card_never_the_link_or_picks(self):
        self.cache.put_link(("MAT", "LAN", 50), 0, "https://we.tl/t-synthetic123", "2026-10-02")
        out = self.ask("how many pages in MAT-LAN-0050")
        self.p.wait_on_demand()
        msgs = [o["payload"]["message"] for o in self.dry()]
        self.assertEqual(len(msgs), 1, msgs)
        self.assertEqual(head(msgs[0]), f"{HS.ICON_COUNT} *Page count*")
        self.assertNotIn("we.tl", msgs[0])                                     # never the link
        self.assertIn("Only a link in our submission mail", msgs[0])
        self.assertNotIn("Available now", msgs[0])
        self.assertEqual(self.media(self.dry()), [])

    def test_m1_a_full_too_large_to_keep_is_a_count_card_with_the_size(self):
        self.cache.put_large(("MAT", "LAN", 50), 0, 31457280, TX.RANK_LOCAL, "synthetic")
        out = self.ask("how many pages in MAT-LAN-0050")
        self.p.wait_on_demand()
        msgs = [o["payload"]["message"] for o in self.dry()]
        self.assertEqual(len(msgs), 1, msgs)
        self.assertIn("30.0 MB, too large to keep here", msgs[0])
        self.assertNotIn("too large to send", msgs[0])
        self.assertEqual(self.media(self.dry()), [])

    def test_h1_a_request_for_the_cover_that_names_a_reference_is_not_taken_as_a_count(self):
        out = self.ask("open the pdf of SD-LAN-0054 and send me the cover page")
        self.assertFalse([o for o in out if "Page count" in o["payload"]["message"]], out)
        out = self.ask("بعدها أرسل الغلاف SD-LAN-0054")
        self.assertFalse([o for o in out if "*Page count*" in o["payload"]["message"]
                          or "عدد الصفحات" in o["payload"]["message"]], out)

    def test_h2_the_pending_count_is_used_up_by_any_other_message(self):
        """Review H2: 'go check if pass 1035 is signed', a thank-you and 'send the cover ... after you open it' became
        counts for 20 minutes."""
        for other in ("go check if pass 1035 is signed", "شكرا على المساعده",
                      "send the cover page of MAT-LAN-0016 after you open it"):
            self.ask("how many pages in SD-LAN-0054")
            self.model.calls.clear()
            out = self.ask(other)
            self.assertFalse([o for o in out if head(o["payload"]["message"]) == f"{HS.ICON_COUNT} *Page count*"], other)
            out = self.ask("Check it yourself")                                         # the pending count was used up
            self.assertFalse([o for o in out if head(o["payload"]["message"]) == f"{HS.ICON_COUNT} *Page count*"], other)

    def test_h2_a_follow_up_is_the_very_next_message_within_five_minutes(self):
        self.ask("how many pages in SD-LAN-0054")
        self.clock.t += 6 * 60
        out = self.ask("Check it yourself")                                              # too late
        self.assertFalse([o for o in out if "*Page count*" in o["payload"]["message"]], out)
        self.ask("how many pages in SD-LAN-0054")
        self.clock.t += 60
        out = self.ask("check it yourself.")
        self.assertEqual(len(out), 1, out)
        self.assertIn("*Pages total:* 12", out[0]["payload"]["message"])
        out = self.ask("Check it yourself")                                              # and only once
        self.assertFalse([o for o in out if "*Page count*" in o["payload"]["message"]], out)

    def test_h2_a_reference_next_to_a_follow_up_phrase_with_nothing_pending_is_no_count(self):
        for text in ("check it yourself SD-LAN-0054", "SD-LAN-0054 open it and check", "count them SD-LAN-0054"):
            out = self.ask(text)
            self.assertFalse([o for o in out if "*Page count*" in o["payload"]["message"]], (text, out))

    def test_l2_the_counter_is_created_once_even_from_two_threads(self):
        seen = []
        ts = [threading.Thread(target=lambda: seen.append(self.p._page_counter())) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len({id(x) for x in seen}), 1)


class TestOneMessagePerEvent(_Base):
    """The four-message live conversation, and the other kinds."""

    def serve_slow(self, text, with_pdf=False, tx=None, hold=0.4):
        gate = threading.Event()
        self.remake(tx or {"gmail_fetch": True})
        self.p.od_progress_s = 0.1
        calls: list = []
        self.p.tx_fetcher = self.fake_mail(with_pdf=with_pdf, gate=gate, calls=calls)
        n = len(self.dry())
        self.ask(text)
        mid = self.wait_for(n, 1)
        self.assertEqual(len(mid), 1, [o["payload"]["message"] for o in mid])      # the interim card, alone, while it runs
        time.sleep(hold)                                                            # past the old 'still looking' (0.05 s)
        self.assertEqual(len(self.dry()) - n, 1)
        gate.set()
        self.p.wait_on_demand()
        return self.dry()[n:], calls

    def test_full_copy_with_comment_sheet_slow_is_one_interim_and_one_pdf_whose_caption_says_the_sheet_is_missing(self):
        out, calls = self.serve_slow("full copy with comment sheet of SD-LAN-0054")
        self.assertEqual(len(out), 2, [self.caption(o) for o in out])                # was 4
        interim, result = out
        self.assertEqual(head(interim["payload"]["message"]), "⏳ *Fetching comment sheet*")
        self.assertTrue((result["payload"] or {}).get("media_path"))
        cap = self.caption(result)
        self.assertIn("Full submittal", head(cap))
        self.assertIn(f"*Ref:* {FULL54} Rev 0", cap)
        self.assertIn("*Comment sheet:* Not in yet (checked Gmail)", cap)
        self.assertEqual(sum("Still looking" in self.caption(o) for o in out), 0)
        self.assertEqual(sum("not found" in head(self.caption(o)) for o in out), 0)  # no separate 'not found' card
        self.assertEqual(calls, ["SD-LAN-0054"])
        self.assertEqual(self.p.style_problems, [])

    def test_full_copy_with_comment_sheet_quick_is_one_message_the_pdf_with_the_missing_row(self):
        self.remake({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail()
        n = len(self.dry())
        self.ask("full copy with comment sheet of SD-LAN-0054")
        self.p.wait_on_demand()
        out = self.dry()[n:]
        self.assertEqual(len(out), 1, [self.caption(o) for o in out])
        self.assertTrue(self.media(out))
        self.assertIn("*Comment sheet:* Not in yet (checked Gmail)", self.caption(out[0]))

    def test_the_yes_of_the_live_conversation_is_one_interim_and_one_pdf(self):
        """'Send this? Full copy with comment sheet' then 'yes': the 4-message run."""
        self.remake({"gmail_fetch": True})
        gate = threading.Event()
        self.p.od_progress_s = 0.1
        self.p.tx_fetcher = self.fake_mail(gate=gate)
        out = self.ask("send me the full copy with comment sheet SD-LAN-0054 for the meeting")   # a loose read: a card
        card = out[0]["payload"]["message"]
        self.assertIn("Send this?", card)
        self.bot_said(card)
        n = len(self.dry())
        self.ask("yes")
        self.wait_for(n, 1)
        time.sleep(0.4)
        gate.set()
        self.p.wait_on_demand()
        out = self.dry()[n:]
        self.assertEqual(len(out), 2, [self.caption(o) for o in out])
        self.assertEqual(head(out[0]["payload"]["message"]), "⏳ *Fetching comment sheet*")
        self.assertTrue(self.media(out[1:]))
        self.assertIn("Not in yet", self.caption(out[1]))

    def test_nothing_found_is_one_not_found_card(self):
        self.remake({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail()
        n = len(self.dry())
        self.ask("fresh cover page of MAT-LAN-0050")
        self.p.wait_on_demand()
        out = self.dry()[n:]
        self.assertEqual(len(out), 1, [o["payload"]["message"] for o in out])
        self.assertIn("not found*", head(out[0]["payload"]["message"]))
        self.assertEqual(self.media(out), [])

    def test_nothing_found_when_slow_is_one_interim_and_one_not_found_card(self):
        out, _ = self.serve_slow("fresh cover page of MAT-LAN-0050")
        self.assertEqual(len(out), 2, [o["payload"]["message"] for o in out])
        self.assertEqual(head(out[0]["payload"]["message"]), "⏳ *Fetching fresh cover sheet*")
        self.assertIn("not found*", head(out[1]["payload"]["message"]))

    KINDS = (("fresh cover page of MAT-LAN-0050", "fresh cover sheet"),
             ("comment sheet of MAT-LAN-0050", "comment sheet"),
             ("commented copy of MAT-LAN-0050", "commented cover sheet"),
             ("full submittal of MAT-LAN-0050", "full submittal"),
             ("received copy of MAT-LAN-0050", "commented cover sheet"),
             ("send me the submittal MAT-LAN-0050", "submittal"))

    def one_kind(self, text, kind):
        """Every kind of file ask: ONE interim card that names what is fetched, then ONE result (here: not found)."""
        out, _ = self.serve_slow(text, hold=0.15)
        self.assertEqual(len(out), 2, (text, [self.caption(o) for o in out]))
        first = out[0]["payload"]["message"]
        self.assertEqual(head(first), f"⏳ *Fetching {kind}*")
        self.assertFalse(any("Still looking" in self.caption(o) for o in out))
        self.assertEqual(sum(head(self.caption(o)).startswith("⏳") for o in out), 1)
        self.assertIn("not found*", head(out[1]["payload"]["message"]))

    def test_an_interim_is_never_sent_after_the_result(self):
        self.remake({"gmail_fetch": True})
        self.p.od_progress_s = 4                 # longer than the lookup takes on a busy PC
        self.p.tx_fetcher = self.fake_mail(with_pdf=True)
        n = len(self.dry())
        self.ask("fresh cover page of MAT-LAN-0050")
        self.p.wait_on_demand()
        time.sleep(4.2)                                                        # the timer would have fired by now
        out = self.dry()[n:]
        self.assertEqual(len(out), 1, [self.caption(o) for o in out])
        self.assertTrue(self.media(out))


for _i, (_text, _kind) in enumerate(TestOneMessagePerEvent.KINDS):
    setattr(TestOneMessagePerEvent, f"test_kind_{_i}_{_kind.replace(' ', '_')}_has_one_interim_and_one_result",
            (lambda text, kind: lambda self: self.one_kind(text, kind))(_text, _kind))
del _i, _text, _kind
for _name in [n for n in dir(T0.TestPilot) if n.startswith("test")]:       # keep the fixtures, drop the inherited tests
    for _cls in (_Base, TestPageCountCard, TestOneMessagePerEvent):
        if _name not in _cls.__dict__:
            setattr(_cls, _name, None)
del _name, _cls


if __name__ == "__main__":
    unittest.main()
