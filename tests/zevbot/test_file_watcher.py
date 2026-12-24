"""The file watcher (zevbot/watcher.py), owner request 24 Nov: "Please inform me when the comment sheet comes".

Live: the bot sent the full submittal and said "Comment sheet not found ... Ask again later"; the owner swipe-replied
"Please inform me when the comment sheet comes" and the chat model answered that it cannot set up alerts. Now:

  * the words (English, Arabic) register a watch from a swipe-reply, from plain text right after the card, or with the
    reference in the text; code answers, the chat model is never asked;
  * one bold-heading card confirms; a repeat is "Already watching"; a non-privileged sender gets one refusal;
  * the round finds the file the way the 'not found' path does (cache, then the office server) and sends it ONCE
    through the outbox with an arrival card, then the watch is done; nothing is sent while it is missing;
  * expiry is silent; cancel and list are one card each; a restart keeps the watches; Silent / Commands only hold the
    notification (the watch stays) and let it out when the mode does;
  * the responder's facts say it can alert.

Synthetic references, titles and ids only; no WhatsApp send, no network, no `claude -p`."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import coversheet as CS
from zevbot import responder as RS
from zevbot import transmittals as TX
from zevbot import watcher as FW
from tests.zevbot import test_transmittals as T0
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_comment_sheets import FULL16, make_return, make_sheet_only
from tests.zevbot.test_transmittals import make_form, make_index

REF54 = "HVP-PLAZA-SD-LAN-NGB-KES-0054"
REF61 = "HVP-PLAZA-SD-LAN-NGB-KES-0061"
R54, R61, R16 = ("SD", "LAN", 54), ("SD", "LAN", 61), ("MAT", "LAN", 16)
ROWS = list(T0.ROWS) + [
    (REF54, "SD-LAN-0054", "SD", "LAN", "Landscape grading plan", 0, "2026-10-01", "2026-11-24", "C"),
    (REF61, "SD-LAN-0061", "SD", "LAN", "Irrigation layout", 0, "2026-10-02", "2026-11-20", "B"),
    (REF61, "SD-LAN-0061", "SD", "LAN", "Irrigation layout", 1, "2026-11-21", "", "UR")]
ARRIVED = "\U0001F514 *Comment sheet arrived*"


class WatchCase(T0.MediaCase):
    make = T0.TestPilot.make
    ask = T0.TestPilot.ask
    put_row = T0.TestPilot.put_row
    bot_said = T0.TestPilot.bot_said
    ask_quoting = T0.TestPilot.ask_quoting

    def setUp(self):
        super().setUp()
        self.cache_dir = self.tmp / "tx"
        self.index = make_index(self.tmp / "index.sqlite", ROWS)
        self.cache = TX.Cache(self.cache_dir)
        self.model = T0._Model()
        self.sheet = make_sheet_only(self.tmp / "sheet.pdf").read_bytes()
        full = make_form(self.tmp / "f54.pdf", REF54, 0, "signed", extra_pages=2)       # the full submittal went out
        self.cache.put(R54, 0, TX.FULL, full.read_bytes(), 3, TX.RANK_LOCAL, str(full), full.stat().st_mtime)
        self.cache.mark_comment_checked(R54, 0, ("server", "mail"))                      # "looked, found none"
        self.remake()

    def remake(self, tx=None, extra=None):
        self.make(tx)
        if extra:
            self.p.cfg.update(extra)
        self.p.watcher.threaded = False
        self.p.watcher.sync_state = self.tmp / "dc_autosync.json"
        self.finish_setup()

    def finish_setup(self):
        import sqlite3
        self.msgdb = self.tmp / "messages.db"
        if not self.msgdb.exists():
            con = sqlite3.connect(self.msgdb)
            con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                        "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, "
                        "reply_to_sender_jid TEXT, PRIMARY KEY (id, chat_jid))")
            con.commit()
            con.close()
            from tests.zevbot.test_jobs_inbox import db_ts
            self.db_ts = db_ts
            self.bot_n = 0
        self.p.messages_db = self.msgdb

    # -- helpers
    @staticmethod
    def msgs(out):
        return [o["payload"]["message"] for o in out]

    @staticmethod
    def files(out):
        return [o for o in out if o.get("class") == "request"]

    def not_found_card(self):
        """The real flow since the one-message rule: ONE PDF whose caption carries the row 'Comment sheet: Not in yet
        (checked the office server and Gmail)'; there is no separate 'not found' card. -> that caption."""
        out = self.ask("full copy with comment sheet of SD-LAN-0054")
        m = self.msgs(out)
        self.assertEqual(len(out), 1, m)
        self.assertEqual(out[0]["class"], "request")
        self.assertTrue(FW.sheet_gap_in(m[0]), m[0])
        self.assertIn("*Comment sheet:* Not in yet (checked", m[0])
        return m[0]

    def sheet_arrives(self, ref=R54, rev=0):
        self.cache.put_comment(ref, rev, self.sheet, 1, TX.RANK_LOCAL, "s", 1.0)

    def watching(self, skey=None):
        return self.p.watcher.store.active(skey)

    def registered(self):
        card = self.not_found_card()
        bot = self.bot_said(card)
        out = self.ask_quoting("Please inform me when the comment sheet comes", bot)
        self.assertEqual(len(self.watching()), 1, self.msgs(out))
        return out

    def check(self):
        self.clock.t += 5
        n = len(self.dry())
        res = self.p.watcher.check()
        return res, self.dry()[n:]


class TestRegister(WatchCase):
    def test_a_swipe_reply_to_the_not_found_card_registers_one_watch_and_the_model_is_not_asked(self):
        card = self.not_found_card()
        bot = self.bot_said(card)
        out = self.ask_quoting("Please inform me when the comment sheet comes", bot)
        self.assertEqual(len(out), 1, self.msgs(out))                       # ONE bold-heading card
        lines = self.msgs(out)[0].splitlines()
        self.assertEqual(lines[0], "\U0001F514 *Watching*")
        self.assertIn(f"\U0001F4C4 *Ref:* {REF54} Rev 0", lines)
        self.assertIn("• *Kind:* Comment sheet", lines)
        self.assertIn("• *Note:* I'll message you here once it is on the office server or in Gmail.", lines)
        self.assertIn("• *Checks:* Every 30 min while the PC is on.", lines)
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.model.calls, [])                              # code, never the "I can't alert" model
        w = self.watching()[0]
        self.assertEqual((tuple(w["ref"]), w["rev"], w["kind"]), (R54, 0, "comment_sheet"))
        self.assertEqual(w["status"], "active")

    def test_plain_text_right_after_the_card_registers_from_the_last_not_found_context(self):
        self.not_found_card()
        out = self.ask("let me know when it arrives")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Watching*")
        w = self.watching()[0]
        self.assertEqual((tuple(w["ref"]), w["rev"], w["kind"]), (R54, 0, "comment_sheet"))
        self.assertEqual(self.model.calls, [])

    def test_the_words_alone_name_the_reference_and_the_kind(self):
        out = self.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Watching*")
        w = self.watching()[0]
        self.assertEqual((tuple(w["ref"]), w["rev"], w["kind"]), (R54, 0, "comment_sheet"))
        out = self.ask("tell me when SD-LAN-0061 rev 0 full submittal arrives")
        self.assertEqual({(tuple(x["ref"]), x["rev"], x["kind"]) for x in self.watching()},
                         {(R54, 0, "comment_sheet"), (R61, 0, "full")})

    def test_no_reference_anywhere_asks_which_file_in_one_card(self):
        out = self.ask("watch for it")
        m = self.msgs(out)
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0].splitlines()[0], "\U0001F50E *Which file?*")
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.p.style_problems, [])

    def test_an_unlogged_reference_and_a_missing_revision_are_said_not_watched(self):
        out = self.ask("inform me when SD-LAN-0099 comment sheet comes")
        self.assertIn("Not in MASTER LOGS", self.msgs(out)[0])
        out = self.ask("inform me when SD-LAN-0054 rev 5 comment sheet comes")
        self.assertIn("Revision not in MASTER LOGS", self.msgs(out)[0])
        self.assertEqual(self.watching(), [])

    def test_the_same_watch_twice_is_one_watch(self):
        self.registered()
        out = self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Already watching*")
        self.assertEqual(len(self.watching()), 1)

    def test_the_per_sender_cap(self):
        self.remake(extra={"file_watch": {"max_per_sender": 2}})
        self.p.watcher.s = FW.settings(self.p.cfg)
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.ask("inform me when SD-LAN-0061 rev 0 comment sheet comes")
        out = self.ask("inform me when SD-LAN-0061 rev 1 comment sheet comes")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Too many watches*")
        self.assertIn("2 watches is the limit", self.msgs(out)[0])
        self.assertEqual(len(self.watching()), 2)

    def test_a_non_privileged_sender_gets_one_polite_refusal_and_no_watch(self):
        out = self.ask("notify me when SD-LAN-0054 comment sheet is in", SECOND)
        m = self.msgs(out)
        self.assertEqual(len(m), 1, m)
        self.assertEqual(m[0].splitlines()[0], "\U0001F512 *Owner and admins only*")
        self.assertEqual(self.watching(), [])
        again = self.ask("notify me when SD-LAN-0054 comment sheet is in", SECOND)
        self.assertEqual(again, [])                                         # once per ten minutes, like every refusal
        self.assertEqual(self.p.style_problems, [])

    def test_a_non_privileged_sender_chatting_about_something_else_is_left_alone(self):
        out = self.ask("let me know when it is ready", SECOND)               # no file named: the chat answers
        self.assertTrue(all("Owner and admins only" not in m for m in self.msgs(out)))
        self.assertEqual(self.watching(), [])

    def test_the_watch_file_holds_no_phone_number_and_survives_a_restart(self):
        self.registered()
        raw = (self.p.state.path.parent / "file_watches.json").read_text(encoding="utf-8")
        self.assertNotIn(OWNER.split("@")[0], raw)
        self.assertNotIn(OWNER, raw)
        data = json.loads(raw)
        w = next(iter(data["watches"].values()))
        self.assertEqual(w["skey"], self.p.state.hid(OWNER))
        self.p2, _ = self.pilot(self.p.cfg, self.model, messages_db=self.msgdb)        # the process restarted
        self.assertEqual([tuple(x["ref"]) for x in self.p2.watcher.store.active()], [R54])

    def test_a_damaged_store_reads_as_empty(self):
        (self.p.state.path.parent / "file_watches.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.watching(), [])
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.assertEqual(len(self.watching()), 1)

    def test_the_chat_memory_knows_a_watch_is_set(self):
        self.registered()
        mem = self.p.memory.summary(OWNER, self.p.role_fn(OWNER, self.p.cfg))
        self.assertIn("watching", mem)


class TestArabic(WatchCase):
    def test_an_arabic_swipe_reply_registers_and_the_card_is_arabic(self):
        card = self.not_found_card()
        bot = self.bot_said(card)
        out = self.ask_quoting("بلغني لما يوصل", bot)
        m = self.msgs(out)
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0].splitlines()[0], "\U0001F514 *المراقبة شغالة*")
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.watching()[0]["lang"], "ar")
        self.assertEqual(self.model.calls, [])

    def test_arabic_wordings_parse(self):
        for text in ("بلغني لما يوصل", "خبرني لما توصل ورقة الملاحظات", "ابلغني اذا وصلت النسخة المعلقة",
                     "اعلمني عندما يوصل"):
            a = FW.parse(text)
            self.assertIsNotNone(a, text)
            self.assertEqual((a.act, a.lang), ("add", "ar"), text)
        self.assertEqual(FW.parse("خبرني لما توصل ورقة الملاحظات").kind, "comment_sheet")
        self.assertEqual(FW.parse("ابلغني اذا وصلت النسخة المعلقة").kind, "commented")
        self.assertEqual(FW.parse("وقف المراقبة").act, "cancel")
        self.assertEqual(FW.parse("الغي التنبيه").act, "cancel")
        self.assertTrue(FW.parse("وقف كل التنبيهات").everything)
        self.assertEqual(FW.parse("شو تراقب").act, "list")
        self.assertEqual(FW.parse("ما هي التنبيهات").act, "list")

    def test_an_arabic_notification(self):
        card = self.not_found_card()
        self.ask_quoting("بلغني لما يوصل", self.bot_said(card))
        self.sheet_arrives()
        _, out = self.check()
        self.assertEqual(len(out), 1)
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *وصلت ورقة الملاحظات*")


class TestParse(unittest.TestCase):
    def test_english_wordings(self):
        for text in ("Please inform me when the comment sheet comes", "let me know when it arrives",
                     "notify me when SD-LAN-0054 comment sheet is in", "watch for it", "tell me as soon as KESTREL returns it",
                     "Can you message me once it is back?", "send me the comment sheet when it comes",
                     "let me know when the receiving copy is in", "keep an eye on it", "let me know if it arrives"):
            a = FW.parse(text)
            self.assertIsNotNone(a, text)
            self.assertEqual(a.act, "add", text)

    def test_the_kind_read_from_the_words(self):
        for text, kind in (("inform me when the comment sheet comes", "comment_sheet"),
                           ("inform me when the CS comes", "comment_sheet"),
                           ("let me know when the comments arrive", "comment_sheet"),
                           ("let me know when the full submittal is back", "full"),
                           ("notify me when the receiving copy is in", "commented"),
                           ("notify me when the commented copy is in", "commented"),
                           ("tell me when any returned file arrives", "returned"),
                           ("let me know when it arrives", "")):
            self.assertEqual(FW.parse(text).kind, kind, text)

    def test_the_reference_and_the_revision(self):
        a = FW.parse("notify me when SD-LAN-0054 rev 1 comment sheet is in")
        self.assertEqual((a.spec, a.rev), (("SD", "LAN", 54), 1))
        a = FW.parse("notify me when SD 54 comment sheet is in")
        self.assertEqual(a.spec, ("SD", None, 54))
        self.assertTrue(FW.parse("notify me when SD-LAN-0054 and SD-LAN-0061 are in").many)

    def test_what_is_not_a_watch_request(self):
        for text in ("let me know when the gate pass is ready", "no need to inform me when it comes",
                     "thanks, I will let you know when it arrives", "what is the status of SD-LAN-0054?",
                     "send me the comment sheet of SD-LAN-0054", "cancel", "yes", "inform me", "hello",
                     "the comment sheet will come tomorrow", "tell me when SD-LAN-0054 was returned",
                     "tell me when it was returned", "send me the submittal of SD-LAN-0054 if it is ready",
                     "tell me when will it come", "tell me when the comment sheet came yesterday"):
            self.assertIsNone(FW.parse(text), text)

    def test_cancel_and_list(self):
        self.assertEqual(FW.parse("stop watching 0054").act, "cancel")
        self.assertEqual(FW.parse("stop watching 0054").num, 54)
        self.assertEqual(FW.parse("cancel the alert").act, "cancel")
        self.assertEqual(FW.parse("stop watching SD-LAN-0054 rev 1").spec, ("SD", "LAN", 54))
        self.assertTrue(FW.parse("stop all alerts").everything)
        for text in ("what are you watching", "what are you watching for?", "show my alerts", "list my watches"):
            self.assertEqual(FW.parse(text).act, "list", text)

    def test_the_missing_kind_of_a_not_found_card(self):
        for kind_word, want in (("comment sheet", "comment_sheet"), ("commented cover sheet", "commented"),
                                ("full submittal", "full"), ("fresh cover sheet", ""), ("submittal", "returned")):
            for head in ("not found", "not available yet"):
                text = f"\U0001F50E *{kind_word.capitalize()} {head}*\n\U0001F4C4 *Ref:* {REF54} Rev 0"
                self.assertEqual(FW.missing_kind(text), want, text)
        self.assertIsNone(FW.missing_kind("\U0001F514 *Watching*\n\U0001F4C4 *Ref:* x Rev 0"))
        self.assertIsNone(FW.missing_kind("\U0001F4AC *Comment sheet*\n\U0001F4C4 *Ref:* x Rev 0"))
        self.assertEqual(FW.card_rev(f"\U0001F4C4 *Ref:* {REF54} Rev 2"), 2)


class TestFound(WatchCase):
    def test_the_file_arrives_one_notification_with_the_pdf_then_the_watch_is_done(self):
        self.registered()
        res, out = self.check()                                              # nothing yet
        self.assertEqual((res["found"], out), (0, []))
        self.assertEqual(len(self.watching()), 1)
        self.sheet_arrives()
        res, out = self.check()
        self.assertEqual(len(out), 1, self.msgs(out))                        # ONE message: the PDF and its card
        self.assertEqual(out[0]["class"], "request")
        lines = out[0]["payload"]["message"].splitlines()
        self.assertEqual(lines[0], ARRIVED)
        self.assertIn(f"\U0001F4C4 *Ref:* {REF54} Rev 0", lines)
        self.assertIn("• *Title:* Landscape grading plan", lines)
        self.assertTrue(any(ln.startswith("❔ *Status:*") or "Code C" in ln for ln in lines), lines)
        self.assertTrue(any("*Returned:*" in ln for ln in lines), lines)
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.watching(), [])                                # done
        self.assertEqual(self.p.watcher.store.counts().get("done"), 1)
        res, out = self.check()                                              # notified once, never again
        self.assertEqual(out, [])
        res, out = self.check()
        self.assertEqual(out, [])

    def test_a_not_found_watch_sends_nothing_and_stays(self):
        self.registered()
        for _ in range(3):
            self.clock.t += 31 * 60
            res, out = self.check()
            self.assertEqual(out, [])
        self.assertEqual(len(self.watching()), 1)

    def test_found_means_what_the_not_found_path_means(self):
        """The returned package holds the sheet: a comment-sheet ask is answered by it, so the watch is too; a comment
        sheet of ANOTHER revision or reference is not the file."""
        self.registered()
        self.sheet_arrives(R54, 1)                                           # rev 1 does not exist for 0054: not ours
        self.sheet_arrives(R61, 0)                                           # another reference
        self.assertEqual(self.check()[1], [])
        full = make_form(self.tmp / "fr54.pdf", REF54, 0, "commented", extra_pages=2)
        self.cache.put(R54, 0, TX.FULL_RETURNED, full.read_bytes(), 3, TX.RANK_LOCAL, str(full), full.stat().st_mtime)
        out = self.check()[1]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0],
                         "\U0001F514 *Comment sheet arrived (in the returned package)*")      # says what is really sent

    def test_the_other_kinds(self):
        self.ask("tell me when the commented copy of SD-LAN-0054 arrives")
        self.ask("tell me when SD-LAN-0061 rev 0 full submittal arrives")
        self.assertEqual(self.check()[1], [])
        c = make_form(self.tmp / "c54.pdf", REF54, 0, "commented")
        self.cache.put(R54, 0, CS.COMMENTED, c.read_bytes(), 1, TX.RANK_LOCAL, str(c), c.stat().st_mtime)
        out = self.check()[1]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "\U0001F514 *Commented copy arrived*")
        f = make_form(self.tmp / "f61.pdf", REF61, 0, "commented", extra_pages=1)
        self.cache.put(R61, 0, TX.FULL_RETURNED, f.read_bytes(), 2, TX.RANK_LOCAL, str(f), f.stat().st_mtime)
        out = self.check()[1]
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "\U0001F514 *Full submittal arrived (as returned)*")
        self.assertEqual(self.watching(), [])

    def test_two_sheets_of_one_return_are_one_card_and_two_files(self):
        self.registered()
        self.cache.put_comment(R54, 0, self.sheet, 1, TX.RANK_LOCAL, "s", 1.0, part="1")
        self.cache.put_comment(R54, 0, self.sheet, 1, TX.RANK_LOCAL, "s2", 1.0, part="2")
        out = self.check()[1]
        self.assertEqual(len(out), 2, self.msgs(out))
        self.assertEqual(sum(ARRIVED in m for m in self.msgs(out)), 1)       # one arrival card, the part has its caption

    def test_the_office_server_is_looked_at_like_the_not_found_path_does(self):
        root = self.tmp / "share" / "4. SUBMITTALS"
        make_return(root / "MAT" / f"{FULL16} Irrigation" / "R1" / f"{FULL16}_01 CS.pdf", sheet=True)
        self.remake({"server_roots": [str(root)]})
        self.ask("notify me when MAT-LAN-0016 rev 1 comment sheet is in")
        self.assertEqual(len(self.watching()), 1)
        self.assertIsNone(TX.Cache(self.cache_dir).sheets(R16).get(1, {}).get(TX.COMMENT))
        # right after registering the cache-only look found nothing; the round looks on the server
        res, out = self.check()
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], ARRIVED)
        self.assertIn(f"*Ref:* {FULL16} Rev 1", out[0]["payload"]["message"])

    def test_the_server_is_not_searched_when_the_setting_says_no(self):
        root = self.tmp / "share" / "4. SUBMITTALS"
        make_return(root / "MAT" / f"{FULL16} Irrigation" / "R1" / f"{FULL16}_01 CS.pdf", sheet=True)
        self.remake({"server_roots": [str(root)]})
        self.p.watcher.s["server_search"] = False
        self.ask("notify me when MAT-LAN-0016 rev 1 comment sheet is in")
        self.assertEqual(self.check()[1], [])

    def test_gmail_is_fetched_only_when_the_index_shows_the_mail_and_not_more_often_than_every_two_hours(self):
        self.remake({"gmail_fetch": True})
        self.ask("notify me when SD-LAN-0054 comment sheet is in")
        w = self.p.watcher
        with mock.patch.object(TX, "index_mail", return_value=[]) as idx, \
                mock.patch.object(TX, "fetch_one") as fetch:
            self.check()
            fetch.assert_not_called()                                       # the index is sure there is no mail
        with mock.patch.object(TX, "index_mail", return_value=[("a" * 16, "b" * 16)]), \
                mock.patch.object(TX, "fetch_one") as fetch, mock.patch.object(w.p, "_tx_mail_fetcher", lambda: None):
            self.check()
            self.assertEqual(fetch.call_count, 1)
            self.clock.t += 31 * 60
            self.check()
            self.assertEqual(fetch.call_count, 1)                           # not again within 2 h
            self.clock.t += 2 * 3600
            self.check()
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(idx.call_count, 1)

    def test_the_file_may_already_be_there_when_the_words_come(self):
        self.sheet_arrives()
        out = self.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.assertEqual([o.get("class") for o in out], [None, "request"], self.msgs(out))   # the card, then the file
        self.assertEqual(self.watching(), [])


class TestNotTaken(WatchCase):
    """Opus review H1 / H2: ordinary messages are never taken as add / cancel / list."""
    CANCEL_NEGATIVES = ("cancel it, the truck is waiting outside", "forget it, I'm waiting at the gate",
                        "check the alerts on the generator", "stop the truck, it is waiting", "cancel the gate pass",
                        "stop waiting", "remove the driver from the list", "delete the draft", "clear the tracking sheet",
                        "show the alerts on the generator", "list the notifications panel items for the site",
                        "وقف الطلب انا بانتظار السائق", "الغي الطلب", "وقف التتبع", "شيل السائق من القائمة")
    ADD_NEGATIVES = ("تابع", "تابع معي الموضوع", "ممكن تراقب العمال", "ابعثلي الجيت باس اذا جاهز",
                     "ارسل لي التصريح لما يجي", "let me know when you are done with it", "tell me when it's done",
                     "can you tell me if SD-LAN-0054 is ready?", "tell me if the comment sheet of SD-LAN-0054 is available",
                     "let me know when the truck arrives", "inform me when the driver comes", "tell me when the gate pass is ready",
                     "tell me if SD-LAN-0054 is in", "let me know when you are in the office")

    def test_none_of_these_parse(self):
        for text in self.CANCEL_NEGATIVES + self.ADD_NEGATIVES:
            self.assertIsNone(FW.parse(text), text)

    def test_the_real_cancels_and_lists_still_parse(self):
        for text, act in (("stop watching 0054", "cancel"), ("cancel the alert", "cancel"), ("cancel all alerts", "cancel"),
                          ("stop the comment sheet alert", "cancel"), ("turn off the alerts", "cancel"),
                          ("unwatch SD-LAN-0054", "cancel"), ("وقف المراقبة", "cancel"), ("الغي التنبيه", "cancel"),
                          ("what are you watching", "list"), ("show my alerts", "list"), ("list my watches", "list"),
                          ("شو تراقب", "list")):
            self.assertEqual(getattr(FW.parse(text), "act", None), act, text)

    def test_a_site_user_s_gate_pass_words_are_never_refused_or_taken(self):
        for text in self.CANCEL_NEGATIVES + ("let me know when the truck arrives", "what are you watching",
                                             "cancel the alert", "stop watching 0054", "let me know when it arrives",
                                             "notify me when it comes"):
            out = self.ask(text, SECOND)
            self.assertTrue(all("Owner and admins only" not in m for m in self.msgs(out)), (text, self.msgs(out)))
        self.assertEqual(self.watching(), [])

    def test_a_site_user_naming_a_watch_and_a_reference_still_gets_the_one_refusal(self):
        out = self.ask("notify me when SD-LAN-0054 comment sheet is in", SECOND)
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F512 *Owner and admins only*")
        out = self.ask("tell me when SD-LAN-0054 comment sheet is in", SECOND)       # no watch / alert word: silent
        self.assertTrue(all("Owner and admins only" not in m for m in self.msgs(out)))

    def test_an_admin_s_ordinary_words_reach_the_chat_and_nothing_is_stopped(self):
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        for text in ("cancel it, the truck is waiting outside", "forget it, I'm waiting at the gate",
                     "check the alerts on the generator", "وقف الطلب انا بانتظار السائق"):
            n = len(self.model.calls)
            out = self.ask(text)
            self.assertTrue(all("Nothing to stop" not in m and "Stopped watching" not in m for m in self.msgs(out)), text)
            self.assertEqual(len(self.model.calls), n + 1, text)                         # the chat read it
        self.assertEqual(len(self.watching()), 1)

    def test_a_comes_back_verb_alone_is_no_kind_but_beside_a_file_noun_or_a_reference_it_is(self):
        for text in ("خبرني لما ترجع", "بلغني لما يرجع", "اعلمني لما ترجع"):
            a = FW.parse(text)
            self.assertIsNotNone(a, text)
            self.assertEqual((a.kind, a.strong), ("", False), text)             # a bare pronoun request, not strong
        self.assertEqual(FW.parse("خبرني لما يرجع الملف").kind, "returned")
        self.assertEqual(FW.parse("بلغني لما ترجع ورقة الملاحظات").kind, "comment_sheet")
        self.assertEqual(FW.parse("بلغني لما يرجع SD-LAN-0054").kind, "returned")
        self.assertEqual(FW.kind_of("لما يجي الرد"), "returned")
        self.assertEqual(FW.kind_of("بارد جرد ردود"), "")                       # "رد" inside other words is nothing

    def test_a_bare_comes_back_request_with_only_old_context_is_not_taken(self):
        self.not_found_card()
        self.clock.t += 3 * 3600                                                 # strong text may use 6 h; this one is not strong
        n = len(self.model.calls)
        self.ask("خبرني لما ترجع")
        self.assertEqual(self.watching(), [])
        self.assertEqual(len(self.model.calls), n + 1)

    def test_a_status_question_is_not_a_watch_and_reaches_the_lookup(self):
        n = len(self.model.calls)
        out = self.ask("can you tell me if SD-LAN-0054 is ready?")
        self.assertEqual(self.watching(), [])
        self.assertTrue(all("Watching" not in m for m in self.msgs(out)))

    def test_a_bare_pronoun_reads_only_a_fresh_card(self):
        self.not_found_card()
        self.clock.t += 11 * 60                                                          # older than ten minutes
        n = len(self.model.calls)
        out = self.ask("let me know when it arrives")
        self.assertEqual(self.watching(), [])
        self.assertEqual(len(self.model.calls), n + 1)                                  # not taken: the chat answers
        self.assertTrue(all("Which file?" not in m for m in self.msgs(out)))

    def test_a_named_kind_may_use_the_older_card_but_not_after_six_hours(self):
        self.not_found_card()
        self.clock.t += 3 * 3600
        out = self.ask("inform me when the comment sheet comes")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Watching*")
        self.p.watcher.store.end(self.watching()[0]["id"], "cancelled")
        self.clock.t += 4 * 3600
        out = self.ask("inform me when the comment sheet comes")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F50E *Which file?*")

    def test_a_served_file_ends_the_not_found_context(self):
        self.not_found_card()
        self.sheet_arrives()
        out = self.ask("comment sheet of SD-LAN-0054")                                   # served now: another card
        self.assertEqual(len(self.files(out)), 1)
        self.assertIsNone(self.p.watcher.store.last_missing(self.p.state.hid(OWNER)))
        n = len(self.model.calls)
        self.ask("let me know when it arrives")
        self.assertEqual(self.watching(), [])

    def test_a_fresh_cover_not_found_card_asks_which_kind_and_never_defaults_to_returned(self):
        self.p.watcher.store.note_missing(self.p.state.hid(OWNER), R54, 0, "")           # 'Fresh cover sheet not found'
        out = self.ask("watch for it")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F50E *Which file?*")
        self.assertIn("Say which", self.msgs(out)[0])
        self.assertEqual(self.watching(), [])
        out = self.ask("inform me when the comment sheet comes")                         # naming the kind settles it
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Watching*")


class TestDelivery(WatchCase):
    """Opus review M1: a watch is done only when the outbox says the file was sent or is held for pacing."""

    def block(self, status="blocked", reason="no_bridge_client", keep=(":fail",)):
        ob = self.p.outbox
        real = ob._deliver

        self.blocking = True

        def fake(it):
            if self.blocking and str(it.get("key", "")).startswith("watch:") and not any(str(it["key"]).endswith(k) for k in keep):
                return status, reason, False
            return real(it)
        patcher = mock.patch.object(ob, "_deliver", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_delivery_the_outbox_blocks_leaves_the_watch_active_and_it_is_tried_again(self):
        self.registered()
        self.sheet_arrives()
        self.block()
        res, out = self.check()
        self.assertEqual((res["failed"], res["sent"], out), (1, 0, []))
        self.assertEqual(len(self.watching()), 1)                              # NOT done: nothing reached the owner
        self.assertEqual(self.watching()[0]["fails"], 1)
        self.blocking = False                                                   # the cap is gone
        res, out = self.check()                                                 # the cap is gone: it goes out, once
        self.assertEqual(len(out), 1)
        self.assertEqual(self.watching(), [])

    def test_three_failed_deliveries_end_the_watch_failed_say_so_once_and_show_in_the_panel(self):
        from zevbot.panel.status import Status
        self.registered()
        self.sheet_arrives()
        self.block()
        for _ in range(3):
            self.check()
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.p.watcher.store.counts().get("failed"), 1)
        fail_cards = [m for m in self.dry_texts() if m.startswith("⚠️ *Could not deliver*")]
        self.assertEqual(len(fail_cards), 1, self.dry_texts())                  # ONE short card, the outbox allowed it
        self.assertEqual(self.p.style_problems, [])
        st = Status(lambda: {}, self.tmp, self.p.state.path.parent, clock=self.clock)
        self.assertEqual([(r["ref"], r["status"]) for r in st.watches()], [("SD-LAN-0054", "failed")])
        self.assertEqual(self.check()[1], [])                                   # and it is not tried again

    def test_when_even_the_failure_card_is_blocked_the_watch_is_still_failed_never_silent_in_the_panel(self):
        self.registered()
        self.sheet_arrives()
        self.block(keep=())
        for _ in range(3):
            self.check()
        self.assertEqual(self.p.watcher.store.counts().get("failed"), 1)
        self.assertEqual([r["status"] for r in self.p.watcher.summary()], ["failed"])

    def test_a_cap_or_a_bridge_outage_leaves_the_watch_pending_and_it_is_sent_once_afterwards(self):
        self.registered()
        self.sheet_arrives()
        for reason in ("daily_cap:daily_cap", "bridge_connected:bridge_not_connected", "connection_refused", "http_503", "http_429"):
            self.block(reason=reason)
            for _ in range(4):
                res, out = self.check()                    # "notice:" is the outbox's own once-a-day cap line
                self.assertEqual((res["failed"], [o for o in out if not o["idempotency_key"].startswith("notice:")]),
                                 (0, []), reason)
            self.assertEqual(len(self.watching()), 1, reason)
            self.assertEqual(self.watching()[0].get("fails"), 0, reason)
            mock.patch.stopall()
        res, out = self.check()
        self.assertEqual((res["sent"], len(out), self.watching()), (1, 1, []))

    def test_an_outage_that_never_ends_does_not_retry_for_ever(self):
        self.registered()
        self.sheet_arrives()
        self.block(reason="bridge_connected:bridge_not_connected")
        with mock.patch.object(FW, "MAX_WAITS", 2, create=True):
            for _ in range(12):
                self.check()
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.p.watcher.store.counts().get("failed"), 1)
        self.assertEqual(len([m for m in self.dry_texts() if "Could not deliver" in m]), 1)

    def test_a_held_file_keeps_the_watch_claimed_and_is_confirmed_on_a_later_round_without_a_resend(self):
        self.registered()
        self.sheet_arrives()
        self.block(status="deferred", reason="paced")
        res, out = self.check()
        self.assertEqual((res["sent"], res["failed"], res["pending"]), (0, 0, 1))   # held by the outbox: not "done" yet
        st = self.p.watcher.store
        self.assertEqual(self.watching(), [])                                       # claimed, so not active ...
        self.assertEqual(len(st.pending()), 1)                                      # ... and waiting for the outbox
        self.assertEqual(len(self.p.outbox.deferred), 1)
        queued_before = len(self.p.outbox.deferred)
        self.clock.t += 40 * 60                                                     # a long time: a stale claim must not resend
        res, out = self.check()
        self.assertEqual((res["pending"], out), (1, []))
        self.assertEqual(len(self.p.outbox.deferred), queued_before)                # the same item, nothing queued again
        self.assertEqual(len(st.pending()), 1)
        self.blocking = False
        self.p.outbox.pump()                                                        # pacing is over: it goes out
        res, out = self.check()
        self.assertEqual(res["sent"], 1)
        self.assertEqual(st.pending(), [])
        self.assertEqual(st.counts(), {"done": 1})
        self.assertEqual(len([o for o in self.dry() if o.get("class") == "request"
                              and "Comment sheet arrived" in o["payload"]["message"]]), 1)   # delivered exactly once

    def test_a_held_file_lost_in_a_restart_is_given_back_without_a_failure_and_sent_with_a_new_key(self):
        self.registered()
        self.sheet_arrives()
        self.block(status="deferred", reason="paced")
        self.check()
        self.assertEqual(len(self.p.watcher.store.pending()), 1)
        self.p.outbox.deferred.clear()                                              # the restart: held files are not saved
        self.blocking = False
        res, out = self.check()
        self.assertEqual(res["failed"], 0)
        self.assertEqual(len(out), 1, self.msgs(out))                               # sent now, under a new key
        w = next(iter(self.p.watcher.store._load()["watches"].values()))
        self.assertEqual((w["status"], w.get("fails"), w.get("tries")), ("done", 0, 1))

    def test_a_held_file_that_the_outbox_then_blocks_is_a_failure(self):
        self.registered()
        self.sheet_arrives()
        self.block(status="deferred", reason="paced")
        self.check()
        item = self.p.outbox.deferred.pop()
        self.p.outbox._settle(item, "failed", "expired_while_held", False)
        self.blocking = False
        res, out = self.check()
        self.assertEqual(res["failed"], 1)                                          # counted, then tried again (new key)
        w = next(iter(self.p.watcher.store._load()["watches"].values()))
        self.assertEqual((w["status"], w.get("fails")), ("done", 1))

    def test_an_unknown_outcome_is_done_and_never_retried(self):
        self.registered()
        self.sheet_arrives()
        self.block(status="unknown", reason="timeout")
        res, out = self.check()
        self.assertEqual((res["sent"], res["failed"]), (1, 0))
        self.assertEqual(self.p.watcher.store.counts(), {"done": 1})
        self.blocking = False
        n = len(self.dry())
        self.assertEqual(self.check()[1], [])                                       # the bridge may have delivered it
        self.assertEqual(len(self.dry()), n)

    def test_no_outbox_row_at_all_counts_like_unknown(self):
        self.assertEqual(self.p.watcher._state("watch:nothing", []), ("unknown", ""))
        self.assertIn("unknown", FW.FileWatcher.GOOD)
        self.assertNotIn("deferred", FW.FileWatcher.GOOD)

    def test_the_mode_or_the_kill_switch_holds_without_counting_a_failure(self):
        self.registered()
        self.sheet_arrives()
        self.block(reason="reply_mode_held")
        res, out = self.check()
        self.assertEqual((res["held"], res["failed"]), (1, 0))
        self.assertEqual(self.watching()[0].get("fails"), 0)


class TestPendingRounds(WatchCase):
    """Opus review: a watch whose only file is held by the outbox still gets rounds (tick), and expires."""

    block = TestDelivery.block

    def held(self):
        self.registered()
        self.sheet_arrives()
        self.block(status="deferred", reason="paced")
        self.check()
        self.assertEqual((len(self.watching()), len(self.p.watcher.store.pending())), (0, 1))
        return self.p.watcher.store.pending()[0]

    def files_out(self):
        return [o for o in self.dry() if o.get("class") == "request" and "Comment sheet arrived" in o["payload"]["message"]]

    def tick(self, minutes=6):
        self.clock.t += minutes * 60
        self.p.watcher.tick()

    def test_a_single_watch_whose_file_was_lost_in_a_restart_is_sent_again_by_the_next_tick(self):
        self.held()
        self.p.outbox.deferred.clear()                                              # restart: the row stays "deferred"
        self.blocking = False
        self.assertEqual(self.files_out(), [])
        self.tick()
        self.assertEqual(len(self.files_out()), 1)                                  # under a new key, by tick alone
        w = next(iter(self.p.watcher.store._load()["watches"].values()))
        self.assertEqual((w["status"], w.get("fails"), w.get("tries")), ("done", 0, 1))
        self.tick()
        self.assertEqual(len(self.files_out()), 1)

    def test_a_single_watch_whose_held_file_was_pumped_is_marked_done_by_the_next_tick(self):
        self.held()
        self.blocking = False
        self.p.outbox.pump()
        self.assertEqual(len(self.files_out()), 1)
        self.tick()
        self.assertEqual(self.p.watcher.store.counts(), {"done": 1})
        self.assertEqual(self.p.watcher.store.pending(), [])
        self.tick(40)
        self.assertEqual(len(self.files_out()), 1)                                  # never again

    def test_a_tick_due_only_for_a_pending_watch_makes_no_lookup_and_still_confirms_or_resends(self):
        """Opus review: the light round never walks the office server nor asks Gmail (another watch is waiting)."""
        self.held()
        root = self.tmp / "share" / "4. SUBMITTALS"
        root.mkdir(parents=True)
        self.p.cfg["transmittals"]["server_roots"] = [str(root)]                    # settings are read live
        self.p.cfg["transmittals"]["gmail_fetch"] = True
        self.ask("notify me when SD-LAN-0061 rev 0 comment sheet is in")             # a second watch a full round would look up
        with mock.patch.object(TX, "find_on_server", return_value={}) as srv,                 mock.patch.object(TX, "fetch_one") as fetch,                 mock.patch.object(TX, "index_mail", return_value=[("a" * 16, "b" * 16)]) as idx:
            w = self.p.watcher
            self.clock.t += 6 * 60
            self.assertTrue(w.due_pending())
            self.assertFalse(w.due_full())                                           # only the held file makes it due
            self.blocking = False
            self.p.outbox.pump()
            w.tick()                                                                 # confirms: done
            self.assertEqual(self.p.watcher.store.counts().get("done"), 1)
            self.assertEqual((srv.call_count, fetch.call_count, idx.call_count), (0, 0, 0))
            self.assertEqual(len(self.files_out()), 1)
            self.clock.t += 31 * 60                                                  # now a FULL round is due: it does look
            w.tick()
            self.assertGreaterEqual(srv.call_count, 1)

    def test_a_light_round_resends_a_lost_held_file_without_any_lookup(self):
        self.held()
        self.ask("notify me when SD-LAN-0061 rev 0 comment sheet is in")
        self.p.outbox.deferred.clear()
        self.blocking = False
        with mock.patch.object(TX, "find_on_server", return_value={}) as srv, mock.patch.object(TX, "fetch_one") as fetch:
            self.tick()
            self.assertEqual((srv.call_count, fetch.call_count), (0, 0))
        self.assertEqual(len(self.files_out()), 1)
        self.assertEqual(self.p.watcher.store.counts().get("done"), 1)

    def test_a_pending_watch_past_its_expiry_is_ended_after_the_confirmation(self):
        self.held()                                                                 # still held in the outbox
        self.clock.t += 31 * 86400
        self.p.watcher.tick()
        self.assertEqual(self.p.watcher.store.counts(), {"expired": 1})
        self.assertEqual(self.p.watcher.store.pending(), [])
        self.assertEqual(self.p.watcher.store.active(), [])

    def test_a_pending_watch_that_was_delivered_before_its_expiry_ends_done_not_expired(self):
        self.held()
        self.blocking = False
        self.p.outbox.pump()
        self.clock.t += 31 * 86400
        self.p.watcher.tick()
        self.assertEqual(self.p.watcher.store.counts(), {"done": 1})

    def test_a_row_left_sending_is_done_and_never_resent(self):
        w = self.held()
        self.p.outbox.deferred.clear()
        self.p.state.outbox_update(w["pending"][0], "sending", "")
        self.blocking = False
        self.tick()
        self.assertEqual(self.files_out(), [])                                      # it may have been delivered
        self.assertEqual(self.p.watcher.store.counts(), {"done": 1})

    def test_a_row_left_queued_after_a_crash_is_given_back_without_a_failure_and_sent_under_a_new_key(self):
        w = self.held()
        self.p.outbox.deferred.clear()
        self.p.state.outbox_update(w["pending"][0], "queued", "")
        self.blocking = False
        self.tick()
        self.assertEqual(len(self.files_out()), 1)
        rec = next(iter(self.p.watcher.store._load()["watches"].values()))
        self.assertEqual((rec["status"], rec.get("fails"), rec.get("tries")), ("done", 0, 1))


class TestOneMessageFlow(WatchCase):
    """The real live flow after the one-message rule (24 Nov): the missing comment sheet rides on the file's caption, and
    the owner swipe-replies to THAT caption."""

    def test_the_live_flow_full_copy_yes_one_pdf_swipe_reply_watching_the_sheet_arrives_one_notification(self):
        out = self.ask("Give me a full copy with comment sheet of the landscape grading shop drawing")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F4CE *Send this?*")
        out = self.ask_quoting("yes", self.bot_said(self.msgs(out)[0]))
        self.assertEqual(len(out), 1, self.msgs(out))                            # ONE message: the PDF
        self.assertEqual(out[0]["class"], "request")
        caption = out[0]["payload"]["message"]
        self.assertIn("*Comment sheet:* Not in yet (checked", caption)           # the gap is a caption row, no second card
        self.assertEqual(self.watching(), [])
        out = self.ask_quoting("Please inform me when the comment sheet comes.", self.bot_said(caption + " Full.pdf"))
        self.assertEqual(len(out), 1, self.msgs(out))
        lines = self.msgs(out)[0].splitlines()
        self.assertEqual(lines[0], "\U0001F514 *Watching*")
        self.assertIn(f"\U0001F4C4 *Ref:* {REF54} Rev 0", lines)
        self.assertIn("• *Kind:* Comment sheet", lines)
        w = self.watching()
        self.assertEqual([(tuple(x["ref"]), x["rev"], x["kind"]) for x in w], [(R54, 0, "comment_sheet")])
        self.assertEqual(self.p.style_problems, [])
        self.sheet_arrives()                                                      # the sheet comes
        res, out = self.check()
        self.assertEqual(len(out), 1, self.msgs(out))                             # ONE notification, the PDF
        self.assertEqual(out[0]["class"], "request")
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], ARRIVED)
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.check()[1], [])
        self.assertEqual(self.model.calls, [])

    def test_plain_text_right_after_the_caption_uses_it_as_the_context(self):
        self.not_found_card()
        out = self.ask("let me know when it arrives")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Watching*")
        self.assertEqual([(tuple(x["ref"]), x["rev"], x["kind"]) for x in self.watching()], [(R54, 0, "comment_sheet")])

    def test_a_swipe_reply_in_arabic_to_the_caption(self):
        card = self.not_found_card()
        out = self.ask_quoting("بلغني لما يوصل", self.bot_said(card + " Full.pdf"))
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *المراقبة شغالة*")
        self.assertEqual(self.watching()[0]["kind"], "comment_sheet")

    def test_the_gap_row_is_read_from_a_caption_in_both_languages_and_other_sheet_rows_are_not_gaps(self):
        en = f"\U0001F4E6 *Full submittal (as submitted)*\n\U0001F4C4 *Ref:* {REF54} Rev 0\n\U0001F4DD *Comment sheet:* Not in yet (checked the office server and Gmail)"
        ar = f"\U0001F4E6 *x*\n\U0001F4C4 *المرجع:* {REF54} المراجعة 0\n\U0001F4DD *ورقة الملاحظات:* لم تصل بعد (تم الفحص: سيرفر المكتب)"
        refers = "\U0001F4DD *Comment sheet:* The cover refers to an attached comment sheet; it is not in my cache"
        self.assertEqual([FW.missing_kind(x) for x in (en, ar, refers)], ["comment_sheet"] * 3)
        for inside in ("\U0001F4DD *Comment sheet:* Inside the full returned package",
                       "\U0001F4DD *Comment sheet:* Not separated, see the returned package"):
            self.assertIsNone(FW.missing_kind(inside))

    def test_the_context_comes_from_the_last_file_only_and_a_later_file_replaces_it(self):
        self.not_found_card()
        self.assertEqual(self.p.watcher.store.last_missing(self.p.state.hid(OWNER))["kind"], "comment_sheet")
        self.sheet_arrives()
        self.ask("comment sheet of SD-LAN-0054")                                  # served: a caption without the gap row
        self.assertIsNone(self.p.watcher.store.last_missing(self.p.state.hid(OWNER)))

    def test_the_not_available_locally_page_count_card_is_no_watch_context(self):
        """It names no kind and no sheet (nothing was found at all): a bare 'let me know' is not taken, and a swipe-reply
        to it asks which kind instead of guessing."""
        from zevbot import pagecount as PC
        card = PC.unavailable_text("en", REF54, 0, {"title": "Landscape grading plan", "status": "C", "returned": "2026-11-24",
                                                     "ref": REF54, "type": "SD"}, {"server": "", "mail": "", "down": False},
                                   None, False, 1000)
        self.assertIsNone(FW.missing_kind(card))
        self.p._remember_card(self.p.state.hid(OWNER), card, TX.FULL, R54, 0)
        self.assertIsNone(self.p.watcher.store.last_missing(self.p.state.hid(OWNER)))
        n = len(self.model.calls)
        self.ask("let me know when it arrives")
        self.assertEqual(self.watching(), [])
        self.assertEqual(len(self.model.calls), n + 1)
        out = self.ask_quoting("watch for it", self.bot_said(card))
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F50E *Which file?*")
        self.assertIn("Say which", self.msgs(out)[0])


class TestRaces(WatchCase):
    def test_a_cancel_before_the_claim_means_no_message_and_never_done(self):
        self.registered()
        self.sheet_arrives()
        w = self.watching()[0]
        hit = self.p.watcher._lookup(w, TX.Cache(self.cache_dir))
        self.p.watcher.store.end(w["id"], "cancelled")                          # the owner cancelled meanwhile
        n = len(self.dry())
        self.assertEqual(self.p.watcher._notify(w, OWNER, TX.Cache(self.cache_dir), hit), "skip")
        self.assertEqual(self.dry()[n:], [])
        self.assertFalse(self.p.watcher.store.end(w["id"], "done"))             # an ended watch is never overwritten
        self.assertEqual(self.p.watcher.store.counts(), {"cancelled": 1})

    def test_an_expired_or_cancelled_watch_cannot_be_claimed_and_a_stale_claim_is_active_again(self):
        st = self.p.watcher.store
        self.registered()
        w = self.watching()[0]
        self.assertTrue(st.claim(w["id"]))
        self.assertFalse(st.claim(w["id"]))                                     # taken
        self.assertEqual(st.active(), [])
        self.clock.t += FW.CLAIM_S + 1                                          # a crash between claim and outcome
        self.assertEqual(len(st.active()), 1)
        self.assertTrue(st.claim(w["id"]))
        st.release(w["id"])
        self.assertEqual(len(st.active()), 1)


class TestMailBudget(WatchCase):
    def setUp(self):
        super().setUp()
        self.remake({"gmail_fetch": True})
        self.p.watcher.store._day = lambda: "2026-11-24"                        # one local day, whatever the clock says

    def two_watches(self):
        self.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.ask("notify me when SD-LAN-0061 rev 0 comment sheet is in")
        self.assertEqual(len(self.watching()), 2)

    def test_at_most_one_exact_fetch_per_round(self):
        self.two_watches()
        with mock.patch.object(TX, "index_mail", return_value=[("a" * 16, "b" * 16)]), \
                mock.patch.object(TX, "fetch_one") as fetch, mock.patch.object(self.p, "_tx_mail_fetcher", lambda: None):
            self.check()
            self.assertEqual(fetch.call_count, 1)
            self.clock.t += 31 * 60
            self.check()                                                         # the second watch is next, not the first
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual({c.args[3] for c in fetch.call_args_list}, {R54, R61})

    def test_six_a_day_and_three_empty_ones_per_item(self):
        st = self.p.watcher.store
        for _ in range(3):
            self.assertTrue(st.mail_allowed(R54, 0))
            st.mail_used(R54, 0, False)
        self.assertFalse(st.mail_allowed(R54, 0))                                # three empty fetches: autosync only
        self.assertTrue(st.mail_allowed(R61, 0))
        st.mail_used(R61, 0, True)
        st.mail_used(R61, 0, True)
        st.mail_used(R61, 0, True)                                               # 6 fetches today
        self.assertFalse(st.mail_allowed(R61, 0))
        self.assertFalse(st.mail_allowed(("SD", "LAN", 99), 0))                  # the day's budget is shared
        st._day = lambda: "2026-11-25"
        self.assertTrue(st.mail_allowed(R61, 0))                                 # a new day
        self.assertFalse(st.mail_allowed(R54, 0))                                # the empty count stays

    def test_an_item_stops_being_fetched_after_three_empty_fetches(self):
        self.ask("notify me when SD-LAN-0054 comment sheet is in")
        with mock.patch.object(TX, "index_mail", return_value=[("a" * 16, "b" * 16)]), \
                mock.patch.object(TX, "fetch_one") as fetch, mock.patch.object(self.p, "_tx_mail_fetcher", lambda: None):
            for _ in range(6):
                self.clock.t += 2 * 3600 + 60
                self.check()
            self.assertEqual(fetch.call_count, 3)


class TestRoundRobin(WatchCase):
    def test_server_look_ups_rotate_over_the_watches(self):
        root = self.tmp / "share" / "4. SUBMITTALS"
        root.mkdir(parents=True)
        self.remake({"server_roots": [str(root)]})
        self.p.watcher.s["max_server_lookups"] = 1
        self.ask("notify me when SD-LAN-0054 comment sheet is in")
        self.ask("notify me when SD-LAN-0061 rev 0 comment sheet is in")
        self.ask("notify me when MAT-LAN-0016 rev 1 comment sheet is in")
        seen = []
        with mock.patch.object(TX, "find_on_server", side_effect=lambda cache, cfg, ref, **kw: seen.append(ref) or {}):
            for _ in range(6):
                self.clock.t += 31 * 60
                self.check()
        self.assertEqual(len(seen), 6)
        self.assertEqual(seen[:3], seen[3:])                                     # the same turn again, every one in turn
        self.assertEqual(set(seen), {R54, R61, R16})


class TestHonestCaptions(WatchCase):
    def test_the_comment_sheet_found_in_the_returned_package_says_so(self):
        self.registered()
        full = make_form(self.tmp / "fr54b.pdf", REF54, 0, "commented", extra_pages=2)
        self.cache.put(R54, 0, TX.FULL_RETURNED, full.read_bytes(), 3, TX.RANK_LOCAL, str(full), full.stat().st_mtime)
        out = self.check()[1]
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0],
                         "\U0001F514 *Comment sheet arrived (in the returned package)*")
        self.assertEqual(self.p.style_problems, [])

    def test_a_real_comment_sheet_has_no_such_suffix(self):
        self.registered()
        self.sheet_arrives()
        self.assertEqual(self.check()[1][0]["payload"]["message"].splitlines()[0], ARRIVED)

    def test_the_as_submitted_copy_that_was_already_there_is_not_an_arrival_for_a_returned_item(self):
        out = self.ask("tell me when the full submittal of SD-LAN-0054 arrives")   # the as-submitted FULL is cached
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Watching*")
        self.assertEqual([o.get("class") for o in out], [None])                  # no file right after the card
        self.assertEqual(self.check()[1], [])
        self.assertEqual(len(self.watching()), 1)
        full = make_form(self.tmp / "fr54c.pdf", REF54, 0, "commented", extra_pages=2)
        self.cache.put(R54, 0, TX.FULL_RETURNED, full.read_bytes(), 3, TX.RANK_LOCAL, str(full), full.stat().st_mtime)
        out = self.check()[1]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "\U0001F514 *Full submittal arrived (as returned)*")


class TestExpiryCancelList(WatchCase):
    def test_expiry_is_silent_and_the_watch_leaves_the_list(self):
        self.registered()
        self.clock.t += 31 * 86400
        res, out = self.check()
        self.assertEqual(out, [])                                           # the quieter option: nothing is sent
        self.assertEqual(res["expired"], 1)
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.p.watcher.store.counts().get("expired"), 1)
        self.sheet_arrives()
        self.assertEqual(self.check()[1], [])                               # and a late file wakes nothing

    def test_the_expiry_is_configurable(self):
        self.remake(extra={"file_watch": {"expire_days": 2}})
        self.p.watcher.s = FW.settings(self.p.cfg)
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.clock.t += 3 * 86400
        self.assertEqual(self.check()[0]["expired"], 1)

    def test_list_is_one_card(self):
        out = self.ask("what are you watching")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Not watching anything*")
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.ask("inform me when SD-LAN-0061 rev 0 full submittal comes")
        out = self.ask("what are you watching")
        m = self.msgs(out)
        self.assertEqual(len(m), 1)
        lines = m[0].splitlines()
        self.assertEqual(lines[0], "\U0001F514 *Watch list (2)*")
        self.assertTrue(lines[2].startswith("1. *SD-LAN-0054* · Rev 0 · Comment sheet"), lines)
        self.assertTrue(lines[3].startswith("2. *SD-LAN-0061* · Rev 0 · Full submittal"), lines)
        self.assertEqual(self.p.style_problems, [])

    def test_stop_watching_a_number(self):
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.ask("inform me when SD-LAN-0061 rev 0 full submittal comes")
        out = self.ask("stop watching 0054")
        self.assertEqual(len(out), 1)
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F515 *Stopped watching*")
        self.assertEqual([tuple(w["ref"]) for w in self.watching()], [R61])
        self.sheet_arrives()
        self.assertEqual(self.check()[1], [])                                # a cancelled watch never notifies
        out = self.ask("stop watching 0054")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F515 *Nothing to stop*")

    def test_cancel_the_alert_with_one_watch_and_with_several(self):
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        out = self.ask("cancel the alert")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F515 *Stopped watching*")
        self.assertEqual(self.watching(), [])
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.ask("inform me when SD-LAN-0061 rev 0 full submittal comes")
        out = self.ask("cancel the alert")                                  # which one? one card, nothing cancelled
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *Which one to stop?*")
        self.assertEqual(len(self.watching()), 2)
        out = self.ask("stop all alerts")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F515 *Stopped watching*")
        self.assertEqual(self.watching(), [])

    def test_a_swipe_reply_to_the_watching_card_cancels_that_one(self):
        out = self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.ask("inform me when SD-LAN-0061 rev 0 full submittal comes")
        out2 = self.ask_quoting("cancel the alert", self.bot_said(self.msgs(out)[0]))
        self.assertEqual(self.msgs(out2)[0].splitlines()[0], "\U0001F515 *Stopped watching*")
        self.assertEqual([tuple(w["ref"]) for w in self.watching()], [R61])

    def test_arabic_cancel_and_list(self):
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        out = self.ask("شو تراقب")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F514 *قائمة المراقبة (1)*")
        out = self.ask("الغي التنبيه")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F515 *تم إيقاف المراقبة*")
        self.assertEqual(self.watching(), [])


class TestRestartAndRounds(WatchCase):
    def test_a_watch_survives_a_restart_and_the_start_checks_at_once(self):
        self.registered()
        self.sheet_arrives()                                                  # arrived while the PC was off
        cfg = self.p.cfg
        p2, _ = self.pilot(cfg, self.model, messages_db=self.msgdb)
        p2.watcher.threaded = False
        p2.watcher.sync_state = self.tmp / "dc_autosync.json"
        n = len(self.dry())
        self.clock.t += 5
        p2.tick()                                                             # what Pilot.start() does
        out = self.dry()[n:]
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], ARRIVED)
        self.assertEqual(p2.watcher.store.active(), [])

    def test_a_round_is_due_at_start_every_thirty_minutes_and_after_a_sync(self):
        w = self.p.watcher
        self.assertTrue(w.due())                                              # start
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        w.check()
        self.assertFalse(w.due())
        self.clock.t += 29 * 60
        self.assertFalse(w.due())
        self.clock.t += 2 * 60
        self.assertTrue(w.due())                                              # 30 min
        w.check()
        self.assertFalse(w.due())
        self.clock.t += 120
        (self.tmp / "dc_autosync.json").write_text("{}", encoding="utf-8")    # the autosync round finished
        self.assertTrue(w.due())                                              # right after the sync
        w.check()
        self.assertFalse(w.due())
        self.sheet_arrives()                                                  # the sync filled the cache
        self.clock.t += 120
        (self.tmp / "dc_autosync.json").write_text('{"a": 1}', encoding="utf-8")
        import os
        os.utime(self.tmp / "dc_autosync.json", (self.clock.t, self.clock.t + 100))
        n = len(self.dry())
        w.tick()
        self.assertEqual(len(self.dry()) - n, 1)

    def test_a_round_does_nothing_with_the_feature_off_or_under_the_kill_switch(self):
        self.registered()
        self.sheet_arrives()
        self.p.stop_file.write_text("x", encoding="utf-8")
        self.addCleanup(lambda: self.p.stop_file.unlink(missing_ok=True))
        self.assertEqual(self.check()[1], [])
        self.p.stop_file.unlink()
        self.p.watcher.s["enabled"] = False
        self.assertEqual(self.check()[1], [])
        self.assertFalse(self.p.watcher.due())

    def test_the_round_runs_in_its_own_thread_from_the_pilot_tick(self):
        self.registered()
        self.sheet_arrives()
        self.p.watcher.threaded = True
        n = len(self.dry())
        self.clock.t += 5
        self.p.tick()
        self.p.watcher.wait()
        self.assertEqual(len(self.dry()) - n, 1)

    def test_a_sender_who_is_no_longer_privileged_is_dropped_without_a_message(self):
        self.registered()
        self.sheet_arrives()
        self.p.role_fn = lambda jid, cfg: "viewer"
        self.assertEqual(self.check()[1], [])
        self.assertEqual(self.watching(), [])


class TestReplyModes(WatchCase):
    def test_silent_holds_the_notification_and_the_watch_stays_until_the_mode_allows_it(self):
        self.registered()
        self.sheet_arrives()
        self.p.reply_modes.modes[OWNER] = "silent"
        res, out = self.check()
        self.assertEqual((res["held"], out), (1, []))
        self.assertEqual(len(self.watching()), 1)
        self.assertEqual(self.p.reply_modes.held, {})                         # not counted as a held reply of the contact
        del self.p.reply_modes.modes[OWNER]
        res, out = self.check()
        self.assertEqual(len(out), 1)
        self.assertEqual(self.watching(), [])

    def test_commands_only_still_gets_the_arrival_however_long_after_the_order(self):
        """A watch is an explicit order: in Commands only the confirmation is delivered, and the arrival hours later is
        the answer to that order (no command in the last 10 minutes needed)."""
        self.p.reply_modes.modes[OWNER] = "commands_only"
        out = self.ask("Please inform me when SD-LAN-0054 comment sheet comes")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "🔔 *Watching*")     # the confirmation is delivered
        self.assertEqual(len(self.watching()), 1)
        self.clock.t += 5 * 3600                                                      # hours later, no command since
        self.assertFalse(self.p.reply_modes.command_recent(OWNER))
        self.assertEqual(self.check()[1], [])                                         # not there yet: nothing
        self.sheet_arrives()
        res, out = self.check()
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertEqual(out[0]["class"], "request")
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], ARRIVED)
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.p.reply_modes.held, {})
        # right after the arrival, every other reply to that contact is still held: nothing is contact-wide
        ob = self.p.outbox
        for i, (klass, origin) in enumerate(((None, None), ("reply", "engine"), ("reply", "model"))):
            self.assertEqual(ob.enqueue(OWNER, "x", f"k{i}", self.clock.t, klass, origin)["reason"], "reply_mode_held")
        self.assertEqual(ob.enqueue_file(OWNER, Path("x.pdf"), "kf", self.clock.t, "request", "files")["reason"],
                         "reply_mode_held")

    def test_commands_only_gets_the_plain_text_arrival_when_the_file_cannot_go(self):
        self.p.reply_modes.modes[OWNER] = "commands_only"
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.sheet_arrives()
        for f in (self.cache_dir).rglob("*comment_sheet*.pdf"):
            f.unlink()                                                                 # the file cannot be sent
        self.clock.t += 4 * 3600
        res, out = self.check()
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertIsNone(out[0].get("class"))
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], ARRIVED)
        self.assertIn("could not attach", out[0]["payload"]["message"])
        self.assertEqual(self.watching(), [])
        self.assertEqual(self.p.outbox.enqueue(OWNER, "x", "k9", self.clock.t, "reply", "engine")["reason"],
                         "reply_mode_held")

    def test_silent_holds_even_the_arrival_at_the_outbox_gate(self):
        self.p.reply_modes.modes[OWNER] = "silent"
        ob = self.p.outbox
        self.assertEqual(ob.enqueue(OWNER, "x", "k1", self.clock.t, "reply", "watch")["reason"], "reply_mode_held")
        self.assertEqual(ob.enqueue_file(OWNER, Path("x.pdf"), "kf", self.clock.t, "request", "watch")["reason"],
                         "reply_mode_held")

    def test_commands_only_cancel_and_list_are_commands_too(self):
        self.p.reply_modes.modes[OWNER] = "commands_only"
        self.ask("inform me when SD-LAN-0054 comment sheet comes")
        self.clock.t += 3600
        out = self.ask("what are you watching")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "🔔 *Watch list (1)*")
        self.clock.t += 3600
        out = self.ask("stop watching 0054")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "🔕 *Stopped watching*")
        self.clock.t += 3600
        self.assertEqual(self.ask("thanks, what a day"), [])                          # everyday chat: quiet

    def test_the_outbox_gate_also_holds_it(self):
        """Belt and braces: even if the watcher's own pre-check were bypassed, the outbox gate refuses the send and the
        watch is not marked done."""
        self.registered()
        self.sheet_arrives()
        self.p.reply_modes.modes[OWNER] = "silent"
        self.p.watcher._gated = lambda sender: False
        res, out = self.check()
        self.assertEqual(out, [])
        self.assertEqual(len(self.watching()), 1)


class TestPanelView(WatchCase):
    def test_the_panel_sees_reference_kind_and_age_only(self):
        from zevbot.panel.status import Status
        self.registered()
        self.clock.t += 2 * 86400
        st = Status(lambda: {}, self.tmp, self.p.state.path.parent, clock=self.clock)
        rows = st.watches()
        self.assertEqual(rows, [{"ref": "SD-LAN-0054", "rev": 0, "kind": "comment_sheet", "status": "active", "age_days": 2.0}])
        self.assertEqual(st.dashboard()["watches"], rows)
        self.assertNotIn("skey", json.dumps(rows))
        self.p.watcher.store.end(self.watching()[0]["id"], "cancelled")
        self.assertEqual(st.watches(), [])


class TestResponderFacts(unittest.TestCase):
    def test_the_identity_facts_and_the_owner_prompt_say_the_bot_can_alert(self):
        facts = RS.identity_facts({}, "sonnet")
        self.assertIn("File alerts: on", facts)
        self.assertIn("Never say you cannot set up alerts", facts)
        prompt = RS.build_prompt("owner", "inform me when it comes", [], 1000)
        self.assertIn("DOES watch for a file", prompt)
        self.assertIn("Never say you can't set up alerts", prompt)
        self.assertNotIn("DOES watch for a file", RS.build_prompt("dc", "hi", [], 1000))   # alerts are for the owners


class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-watch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.t = [1000.0]
        self.store = FW.WatchStore(self.tmp / "w.json", clock=lambda: self.t[0])

    def test_add_dedupes_caps_and_ends(self):
        st, rec = self.store.add("k1", R54, 0, "comment_sheet", "en", "X", 30, 2)
        self.assertEqual(st, "new")
        self.assertEqual(self.store.add("k1", R54, 0, "comment_sheet", "en", "X", 30, 2)[0], "dup")
        self.assertEqual(self.store.add("k1", R54, 0, "full", "en", "X", 30, 2)[0], "new")
        self.assertEqual(self.store.add("k1", R54, 1, "full", "en", "X", 30, 2)[0], "cap")
        self.assertEqual(self.store.add("k2", R54, 0, "comment_sheet", "en", "X", 30, 2)[0], "new")   # another sender
        self.store.end(rec["id"], "cancelled")
        self.assertEqual(self.store.add("k1", R54, 1, "full", "en", "X", 30, 2)[0], "new")
        self.assertEqual(self.store.add("k1", R54, 0, "comment_sheet", "en", "X", 30, 3)[0], "new")   # a new watch of an ended one

    def test_expiry_and_forgetting(self):
        self.store.add("k1", R54, 0, "comment_sheet", "en", "X", 1, 20)
        self.t[0] += 86400 + 1
        self.assertEqual(len(self.store.expire_due()), 1)
        self.assertEqual(self.store.active(), [])
        self.t[0] += FW.KEEP_ENDED_S + 10
        self.store.note_missing("k1", R54, 0, "")                               # any write forgets the old records
        self.assertEqual(self.store.counts(), {})

    def test_the_last_not_found_card_is_context_for_six_hours(self):
        self.store.note_missing("k1", R54, 0, "comment_sheet")
        self.assertEqual(self.store.last_missing("k1")["kind"], "comment_sheet")
        self.assertIsNone(self.store.last_missing("k2"))
        self.t[0] += FW.CONTEXT_S + 1
        self.assertIsNone(self.store.last_missing("k1"))

    def test_settings(self):
        self.assertEqual(FW.settings({})["expire_days"], 30)
        s = FW.settings({"file_watch": {"expire_days": "x", "max_per_sender": 5, "check_minutes": 1, "enabled": False}})
        self.assertEqual((s["expire_days"], s["max_per_sender"], s["check_minutes"], s["enabled"]), (30, 5, 5, False))


if __name__ == "__main__":
    unittest.main()
