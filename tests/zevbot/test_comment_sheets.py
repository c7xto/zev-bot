"""A commented copy is the cover AND its comment sheet(s); a file request is read from a quote, a "yes", a spaced or
short reference (owner, live 18 Nov 01:10: "give a full copy with a comment sheet", "yes this", "PRQ QQQ 009 FULL
COMMENT SHEET" all went to the chat model, which said it cannot send files). SYNTHETIC data only."""
from __future__ import annotations

import base64
import json
import re
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

import pymupdf

from zevbot import coversheet as CS
from zevbot import housestyle as HS
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0
from tests.zevbot.helpers import OWNER
from tests.zevbot.test_transmittals import ROWS, make_form, make_index

REF = ("MAT", "LAN", 16)
FULL16 = "HVP-PLAZA-MAT-LAN-NGB-KES-0016"
SHEET_TEXT = "ENGINEER'S COMMENT SHEET  Status: Conditional Approval  1. Submit the test certificates.  Page 1 of 1"


def add_page(path: Path, text: str) -> Path:
    doc = pymupdf.open(str(path))
    p = doc.new_page(width=595, height=842)
    p.insert_text((60, 80), "Project: Harbour View Block C   Subject: Example submittal", fontsize=9)
    p.insert_text((60, 110), text, fontsize=9)
    doc.saveIncr()
    doc.close()
    return path


def make_return(path: Path, rev: int = 1, sheet: bool = True) -> Path:
    """The consultant's return as one PDF: the stamped cover, then its comment sheet page."""
    make_form(path, FULL16, rev, "commented")
    if sheet:
        add_page(path, SHEET_TEXT)
    return path


def make_sheet_only(path: Path, pages: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for i in range(pages):
        p = doc.new_page(width=595, height=842)
        p.insert_text((60, 80), "ENGINEER'S COMMENT SHEET  " + f"Page {i + 1} of {pages}  1. Provide the samples.",
                      fontsize=9)
    doc.save(str(path))
    doc.close()
    return path


def pages_of(path) -> int:
    with pymupdf.open(str(path)) as d:
        return d.page_count


class TestCaching(unittest.TestCase):
    """A: where the comment sheets come from."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-cs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = {"paths": {"gmail_index": str(make_index(self.tmp / "idx.sqlite", ROWS))}}
        self.cache = TX.Cache(self.tmp / "cache")

    def have(self, rev=1):
        return self.cache.sheets(REF).get(rev, {})

    def test_the_comment_page_after_a_commented_cover_is_cached_with_it(self):
        root = self.tmp / "dc" / "MAT" / FULL16 / "R1"
        make_return(root / f"{FULL16}_01 CS.pdf")
        c = TX.scan(self.cache, [str(self.tmp / "dc")], TX.EXCLUDE_DEFAULT, self.cfg)
        self.assertEqual((c["cached_commented"], c["cached_comment_sheet"]), (1, 1))
        have = self.have()
        self.assertEqual(pages_of(have[CS.COMMENTED]["path"]), 1)                    # the cover alone
        self.assertEqual(pages_of(have[TX.COMMENT]["path"]), 1)                      # and the comment sheet page
        self.assertEqual(have[TX.COMMENT]["basis"], "classifier")
        with pymupdf.open(str(have[TX.COMMENT]["path"])) as d:
            self.assertIn("COMMENT SHEET", d[0].get_text())

    def test_a_return_without_a_comment_page_caches_no_sheet(self):
        make_return(self.tmp / "dc" / "MAT" / FULL16 / "R1" / f"{FULL16}_01 CS.pdf", sheet=False)
        TX.scan(self.cache, [str(self.tmp / "dc")], TX.EXCLUDE_DEFAULT, self.cfg)
        self.assertNotIn(TX.COMMENT, self.have())

    def test_a_comment_sheet_filed_on_its_own_is_cached_by_its_name(self):
        root = self.tmp / "dc" / "MAT" / FULL16 / "R1"
        make_return(root / f"{FULL16}_01 Commented.pdf", sheet=False)                 # "Commented" is the cover
        make_sheet_only(root / f"{FULL16}_01 Comment Sheet.pdf", pages=2)
        c = TX.scan(self.cache, [str(self.tmp / "dc")], TX.EXCLUDE_DEFAULT, self.cfg)
        self.assertEqual((c["cached_commented"], c["cached_comment_sheet"]), (1, 1))
        self.assertEqual(pages_of(self.have()[TX.COMMENT]["path"]), 2)

    def test_a_cover_cached_before_comment_sheets_existed_is_judged_again(self):
        path = make_return(self.tmp / "dc" / "MAT" / FULL16 / "R1" / f"{FULL16}_01 CS.pdf")
        TX.scan(self.cache, [str(self.tmp / "dc")], TX.EXCLUDE_DEFAULT, self.cfg)
        con = sqlite3.connect(str(self.cache.db_path))
        con.execute("delete from sheets where kind=?", (TX.COMMENT,))
        con.execute("update seen set version=?", (CS.VERSION,))                         # the old build's row
        con.commit()
        con.close()
        self.assertNotIn(TX.COMMENT, self.have())
        c = TX.scan(self.cache, [str(self.tmp / "dc")], TX.EXCLUDE_DEFAULT, self.cfg)
        self.assertEqual(c["cached_comment_sheet"], 1)                                   # found now
        again = TX.scan(self.cache, [str(self.tmp / "dc")], TX.EXCLUDE_DEFAULT, self.cfg)
        self.assertEqual((again["skipped_seen"], again["cached_comment_sheet"]), (1, 0))  # and not judged a third time
        self.assertTrue(path.exists())

    def test_parts_a_better_source_replaces_a_worse_one_never_the_reverse(self):
        a = make_sheet_only(self.tmp / "a.pdf").read_bytes()
        self.assertTrue(self.cache.put_comment(REF, 1, a, 1, TX.RANK_LOCAL, "x1", 1.0, part="0"))
        self.assertTrue(self.cache.put_comment(REF, 1, a, 1, TX.RANK_LOCAL, "x2", 1.0, part="0"))
        self.assertEqual([k for k in TX.COMMENT_KINDS if k in self.have()], ["comment_sheet", "comment_sheet_2"])
        self.assertTrue(self.cache.put_comment(REF, 1, a, 1, TX.RANK_LOCAL, "x1", 1.0, part="0"))      # its own slot again
        self.assertTrue(self.cache.put_comment(REF, 1, a, 1, TX.RANK_MAIL, "m", 1.0, part="0"))   # mail wins
        self.assertEqual(TX.comment_keys(self.have()), ["comment_sheet"])
        self.assertFalse(self.cache.put_comment(REF, 1, a, 1, TX.RANK_SENT, "x3", 1.0, part="0"))  # never adds to it

    def test_the_return_mail_gives_the_cover_its_pages_and_a_separate_comment_sheet(self):
        cache = TX.Cache(self.tmp / "mailcache")
        cache.queue_fetch(REF, 1)
        both = make_return(self.tmp / "m1.pdf").read_bytes()
        alone = make_sheet_only(self.tmp / "m2.pdf", pages=1).read_bytes()
        drawing = make_form(self.tmp / "m3.pdf", FULL16, 1, "letter").read_bytes()

        def fetch(full, key, rev, **kw):
            return {"attachments": [], "links": [], "returned": [
                (f"{FULL16}_01 CS.pdf", both), (f"{FULL16}_01 Comment Sheet.pdf", alone),
                (f"{FULL16}_01 Attachment.pdf", drawing)]}
        c = TX.process_mail_queue(cache, self.cfg, fetch, cap=1)
        have = cache.sheets(REF)[1]
        self.assertEqual(c["cached_comment_sheet"], 2)
        self.assertEqual(TX.comment_keys(have), ["comment_sheet", "comment_sheet_2"])
        self.assertIn(CS.COMMENTED, have)
        self.assertEqual({have[k]["source"] for k in TX.COMMENT_KINDS if k in have}, {"mail_return"})

    def test_the_mail_filter_keeps_a_comment_sheet_without_a_reference_in_its_name_only_from_the_return(self):
        pdf = base64.b64encode(make_sheet_only(self.tmp / "s.pdf").read_bytes()).decode()
        text = json.dumps([{"filename": "Comment Sheet.pdf", "data": pdf}, {"filename": "Price list.pdf", "data": pdf},
                           {"filename": "HVP-PLAZA-MAT-LAN-NGB-KES-0017_01 Comment Sheet.pdf", "data": pdf}])
        kept = TX._attachments_in(text, "MAT-LAN-0016", 1, phase="return")
        self.assertEqual([n for n, _d in kept], ["Comment Sheet.pdf"])                  # not another ref, not a price list
        self.assertEqual(TX._attachments_in(text, "MAT-LAN-0016", 1, phase="sent"), [])


class TestRequestReading(unittest.TestCase):
    """C / E: what counts as a file request, and which reference it names."""

    def test_the_live_phrasings_and_short_references(self):
        cases = {"PRQ QQQ 009 FULL COMMENT SHEET": (("PRQ", "QQQ", 9), TX.FULL),
                 "prq-qqq-9 comment sheet": (("PRQ", "QQQ", 9), TX.COMMENT),
                 "PRQ-QQQ-0009 Rev 3 commented copy": (("PRQ", "QQQ", 9), "commented"),
                 "send me the full copy with comment sheet of HVP-PLAZA-PRQ-QQQ-NGB-KES-0009 Rev 03":
                     (("PRQ", "QQQ", 9), TX.FULL),
                 "comment sheet of MAT 16": (("MAT", None, 16), TX.COMMENT),
                 "full copy MT-LAN-16": (("MAT", "LAN", 16), TX.FULL),
                 "commented copy with comment sheet PRQ QQQ 9": (("PRQ", "QQQ", 9), "commented"),
                 "give a full copy with a comment sheet": (None, TX.FULL)}
        for text, (spec, kind) in cases.items():
            r = TX.parse_request(text, allow_noref=True)
            self.assertIsNotNone(r, text)
            self.assertEqual((r.spec, r.kind), (spec, kind), text)
        self.assertEqual(TX.parse_request("PRQ-QQQ-0009 Rev 3 commented copy").rev, 3)
        self.assertEqual(TX.parse_request("HVP-PLAZA-PRQ-QQQ-NGB-KES-0009 Rev 03 full copy").rev, 3)
        self.assertIsNone(TX.parse_request("give a full copy with a comment sheet"))     # no reference: only with a quote
        self.assertEqual(TX.parse_request("نسخة كاملة مع ورقة الملاحظات PRQ-QQQ-0009").kind, TX.FULL)

    def test_questions_instructions_and_other_flows_are_not_requests(self):
        for text in ("PRQ QQQ 9", "PRQ QQQ 9 status", "what is the comment sheet of PRQ QQQ 9",
                     "MAT-LAN-0016 transmittal comments", "send me a copy of SD-LAN-0043",
                     "the comment sheet of PRQ QQQ 9 is wrong", "full copy of PRQ QQQ 9 and MAT LAN 16",
                     "comment sheet PRQ QQQ 9 rev 1 and rev 2", "full and fresh copy of PRQ QQQ 9",
                     "was the full copy of PRQ QQQ 9 sent", "please fix the comment sheet of PRQ QQQ 9"):
            self.assertIsNone(TX.parse_request(text, allow_noref=True), text)

    def test_the_strict_parser_is_unchanged(self):
        self.assertIsNone(TX.parse("PRQ QQQ 009 FULL COMMENT SHEET"))
        self.assertIsNotNone(TX.parse("full submittal of MAT-LAN-0016"))

    def test_short_yes_words(self):
        for t in ("yes", "Yes this", "ok", "OK please", "send it", "go ahead", "yes please", "نعم", "تمام", "ايوه ارسل"):
            self.assertTrue(TX.is_yes(t), t)
        for t in ("yes the pump is on site", "no", "this", "send me MAT-LAN-0016", "ok but with rev 1", "", "نعم هذا خطأ"):
            self.assertFalse(TX.is_yes(t), t)

    def test_proposals_are_only_what_the_bot_stored_matched_whole_and_used_once(self):
        tmp = Path(tempfile.mkdtemp(prefix="zevbot-pr-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        clock = [1000.0]
        pr = TX.Proposals(tmp / "p.json", clock=lambda: clock[0])
        ask = TX.TxAsk("en", REF, 1, TX.FULL, False)
        sent = TX.confirm_text("en", TX.FULL, FULL16, 1, "A title")
        pr.put("k", ask, sent)
        for free in ("send this: full copy with comment sheet of MAT-LAN-0016", TX.ask_reference_text("en"),
                     sent[:60], sent[:-3], f"Commented cover sheet · {FULL16} Rev 1 · Code B\nA title"):
            self.assertIsNone(pr.find("k", free), free)                                 # free text, a prefix: never
        entry, got = pr.find("k", sent)
        self.assertEqual(got, ask)
        self.assertEqual(TX.Proposals(tmp / "p.json", clock=lambda: clock[0]).find("k", sent)[1], ask)   # a restart
        self.assertIsNone(pr.find("other chat", sent))
        pr.consume("k", entry)
        self.assertIsNone(pr.find("k", sent))                                           # used once
        pr.put("k", ask, sent, mid="ID1")
        self.assertEqual(pr.find("k", "the bridge stored other text", "ID1")[1], ask)   # by the sent message id
        self.assertIsNone(pr.find("k", "the bridge stored other text", "ID2"))
        clock[0] += 25 * 3600
        self.assertIsNone(pr.find("k", sent))                                           # 24 hours

    def test_a_damaged_proposals_file_is_empty_not_a_crash(self):
        tmp = Path(tempfile.mkdtemp(prefix="zevbot-pr-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "p.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(TX.Proposals(tmp / "p.json").find("k", "x"))

    def test_a_quote_of_another_chat_is_never_read(self):
        from tests.zevbot.helpers import SECOND
        from tests.zevbot.test_jobs_inbox import db_ts
        from zevbot.quotes import last_from_me, quoted_message
        tmp = Path(tempfile.mkdtemp(prefix="zevbot-q-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        db = tmp / "messages.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, "
                    "reply_to_sender_jid TEXT, PRIMARY KEY (id, chat_jid))")
        now = 1_800_000_000.0
        rows = [("B1", SECOND, "Send this? full copy", 1, None), ("U1", OWNER, "yes", 0, "B1"),
                ("B2", OWNER, "Send this? comment sheet", 1, None), ("U2", OWNER, "yes", 0, "B2")]
        for mid, chat, content, me, reply in rows:
            con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, "
                        "filename, reply_to_message_id) VALUES (?,?,?,?,?,?,?,?,?)",
                        (mid, chat, "x", content, db_ts(now - 10), me, "", "", reply))
        con.commit()
        con.close()
        self.assertIsNone(quoted_message(db, OWNER, "U1", now))                         # B1 is in another chat
        self.assertEqual(quoted_message(db, OWNER, "U2", now)["id"], "B2")              # the same chat reads
        self.assertIsNone(quoted_message(db, SECOND, "U2", now))                        # and not from the other one
        self.assertEqual(last_from_me(db, SECOND, now)["id"], "B1")
        self.assertIsNone(last_from_me(db, "000000000077@s.whatsapp.net", now))        # a chat with no bot message

    def test_the_ocr_of_a_scan_stops_at_its_time_budget(self):
        doc = pymupdf.open()
        for _ in range(5):
            doc.new_page(width=595, height=842)                                         # blank pages: no text layer
        path = self.tmp_pdf = Path(tempfile.mkdtemp(prefix="zevbot-ocr-")) / "scan.pdf"
        self.addCleanup(shutil.rmtree, path.parent, True)
        doc.save(str(path))
        doc.close()
        calls, now = [], [0.0]

        def ocr(_img):
            calls.append(1)
            now[0] += 10.0                                                              # each page "takes" ten seconds
            return [[[(0, 0), (80, 0), (80, 10), (0, 10)], "ENGINEER'S COMMENT SHEET Page 1 of 5", 0.9]], None
        found = TX.comment_pages(str(path), -1, 5, ocr=ocr, budget_s=25.0, clock=lambda: now[0])
        self.assertEqual(found, [0, 1, 2])                                              # what was read in time is kept
        self.assertEqual(len(calls), 3, calls)                                          # pages at 0, 10, 20 s; then stop

    def test_bench_cases_agree(self):
        path = Path(__file__).resolve().parents[2] / "bench" / "cases" / "transmittals.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            c = json.loads(line)
            if "comment_sheet_request" in c["tags"]:
                self.assertIsNotNone(TX.parse_request(c["text"], allow_noref=True), c["id"])
            if "not_transmittal_request" in c["tags"]:
                self.assertIsNone(TX.parse_request(c["text"], allow_noref=True), c["id"])


def house(case: unittest.TestCase, msg: str, *, rows: tuple = (), footer: str = "", numbered: bool = False,
          max_chars: int = 1000) -> list[str]:
    """The bot's house style of a message (zevbot/housestyle.py): a bold heading with one emoji, then only labelled
    rows, numbered picks and an italic footer; the rows asked for are there, whole, on their own lines."""
    case.assertEqual(HS.problems(msg, max_chars), [], msg)
    lines = msg.splitlines()
    for r in rows:
        case.assertIn(r, lines)
    if footer:
        case.assertEqual(lines[-1], footer, msg)
    if numbered:
        case.assertRegex(msg, r"(?m)^1\. \*")
    return lines


def head(msg: str) -> str:
    return msg.splitlines()[0]


class TestOnTheChat(T0.TestPilot):
    """A-E through the pilot (the live conversation of 18 Nov replayed)."""
    TITLE = T0.LONG_TITLE

    def setUp(self):
        super().setUp()
        self.topic_rows_db()
        self.sheet = make_sheet_only(self.tmp / "sheet.pdf").read_bytes()

    def remake(self, tx=None):
        self.make(tx)
        self.p.messages_db = self.msgdb

    def add_sheets(self, n=1, in_full=False):
        for i in range(n):
            self.cache.put_comment(REF, 1, self.sheet, 1, TX.RANK_LOCAL, "s", 1.0, part=str(i),
                                   basis="in_full" if in_full else "classifier")

    def full_returned(self):
        p = make_form(self.tmp / "fr.pdf", FULL16, 1, "commented", extra_pages=3)
        self.cache.put(REF, 1, TX.FULL_RETURNED, p.read_bytes(), 4, TX.RANK_LOCAL, str(p), p.stat().st_mtime)

    def msgs(self, out):
        return [o["payload"]["message"] for o in out]

    def test_a_commented_copy_is_the_cover_and_its_comment_sheets(self):
        self.add_sheets(2)
        out = self.ask("commented cover sheet of MAT-LAN-0016")
        m = self.msgs(out)
        self.assertEqual([o["class"] for o in out], ["request"] * 3, out)
        self.assertIn("*Commented cover sheet*", head(m[0]))
        self.assertIn("*Comment sheet*", head(m[1]))
        self.assertIn(f"\U0001F4C4 *Ref:* {FULL16} Rev 1", m[1].splitlines())
        self.assertIn("• *Part:* 1 of 2", m[1].splitlines())
        self.assertIn("• *Part:* 2 of 2", m[2].splitlines())
        self.assertIn("• *Title:* " + self.TITLE, m[1].splitlines())
        self.assertIn("(Code B)", m[1])
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.model.calls, [])

    def test_the_comment_sheet_alone_and_the_full_copy(self):
        self.add_sheets(1)
        self.full_returned()
        out = self.ask("comment sheet of MAT-LAN-0016")                                 # sheet only
        self.assertEqual(len(out), 1)
        self.assertIn("*Comment sheet*", head(self.msgs(out)[0]))
        out = self.ask("MAT LAN 16 FULL COMMENT SHEET")   # full + its comment sheet
        m = self.msgs(out)
        self.assertEqual(len(out), 2, m)
        self.assertIn("*Full submittal (as returned, with comments)*", head(m[0]))
        self.assertIn("*Comment sheet*", head(m[1]))
        self.assertEqual(self.model.calls, [])

    def test_a_full_copy_that_already_holds_its_comment_pages_sends_them_once(self):
        self.add_sheets(1, in_full=True)
        self.full_returned()
        out = self.ask("full copy of MAT-LAN-0016 with comment sheet")
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertIn("*Full submittal (as returned", head(self.msgs(out)[0]))

    def server(self, with_sheet=True):
        root = self.tmp / "share" / "4. SUBMITTALS"
        make_return(root / "MAT" / f"{FULL16} Irrigation" / "R1" / f"{FULL16}_01 CS.pdf", sheet=with_sheet)
        return root

    def test_a_cover_without_its_sheet_looks_for_it_on_the_server_then_sends_both(self):
        root = self.server()
        self.remake({"server_roots": [str(root)]})
        n = len(self.dry())
        self.ask("commented cover sheet of MAT-LAN-0016")
        self.p.wait_on_demand()
        out = self.dry()[n:]
        m = self.msgs(out)
        self.assertEqual(head(m[0]), "\u23f3 *Fetching comment sheet*")
        self.assertIn(f"*Ref:* {FULL16} Rev 1", m[0])
        self.assertEqual([o.get("class") for o in out[1:]], ["request", "request"], m)
        self.assertIn("*Commented cover sheet*", head(m[1]))
        self.assertIn("*Comment sheet*", head(m[2]))
        self.assertIn("• *Part:* 1 page", m[2].splitlines())
        self.assertIn(TX.COMMENT, TX.Cache(self.cache_dir).sheets(REF)[1])

    def full_as_submitted(self):
        p = make_form(self.tmp / "fs.pdf", FULL16, 1, "signed", extra_pages=3)
        self.cache.put(REF, 1, TX.FULL, p.read_bytes(), 4, TX.RANK_LOCAL, str(p), p.stat().st_mtime)

    def test_a_generic_submittal_ask_says_fetching_submittal_and_names_the_copies(self):
        """Live 23 Nov: "send me the submittal X" answered "Fetching comment sheet" and then sent two files."""
        root = self.server()
        self.remake({"server_roots": [str(root)]})
        self.full_as_submitted()
        n = len(self.dry())
        self.ask("send me the submittal MAT-LAN-0016")
        self.p.wait_on_demand()
        m = self.msgs(self.dry()[n:])
        self.assertEqual(head(m[0]), "⏳ *Fetching submittal*")
        self.assertIn("*Copies:* commented cover sheet + comment sheet + full submittal", " ".join(m[0].splitlines()))
        self.assertIn(f"*Ref:* {FULL16} Rev 1", m[0])

    def memory_text(self):
        from tests.zevbot.helpers import OWNER
        return self.p.memory.summary(OWNER, self.p.role_fn(OWNER, self.p.cfg))

    def test_the_chat_memory_never_says_still_looking_once_the_lookup_has_delivered(self):
        """Live 23 Nov: a BOQ card said "Still looking for ... It'll follow" a minute after both files had been sent,
        and used the short reference. The memory the model reads must come from the live state, with the full ref."""
        root = self.server()
        self.remake({"server_roots": [str(root)]})
        self.full_as_submitted()
        self.ask("send me the submittal MAT-LAN-0016")
        self.p.wait_on_demand()
        mem = self.memory_text()
        self.assertIn("delivered", mem)
        self.assertNotIn("requested", mem)
        self.assertNotIn("looking", mem.lower())
        self.assertIn(FULL16, mem)                                   # the full reference, never the short MAT-LAN-0016

    def test_a_lookup_that_is_really_running_is_shown_as_looking_and_only_while_it_runs(self):
        import threading
        from tests.zevbot.helpers import OWNER
        self.p._od_lock, self.p._od_inflight = threading.Lock(), {(OWNER, "MAT-LAN-0016", 1, "all")}
        self.p._mem(OWNER, ref_key="MAT-LAN-0016", rev=1, kind="all copies", state="looking up: all copies")
        self.assertIn("looking up", self.memory_text())
        self.p._od_inflight.clear()                                  # the job ended without telling the memory
        self.assertNotIn("looking up", self.memory_text())

    def test_a_lookup_for_another_reference_is_not_this_topics_lookup(self):
        import threading
        from tests.zevbot.helpers import OWNER
        self.p._od_lock, self.p._od_inflight = threading.Lock(), {(OWNER, "MAT-LAN-0099", 1, "all")}
        self.p._mem(OWNER, ref_key="MAT-LAN-0016", rev=1, kind="all copies", state="looking up: all copies")
        self.assertNotIn("looking up", self.memory_text())

    def test_a_long_state_is_not_cut_mid_word(self):
        from tests.zevbot.helpers import OWNER
        st = "delivered: commented cover sheet + comment sheet + full submittal (as returned)"
        self.p._mem(OWNER, ref_key="MAT-LAN-0016", rev=1, kind="all copies", state=st)
        self.assertIn(st, self.memory_text())

    def test_no_comment_sheet_anywhere_is_said_once_in_the_house_style_and_not_looked_for_again(self):
        root = self.server(with_sheet=False)
        self.remake({"server_roots": [str(root)]})
        n = len(self.dry())
        self.ask("commented cover sheet with comment sheet of MAT-LAN-0016")
        self.p.wait_on_demand()
        m = self.msgs(self.dry()[n:])
        self.assertEqual(len(m), 2, m)                              # getting, then the cover: the missing sheet is in its caption
        self.assertEqual(head(m[0]), "\u23f3 *Fetching comment sheet*")
        lines = m[1].splitlines()
        self.assertEqual(head(m[1]), "\U0001F4EC *Commented cover sheet*")
        self.assertIn(f"\U0001F4C4 *Ref:* {FULL16} Rev 1", lines)
        self.assertIn("• *Comment sheet:* Not in yet (checked the office server (MAT))", lines)   # where it looked, exactly
        self.assertNotIn("Sent:", m[1])
        self.assertEqual(self.p.style_problems, [])
        n = len(self.dry())
        out = self.ask("commented cover sheet with comment sheet of MAT-LAN-0016")      # the next time: no lookup
        self.assertEqual(len(out), 1, self.msgs(out))                                   # the cover alone, same caption row
        self.assertIn("• *Comment sheet:* Not in yet", self.msgs(out)[0])

    def test_the_comment_sheet_alone_when_there_is_none_is_the_same_honest_line(self):
        root = self.server(with_sheet=False)
        self.remake({"server_roots": [str(root)]})
        n = len(self.dry())
        self.ask("comment sheet of MAT-LAN-0016")
        self.p.wait_on_demand()
        m = self.msgs(self.dry()[n:])
        self.assertEqual(head(m[0]), "\u23f3 *Fetching comment sheet*")
        self.assertIn(f"*Ref:* {FULL16} Rev 1", m[0])
        house(self, m[1], rows=(f"\U0001F4C4 *Ref:* {FULL16} Rev 1",))
        self.assertNotIn("*Sent:*", m[1])

    def test_a_cover_that_says_to_see_the_attached_sheet_is_honest_without_any_lookup(self):
        p = make_form(self.tmp / "refer.pdf", FULL16, 1, "commented")
        doc = pymupdf.open(str(p))
        doc[0].insert_text((60, 700), "Refer to the attached comment sheet.", fontsize=8)
        doc.saveIncr()
        doc.close()
        self.cache.put(REF, 1, CS.COMMENTED, p.read_bytes(), 1, TX.RANK_MAIL, str(p), 5.0)
        out = self.ask("commented cover sheet of MAT-LAN-0016")
        m = self.msgs(out)
        self.assertEqual(len(m), 1, m)                                                  # the cover, its caption says it
        self.assertIn("• *Comment sheet:* The cover refers to an attached comment sheet; it is not in my cache",
                      m[0].splitlines())

    # ---- C: the quote
    def caption_message(self, rev=1):
        rec = {"ref": FULL16, "title": self.TITLE, "status": "B", "returned": "2026-06-19", "type": "MAT"}
        return self.bot_said(TX.caption(CS.COMMENTED, rec, REF, rev, "en"))

    def test_a_swipe_reply_to_the_pdf_gets_its_reference_and_revision(self):
        """Live 18 Nov: 'give a full copy with a comment sheet' quoting the PDF answered 'I can only send files when
        the message names the reference'."""
        self.add_sheets(1)
        self.full_returned()
        out = self.ask_quoting("give a full copy with a comment sheet", self.caption_message())
        m = self.msgs(out)
        self.assertEqual(len(out), 2, m)
        self.assertIn("*Full submittal (as returned", head(m[0]))
        self.assertIn(f"*Ref:* {FULL16} Rev 1", m[0])
        self.assertIn("*Comment sheet*", head(m[1]))
        self.assertEqual(self.model.calls, [])

    def test_a_quoted_document_with_no_caption_still_names_its_file(self):
        self.add_sheets(1)
        con = sqlite3.connect(self.msgdb)
        con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename) "
                    "VALUES (?,?,?,?,?,?,?,?)", ("DOC1", OWNER, "000000000001", "", self.db_ts(self.clock.t - 2), 1,
                                                  "document", f"{FULL16} Rev 01 Commented.pdf"))
        con.commit()
        con.close()
        out = self.ask_quoting("comment sheet", "DOC1")
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertIn("*Comment sheet*", head(self.msgs(out)[0]))

    def test_a_quote_of_another_chat_is_never_read(self):
        from tests.zevbot.helpers import SECOND
        self.add_sheets(1)
        self.put_row("OTHER", SECOND, TX.caption(CS.COMMENTED, {"ref": FULL16, "type": "MAT"}, REF, 1, "en"), True)
        self.put_row("TQ", OWNER, "comment sheet", False, reply_to="OTHER")
        out = self.ask("comment sheet")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F4CE *Which submittal?*")

    # ---- D: yes
    def propose(self, text="full copy with comment sheet", card=None, card_back=30):
        """The bot's "Send this?" prompt, as the bridge stores it; -> (the prompt, its message id)."""
        self.bot_said(card or f"*{FULL16}*\n{self.TITLE}\nRev 1 · Returned (Code B)", ts_back=card_back)
        prompt = self.propose_text = self.msgs(self.ask(text))[0]
        self.assertTrue(prompt.startswith("\U0001F4CE *Send this?*"), prompt)
        return prompt, self.bot_said(prompt, ts_back=2)

    def test_yes_to_the_bot_s_own_proposal_does_it_once(self):
        """Live 18 Nov: 'yes this' to a suggested full copy with comment sheet was refused."""
        self.add_sheets(1)
        self.full_returned()
        _prompt, mid = self.propose()
        out = self.ask_quoting("yes this", mid)
        self.assertEqual(len(out), 2, self.msgs(out))
        self.assertIn("*Full submittal (as returned", head(self.msgs(out)[0]))
        self.assertEqual(self.model.calls, [])
        self.ask_quoting("yes this", mid)                                               # the same prompt again: used up
        self.assertEqual(len(self.model.calls), 1)

    def test_a_yes_right_after_it_works_once_a_late_one_does_not(self):
        self.add_sheets(1)
        self.propose("comment sheet")
        out = self.ask("ok")
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertIn("*Comment sheet*", head(self.msgs(out)[0]))
        self.caption_message()                                                          # what the bot sent is its last message now
        self.ask("ok")
        self.assertEqual(len(self.model.calls), 1)                                      # a second yes is only a yes
        self.propose("comment sheet")
        self.clock.t += 400                                                             # over five minutes later
        self.ask("yes")
        self.assertEqual(len(self.model.calls), 2)

    def test_a_yes_after_an_example_or_a_chat_answer_does_nothing(self):
        """Review H1: the example line of 'Which submittal?' and any chat text must never be read as a proposal."""
        self.add_sheets(1)
        self.full_returned()
        ask_text = TX.ask_reference_text("en")
        said = self.bot_said(ask_text)
        self.ask_quoting("yes", said)
        self.ask("yes")                                                                 # right after it, no quote
        self.assertEqual(len(self.model.calls), 2)
        said = self.bot_said(f"Sure. Send this: full copy with comment sheet of {FULL16}")    # the chat model's own words
        self.ask_quoting("yes this", said)
        self.ask("yes")
        self.assertEqual(len(self.model.calls), 4)
        self.assertEqual([o for o in self.dry() if o.get("class") == "request"], [])    # nothing was ever sent

    def test_a_swipe_yes_to_an_old_proposal_never_sends_a_newer_one_with_the_same_start(self):
        """Review H2: the first 60 characters of two prompts match; only the quoted one may run."""
        rows = list(ROWS) + [("HVP-PLAZA-MAT-LAN-NGB-KES-0042", "MAT-LAN-0042", "MAT", "LAN", "Quillcell material", 1,
                              "2026-09-01", "2026-09-10", "C")]
        self.index = make_index(self.tmp / "h2.sqlite", rows)
        self.remake()
        self.add_sheets(1)
        pa, mid_a = self.propose()
        pb, mid_b = self.propose(card=f"*HVP-PLAZA-MAT-LAN-NGB-KES-0042*\nQuillcell material\nRev 1 · Returned (Code C)", card_back=1)
        self.assertEqual(" ".join(pa.split())[:60], " ".join(pb.split())[:60])
        out = self.ask_quoting("yes", mid_a)
        joined = " ".join(self.msgs(out))
        self.assertIn(FULL16, joined)
        self.assertNotIn("0042", joined)
        out = self.ask_quoting("yes", mid_b)                                            # B is still its own, valid proposal
        self.assertIn("0042", " ".join(self.msgs(out)))

    def test_a_proposal_survives_a_restart(self):
        self.add_sheets(1)
        self.full_returned()
        _prompt, mid = self.propose()
        self.remake()                                                                   # a new pilot, the same state dir
        out = self.ask_quoting("yes", mid)
        self.assertEqual(len(out), 2, self.msgs(out))
        self.assertEqual(self.model.calls, [])

    def test_a_yes_to_a_delivered_file_or_a_user_message_does_nothing(self):
        self.add_sheets(1)
        cap = self.caption_message()
        self.ask_quoting("yes", cap)
        self.assertEqual(len(self.model.calls), 1)
        self.put_row("MINE", OWNER, "comment sheet of MAT-LAN-0016", False)
        self.ask_quoting("yes", "MINE")
        self.assertEqual(len(self.model.calls), 2)

    def test_a_bare_request_after_a_card_is_confirmed_with_send_this_and_a_yes(self):
        self.add_sheets(1)
        self.full_returned()
        self.bot_said(f"*{FULL16}*\n{self.TITLE}\nRev 1 · Returned (Code B)", ts_back=30)
        out = self.ask("full copy with comment sheet")
        lines = house(self, self.msgs(out)[0], footer="_Reply yes to send it._",
                      rows=(f"\U0001F4C4 *Ref:* {FULL16} (latest revision)", "• *Title:* " + self.TITLE))
        self.assertEqual(lines[1], "• *Kind:* Full copy with comment sheet")
        self.assertEqual(self.model.calls, [])
        self.bot_said(self.msgs(out)[0], ts_back=2)                                     # the bridge stores what we sent
        out = self.ask("yes")
        self.assertEqual(len(out), 2, self.msgs(out))
        self.assertIn("*Full submittal (as returned", head(self.msgs(out)[0]))

    def test_no_reference_anywhere_asks_which_submittal_never_the_model(self):
        out = self.ask("full copy with comment sheet")
        house(self, self.msgs(out)[0], footer="_Reply with the reference._")
        self.assertEqual(self.model.calls, [])

    # ---- E: the reference
    def test_spaced_and_short_references_reach_the_files_path(self):
        """Live 18 Nov: 'PRQ QQQ 009 FULL COMMENT SHEET' -> 'I can't send files from here'."""
        self.add_sheets(1)
        self.full_returned()
        for text in ("MAT LAN 016 FULL COMMENT SHEET", "mat-lan-16 full comment sheet", "MAT LAN 16 full copy",
                     "full copy of mat-lan-0016"):
            out = self.ask(text)
            self.assertEqual(len(out), 2, (text, self.msgs(out)))
            self.assertIn("*Full submittal (as returned", head(self.msgs(out)[0]), text)
        self.assertEqual(self.model.calls, [])

    def test_a_short_reference_that_fits_two_submittals_is_a_numbered_pick(self):
        rows = list(ROWS) + [("HVP-PLAZA-MAT-STR-NGB-KES-0016", "MAT-STR-0016", "MAT", "STR", "Rebar couplers", 0,
                              "2026-10-02", "", "UR")]
        self.index = make_index(self.tmp / "two.sqlite", rows)
        self.remake()
        p = make_form(self.tmp / "str.pdf", "HVP-PLAZA-MAT-STR-NGB-KES-0016", 0, "signed")
        self.cache.put(("MAT", "STR", 16), 0, CS.FRESH_SIGNED, p.read_bytes(), 1, TX.RANK_LOCAL, str(p), p.stat().st_mtime)
        out = self.ask("MAT 16 fresh copy")
        msg = self.msgs(out)[0]
        house(self, msg, numbered=True, footer="_Reply with the number._",
              rows=("• *Title:* " + self.TITLE, "• *Title:* Rebar couplers"))
        self.assertEqual(msg.splitlines()[0], "\U0001F50E *Submittals matching MAT 16*")
        self.assertIn("*MAT-LAN-0016*", msg)
        self.assertIn("*MAT-STR-0016*", msg)
        out = self.ask("2")                                                             # the pick remembers the kind
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertIn("*Fresh cover sheet (signed", head(self.msgs(out)[0]))
        self.assertIn("MAT-STR-NGB-KES-0016", self.msgs(out)[0])
        self.assertEqual(self.model.calls, [])

    def test_a_short_reference_nobody_has_is_one_clean_line(self):
        out = self.ask("PRQ 77 commented copy")
        house(self, self.msgs(out)[0], rows=("• *Search:* PRQ 77",))
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F50E *No submittal found*")
        self.assertEqual(self.model.calls, [])

    def test_the_other_roles_get_the_same_refusal_in_the_new_style_once_per_ten_minutes(self):
        from tests.zevbot.helpers import SECOND
        out = self.ask("MAT LAN 16 full comment sheet", who=SECOND)
        self.assertEqual(self.msgs(out), [TX.refused_text("en")])
        self.assertEqual(self.model.calls, [])
        self.ask("MAT LAN 16 full comment sheet", who=SECOND)                           # not told again: the old path
        self.assertEqual(len(self.model.calls), 1)
        self.clock.t += 11 * 60
        out = self.ask("MAT LAN 16 comment sheet", who=SECOND)
        self.assertEqual(self.msgs(out), [TX.refused_text("en")])

    def test_ordinary_chat_still_goes_to_the_model(self):
        self.ask("how many comment sheets did KESTREL return this week")
        self.ask("yes the pump is on site")
        self.assertEqual(len(self.model.calls), 2)


# the inherited TestPilot tests are run once, in their own module
for _name in dir(T0.TestPilot):
    if _name.startswith("test") and _name not in TestOnTheChat.__dict__:
        setattr(TestOnTheChat, _name, None)


if __name__ == "__main__":
    unittest.main()
