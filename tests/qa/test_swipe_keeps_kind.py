"""QA-18 (owner decision, 19 Nov): a swipe-reply to one of the bot's cover sheet messages keeps that message's kind unless
the new words name another. Typed and voice, English and Arabic, a quoted caption / 'Send this?' card / not-found card /
progress card, a kind named or not, a quote over 24 h old. Synthetic refs only (the suite's MAT-LAN-0016 / 0050 rows);
no WhatsApp send, no network, no `claude -p`."""
from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0
from tests.zevbot import test_voice as V
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_media_support import MediaCase

CS = T0.CS
REF = "MAT-LAN-0016"
EN, AR = TX.TEXT["en"], TX.TEXT["ar"]
COMMENTED_EN, COMMENTED_AR = EN["kind"][CS.COMMENTED], AR["kind"][CS.COMMENTED]
CLEAN_EN, SIGNED_EN = EN["kind"][CS.FRESH_CLEAN], EN["kind"][CS.FRESH_SIGNED]
CLEAN_AR, SIGNED_AR = AR["kind"][CS.FRESH_CLEAN], AR["kind"][CS.FRESH_SIGNED]


def head(o) -> str:
    """The heading of a message without its emoji and its bold marks."""
    return re.sub(r"^[^\w؀-ۿ]+", "", o["payload"]["message"].splitlines()[0].replace("*", "")).strip()


def files(out) -> list:
    return [o for o in out if o.get("class") == "request"]


def kinds_of(out) -> list[str]:
    """The heading of every file's caption, in order."""
    return [head(o) for o in files(out)]


def has(out, label: str) -> bool:
    return any(label in h for h in kinds_of(out))


class SwipeCase(MediaCase):
    """The pilot of tests.zevbot.test_transmittals.TestPilot, without its tests."""

    make = T0.TestPilot.make
    put_row = T0.TestPilot.put_row
    bot_said = T0.TestPilot.bot_said
    topic_rows_db = T0.TestPilot.topic_rows_db

    def setUp(self):
        super().setUp()
        self.cache_dir = self.tmp / "tx"
        self.index = T0.make_index(self.tmp / "index.sqlite", T0.ROWS)
        self.cache = TX.Cache(self.cache_dir)
        k = "HVP-PLAZA-MAT-LAN-NGB-KES-0016"
        for rev, kind, src in ((0, CS.COMMENTED, "commented"), (1, CS.COMMENTED, "commented"),
                               (1, CS.FRESH_CLEAN, "clean"), (1, CS.FRESH_SIGNED, "signed")):
            p = T0.make_form(self.tmp / f"s{rev}{kind}.pdf", k, rev, src)
            self.cache.put(("MAT", "LAN", 16), rev, kind, p.read_bytes(), 1, TX.RANK_LOCAL, str(p), p.stat().st_mtime)
        self.model = T0._Model()
        self.make()
        self.topic_rows_db()

    def ask(self, text, who=OWNER):
        self.clock.t += 1500                       # the outbox paces a chat's sends: a quiet gap before every message
        return T0.TestPilot.ask(self, text, who)

    def ask_quoting(self, text, quote_id, who=OWNER):
        """A swipe-reply: the inbound row carries reply_to_message_id before the event arrives."""
        self.clock.t += 1500
        self.put_row(f"T{self.clock.t + 5}", who, text, False, reply_to=quote_id, ts_back=-4)
        return T0.TestPilot.ask(self, text, who)

    def said(self, out, i: int = 0) -> str:
        """The bot's i-th message of `out` as the bridge stored it (a swipe-reply can quote it); -> its id."""
        return self.bot_said(out[i]["payload"]["message"])


class TestSwipeKeepsTheQuotedKind(SwipeCase):
    def test_a_commented_caption_swiped_with_an_again_phrase_sends_the_commented_copy_again(self):
        for text in ("send it again", "this one", "again", "resend", "the same", "send again please", "send this one"):
            out = self.ask(f"commented copy of {REF} rev 1")
            self.assertEqual(kinds_of(out)[0], COMMENTED_EN, out)
            out = self.ask_quoting(text, self.said(out))
            self.assertTrue(files(out), (text, out))
            self.assertEqual(kinds_of(out)[0], COMMENTED_EN, text)
            self.assertIn("Rev 1", out[0]["payload"]["message"], text)
            self.assertFalse(has(out, "Fresh"), text)
        self.assertEqual(self.model.calls, [])

    def test_the_default_kind_of_a_returned_revision_is_kept_too(self):
        out = self.ask(f"cover page of {REF}")                      # returned: MASTER LOGS decides = the commented copy
        self.assertEqual(kinds_of(out)[0], COMMENTED_EN)
        out = self.ask_quoting("send it again", self.said(out))
        self.assertEqual(kinds_of(out)[0], COMMENTED_EN)

    def test_the_next_and_the_named_revision_keep_the_kind(self):
        out = self.ask(f"commented copy of {REF} rev 0")
        bot = self.said(out)
        nxt = self.ask_quoting("the next revision", bot)
        self.assertEqual(kinds_of(nxt)[0], COMMENTED_EN)
        self.assertIn("Rev 1", nxt[0]["payload"]["message"])
        for text in ("what about rev 1", "rev 1", "rev 1 again"):
            out2 = self.ask_quoting(text, bot)
            self.assertEqual(kinds_of(out2)[0], COMMENTED_EN, text)
            self.assertIn("Rev 1", out2[0]["payload"]["message"], text)
        none = self.ask_quoting("the next revision", self.said(nxt))   # Rev 2 is not in MASTER LOGS: one card, no guess
        self.assertEqual(files(none), [])
        self.assertIn("Rev 2", none[0]["payload"]["message"])

    def test_arabic_again_phrases(self):
        out = self.ask(f"commented copy of {REF} rev 1")
        bot = self.said(out)
        for text in ("نفسه", "ارسلها مرة ثانية", "ارسلها مرة اخرى", "ابي نفسها", "مرة ثانية"):
            out2 = self.ask_quoting(text, bot)
            self.assertEqual(kinds_of(out2)[0], COMMENTED_AR, text)        # the Arabic caption of the commented copy
            self.assertEqual(len(files(out2)), 1, text)
        nxt = self.ask(f"commented copy of {REF} rev 0")
        out3 = self.ask_quoting("المراجعة التالية", self.said(nxt))
        self.assertEqual(kinds_of(out3)[0], COMMENTED_AR)
        self.assertIn("1", out3[0]["payload"]["message"])
        self.assertEqual(self.model.calls, [])

    def test_a_fresh_card_keeps_fresh_and_the_signed_one_names_a_kind(self):
        out = self.ask(f"fresh cover page of {REF}")
        self.assertEqual(kinds_of(out), [CLEAN_EN, SIGNED_EN])
        clean_id = self.said(out, 0)
        self.assertEqual(kinds_of(self.ask_quoting("send it again", clean_id)), [CLEAN_EN, SIGNED_EN])   # the request's kind
        self.assertEqual(kinds_of(self.ask_quoting("نفسه", clean_id)), [CLEAN_AR, SIGNED_AR])
        self.assertEqual(kinds_of(self.ask_quoting("what about rev 1", clean_id)), [CLEAN_EN, SIGNED_EN])
        self.assertEqual(kinds_of(self.ask_quoting("the signed one", clean_id)), [SIGNED_EN])
        self.assertEqual(kinds_of(self.ask_quoting("الموقعة", clean_id)), [SIGNED_AR])
        self.assertEqual(kinds_of(self.ask_quoting("the clean one", clean_id)), [CLEAN_EN])

    def test_a_signed_request_stays_signed(self):
        out = self.ask(f"signed cover page of {REF}")
        self.assertEqual(kinds_of(out), [SIGNED_EN])
        self.assertEqual(kinds_of(self.ask_quoting("again", self.said(out))), [SIGNED_EN])

    def test_a_kind_named_in_the_swipe_wins(self):
        commented = self.said(self.ask(f"commented copy of {REF} rev 1"))
        self.assertEqual(kinds_of(self.ask_quoting("the signed one", commented)), [SIGNED_EN])
        fresh = self.said(self.ask(f"fresh cover page of {REF}"))
        self.assertEqual(kinds_of(self.ask_quoting("the commented one", fresh)), [COMMENTED_EN])
        self.assertEqual(kinds_of(self.ask_quoting("send the commented one again", fresh)), [COMMENTED_EN])
        out = self.ask_quoting("full copy", commented)                      # the full submittal is not cached: a card
        self.assertEqual(files(out), [])
        self.assertIn("ull submittal", head(out[0]))
        self.assertNotIn(COMMENTED_EN, head(out[0]))
        out = self.ask_quoting("full copy with comment sheet", commented)
        self.assertEqual(files(out), [])
        self.assertIn("ull submittal", head(out[0]))
        out = self.ask_quoting("full submittal", fresh)
        self.assertIn("ull submittal", head(out[0]))

    def test_a_not_found_card_of_a_kind_keeps_the_kind(self):
        out = self.ask(f"full submittal of {REF}")                           # not cached: a not-found card, nothing sent
        self.assertEqual(files(out), [])
        card = self.said(out)
        self.assertIn("ull submittal", head(out[0]))
        for text in ("send it again", "this one", "rev 0", "what about rev 0"):
            out2 = self.ask_quoting(text, card)
            self.assertEqual(files(out2), [], text)
            self.assertIn("ull submittal", head(out2[0]), text)
            if "0" in text:
                self.assertIn("Rev 0", out2[0]["payload"]["message"], text)
        signed = self.ask_quoting("the signed one", card)                    # another kind named
        self.assertEqual(kinds_of(signed), [SIGNED_EN])

    def test_a_not_found_card_in_arabic(self):
        out = self.ask(f"التقديم الكامل {REF}")
        self.assertEqual(files(out), [])
        out2 = self.ask_quoting("ارسلها مرة ثانية", self.said(out))
        self.assertEqual(files(out2), [])
        self.assertIn(AR["kind_miss"][TX.FULL], out2[0]["payload"]["message"])

    def test_a_send_this_card_keeps_its_kind_for_a_revision_but_again_is_left_to_yes(self):
        out = self.ask(f"send me commented copy {REF} for the meeting")      # extra words ignored: 'Send this?'
        self.assertEqual(files(out), [])
        self.assertEqual(head(out[0]), EN["h_confirm"])
        card = self.said(out)
        out2 = self.ask_quoting("rev 0", card)
        self.assertEqual(kinds_of(out2)[0], COMMENTED_EN)
        self.assertIn("Rev 0", out2[0]["payload"]["message"])
        self.model.calls.clear()
        out3 = self.ask_quoting("send it again", card)                       # nothing was sent: not read as a request
        self.assertEqual(files(out3), [])
        self.assertEqual(len(self.model.calls), 1)
        out4 = self.ask_quoting("yes", card)                                 # the confirm itself is unchanged
        self.assertEqual(kinds_of(out4)[0], COMMENTED_EN)

    def test_next_and_previous_on_a_message_without_a_kind_send_nothing(self):
        """A status card or a plain chat answer naming one submittal has no kind: 'next' is not a request for a sheet."""
        status = "\U0001F4CB *MAT-LAN-0016*\nIrrigation system\nRev 0 is Code C, returned 10 Jun 2026."
        chat = "MAT-LAN-0016 Rev 0 was rejected; Rev 1 is approved as noted."
        for text in ("next", "the next one", "newer", "التالي", "previous", "the next revision", "again"):
            for said in (status, chat):
                self.model.calls.clear()
                out = self.ask_quoting(text, self.bot_said(said))
                self.assertEqual(files(out), [], (text, said))
                self.assertFalse(any("cover sheet" in o["payload"]["message"].lower() for o in out), (text, said))
                self.assertEqual(len(self.model.calls), 1, (text, said))           # the chat path answers

    def test_a_step_on_a_send_this_card_does_not_skip_the_yes(self):
        out = self.ask(f"send me commented copy {REF} rev 0 for the meeting")
        card = self.said(out)
        self.model.calls.clear()
        for text in ("the next revision", "next", "التالي"):
            out2 = self.ask_quoting(text, card)
            self.assertEqual(files(out2), [], text)
        self.assertEqual(len(self.model.calls), 3)
        self.assertEqual(kinds_of(self.ask_quoting("yes", card))[0], COMMENTED_EN)   # the confirm still works

    def test_a_quote_over_24_hours_old_is_ignored(self):
        out = self.ask(f"commented copy of {REF} rev 1")
        old = self.bot_said(out[0]["payload"]["message"], ts_back=25 * 3600)
        out2 = self.ask_quoting("send it again", old)
        self.assertEqual(files(out2), [])
        self.assertEqual(len(self.model.calls), 1)

    def test_the_record_itself_expires_after_24_hours(self):
        out = self.ask(f"commented copy of {REF} rev 1")
        text = out[0]["payload"]["message"]
        self.assertIsNotNone(self.p.card_kinds.find(self.p.state.hid(OWNER), text))
        self.clock.t += 25 * 3600
        self.assertIsNone(self.p.card_kinds.find(self.p.state.hid(OWNER), text))

    def test_without_a_swipe_nothing_changes(self):
        self.ask(f"commented copy of {REF} rev 1")
        for text in ("send it again", "this one", "again", "resend", "the next revision", "نفسه", "ارسلها مرة ثانية"):
            self.model.calls.clear()
            out = self.ask(text)
            self.assertEqual(files(out), [], text)
            self.assertEqual(len(self.model.calls), 1, text)                 # plain chat, as before
        out = self.ask(f"fresh cover page of {REF}")                          # a typed request that names a kind
        self.assertEqual(kinds_of(out), [CLEAN_EN, SIGNED_EN])
        out = self.ask(f"cover page of {REF} rev 0")                          # a plain one: MASTER LOGS decides
        self.assertEqual(kinds_of(out)[0], COMMENTED_EN)

    def test_a_typed_request_that_names_a_reference_is_a_new_request(self):
        fresh = self.said(self.ask(f"fresh cover page of {REF}"))
        out = self.ask_quoting(f"commented copy of {REF} rev 0", fresh)
        self.assertEqual(kinds_of(out)[0], COMMENTED_EN)
        self.assertIn("Rev 0", out[0]["payload"]["message"])

    def test_a_status_card_or_a_message_without_a_kind_is_never_guessed(self):
        card = self.bot_said(f"\U0001F4C4 *Status:* {REF} Rev 1 is Revise & Resubmit")      # a DC status card: no kind
        out = self.ask_quoting("send it again", card)
        self.assertEqual(files(out), [])
        self.assertEqual(len(self.model.calls), 1)
        out = self.ask_quoting("what about rev 1", card)                      # a revision only: the old default kind
        self.assertEqual(kinds_of(out)[0], COMMENTED_EN)                      # (rev 1 is returned: MASTER LOGS decides)

    def test_the_heading_is_the_fallback_when_no_record_exists(self):
        out = self.ask(f"commented copy of {REF} rev 1")
        bot = self.said(out)
        self.p.card_kinds.path.unlink()
        again = self.ask_quoting("send it again", bot)
        self.assertEqual(kinds_of(again)[0], COMMENTED_EN)
        fresh = self.said(self.ask(f"fresh cover page of {REF}"), 1)         # the signed caption
        self.p.card_kinds.path.unlink()
        self.assertEqual(kinds_of(self.ask_quoting("again", fresh)), [SIGNED_EN])   # the heading names the one kind
        self.p.card_kinds.path.write_text("{ not json", encoding="utf-8")       # a damaged file is empty, never a crash
        self.assertEqual(kinds_of(self.ask_quoting("again", bot))[0], COMMENTED_EN)

    def test_the_caption_with_the_file_name_the_bridge_adds_is_found(self):
        out = self.ask(f"commented copy of {REF} rev 1")
        caption = out[0]["payload"]["message"]
        bot = self.bot_said(f"{caption} HVP-PLAZA-MAT-LAN-NGB-KES-0016 Rev 01 Commented.pdf")
        self.p.card_kinds.path.write_text("{}", encoding="utf-8")
        rec = self.p.card_kinds.find(self.p.state.hid(OWNER), caption)
        self.assertIsNone(rec)
        self.ask(f"commented copy of {REF} rev 1")                            # recorded again
        self.assertIsNotNone(self.p.card_kinds.find(self.p.state.hid(OWNER),
                                                    f"{caption} HVP-PLAZA-MAT-LAN-NGB-KES-0016 Rev 01 Commented.pdf"))
        self.assertEqual(kinds_of(self.ask_quoting("again", bot))[0], COMMENTED_EN)

    def test_another_senders_record_is_never_used(self):
        out = self.ask(f"commented copy of {REF} rev 1")
        text = out[0]["payload"]["message"]
        self.assertIsNone(self.p.card_kinds.find(self.p.state.hid(SECOND), text))


class TestSwipeKeepsTheKindOnDemand(SwipeCase):
    """A progress card of a lookup that takes a moment is a cover sheet message of ours too."""
    FULL50 = T0.TestPilot.FULL50
    od_setup = T0.TestPilot.od_setup
    ask_od = T0.TestPilot.ask_od
    fake_mail = T0.TestPilot.fake_mail
    cache_rows = T0.TestPilot.cache_rows

    def test_a_progress_card_keeps_its_kind(self):
        self.od_setup({"gmail_fetch": True})
        self.p.messages_db = self.msgdb                                       # od_setup built a new pilot
        self.p.tx_fetcher = self.fake_mail()
        out = self.ask_od("fresh cover page of MAT-LAN-0050")
        self.assertEqual(head(out[0]), "Fetching fresh cover sheet")
        self.assertEqual(len(files(out)), 1)
        progress = self.said(out, 0)
        self.assertEqual(self.p.card_kinds.find(self.p.state.hid(OWNER), out[0]["payload"]["message"])["kind"], "fresh")
        n = len(self.dry())
        self.ask_quoting("send it again", progress)
        self.p.wait_on_demand()
        again = self.dry()[n:]
        self.assertEqual(kinds_of(again), [SIGNED_EN])                      # cached now: the fresh sheet, not the commented one
        out3 = self.ask_quoting("the commented one", progress)
        self.assertEqual(files(out3), [])                                      # another kind named: a card, nothing cached


class TestPieces(unittest.TestCase):
    def test_card_followup_reads_only_known_words(self):
        f = TX.card_followup
        for text in ("send it again", "this one", "again", "resend", "re-send", "the same", "same one", "once more",
                     "send it once more", "one more time", "ok send it again please", "نفسه", "ارسلها مرة ثانية",
                     "ارسلها مره اخرى", "كمان مرة"):
            self.assertTrue(f(text).repeat, text)
            self.assertEqual((f(text).kind, f(text).rev, f(text).step), ("", None, 0), text)
        self.assertEqual(f("the next revision").step, 1)
        self.assertEqual(f("next rev").step, 1)
        self.assertEqual(f("the previous revision").step, -1)
        self.assertEqual(f("المراجعة التالية").step, 1)
        self.assertEqual(f("what about rev 1").rev, 1)
        self.assertEqual(f("the signed one").kind, CS.FRESH_SIGNED)
        self.assertEqual(f("the commented one again").kind, CS.COMMENTED)
        self.assertTrue(f("the commented one again").repeat)
        for text in ("hello", "thanks", "ok", "yes this one", "send it", "send ahmed again", "again and again please call me",
                     "next week", "rev 2 next", "next previous", "full copy", "cover page", "", "what is the status"):
            self.assertIsNone(f(text), text)

    def test_card_kind_reads_a_heading(self):
        k = TX.card_kind
        self.assertEqual(k(f"\U0001F4EC *{COMMENTED_EN}*\n\U0001F4C4 *Ref:* X Rev 1"), CS.COMMENTED)
        self.assertEqual(k(f"\U0001F195 *{CLEAN_EN}*"), CS.FRESH_CLEAN)
        self.assertEqual(k(f"\U0001F58B️ *{SIGNED_AR}*"), CS.FRESH_SIGNED)
        self.assertEqual(k("⏳ *Fetching signed fresh cover sheet*"), CS.FRESH_SIGNED)
        self.assertEqual(k("\U0001F50E *Commented cover sheet not found*"), CS.COMMENTED)
        self.assertEqual(k("\U0001F50E *Full submittal not available yet*"), TX.FULL)
        self.assertEqual(k("\U0001F50E *Comment sheet not found*"), TX.COMMENT)
        self.assertEqual(k("\U0001F4AC *Comment sheet*\n\U0001F4C4 *Ref:* X Rev 1"), None)      # may be a commented copy's part
        self.assertEqual(k(TX.confirm_text("en", CS.COMMENTED, REF, 1)), CS.COMMENTED)
        self.assertEqual(k(TX.confirm_text("ar", TX.FULL, REF, None)), TX.FULL)
        self.assertIsNone(k(TX.confirm_text("en", "", REF, None)))
        for text in ("", "hello", "\U0001F4C4 *Status:* MAT-LAN-0016 is under review", f"{COMMENTED_EN} is what I need"):
            self.assertIsNone(k(text), text)
        self.assertTrue(TX.is_confirm_card(TX.confirm_text("en", CS.COMMENTED, REF, 1)))
        self.assertFalse(TX.is_confirm_card(f"\U0001F4EC *{COMMENTED_EN}*"))

    def test_the_store(self):
        with tempfile.TemporaryDirectory() as d:
            now = [1000.0]
            s = TX.CardKinds(Path(d) / "k.json", clock=lambda: now[0])
            s.put("a", "*Hello*  there", CS.COMMENTED, ("MAT", "LAN", 16), 1)
            s.put("a", "no kind", "", ("MAT", "LAN", 16), 1)                         # an unknown kind is never kept
            s.put("a", "a card", TX.FULL, ("MAT", "LAN", 16), None, proposal=True)
            rec = s.find("a", "Hello there")                                          # the same text, markup aside
            self.assertEqual((rec["kind"], rec["ref"], rec["rev"], rec["proposal"]),
                             (CS.COMMENTED, ["MAT", "LAN", 16], 1, False))
            self.assertIsNone(s.find("a", "no kind"))
            self.assertIsNone(s.find("b", "Hello there"))
            self.assertTrue(s.find("a", "a card")["proposal"])
            self.assertIsNotNone(s.find("a", "Hello there file name.pdf"))            # the bridge adds the file name
            self.assertIsNone(s.find("a", "Hello there file name.txt"))
            now[0] += 24 * 3600 + 1
            self.assertIsNone(s.find("a", "Hello there"))
            for i in range(100):
                s.put("a", f"m{i}", CS.COMMENTED, ("MAT", "LAN", 16), 1)
            self.assertLessEqual(len(s._load()["a"]), TX.CardKinds.KEEP)
            self.assertIsNotNone(s.find("a", "m99"))
            (Path(d) / "k.json").write_text("[1, 2]", encoding="utf-8")
            self.assertIsNone(s.find("a", "m99"))


class TestSwipeKeepsTheKindByVoice(MediaCase):
    """A swipe-reply voice note carries its quote (the bridge keeps it in raw_proto): the same rule applies."""
    row = V.TestSwipeReplyVoiceNote.row

    def typed(self, text, reply_to=None):
        self.clock.t += 1500                       # the outbox paces a chat's sends: a quiet gap before every message
        return V.TestSwipeReplyVoiceNote.typed(self, text, reply_to)

    def voice(self, text, conf, quote_id):
        self.clock.t += 1500
        return V.TestSwipeReplyVoiceNote.voice(self, text, conf, quote_id)

    @staticmethod
    def texts_of(out):
        return [o["payload"]["message"] for o in out]

    def setUp(self):
        super().setUp()
        self.cache_dir = self.tmp / "tx"
        self.index = T0.make_index(self.tmp / "index.sqlite", T0.ROWS)
        self.cache = TX.Cache(self.cache_dir)
        k = "HVP-PLAZA-MAT-LAN-NGB-KES-0016"
        for rev, kind, src in ((0, CS.COMMENTED, "commented"), (1, CS.COMMENTED, "commented"),
                               (1, CS.FRESH_CLEAN, "clean"), (1, CS.FRESH_SIGNED, "signed")):
            f = T0.make_form(self.tmp / f"s{rev}{kind}.pdf", k, rev, src)
            self.cache.put(("MAT", "LAN", 16), rev, kind, f.read_bytes(), 1, TX.RANK_LOCAL, str(f), f.stat().st_mtime)
        self.model = T0._Model()
        cfg = self.mcfg(roles={OWNER: "owner", SECOND: "dc"}, voice={"enabled": True})
        cfg["paths"]["gmail_index"] = str(self.index)
        cfg["transmittals"] = {"dir": str(self.cache_dir)}
        self.msgdb = self.tmp / "messages.db"
        con = sqlite3.connect(self.msgdb)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, "
                    "reply_to_sender_jid TEXT, raw_proto BLOB, PRIMARY KEY (id, chat_jid))")
        con.commit()
        con.close()
        self.p, _ = self.pilot(cfg, self.model, messages_db=self.msgdb)
        self.p.od_progress_s = 0
        self.ft = self.p.voice.tr = V.FakeTranscriber()
        self.n = 0

    def card(self, text: str):
        out = self.typed(text)
        self.n += 1
        self.row(f"BOT{self.n}", out[0]["payload"]["message"], True, ts_back=2)
        return f"BOT{self.n}", out

    def test_voice_again_phrases_keep_the_commented_kind_like_typed_text(self):
        bot, first = self.card(f"commented copy of {REF} rev 1")
        self.assertEqual(kinds_of(first)[0], COMMENTED_EN)
        for words in ("send it again", "this one", "resend", "the same"):
            typed = self.typed(words, reply_to=bot)
            spoken = self.voice(words, 0.9, bot)
            self.assertEqual(kinds_of(spoken), [COMMENTED_EN], words)
            self.assertEqual(self.texts_of(spoken), self.texts_of(typed), words)
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.p.style_problems, [])

    def test_voice_arabic_keeps_the_kind(self):
        bot, _ = self.card(f"commented copy of {REF} rev 1")
        for words in ("نفسه", "ارسلها مرة ثانية"):
            spoken = self.voice(words, 0.9, bot)
            self.assertEqual(kinds_of(spoken), [COMMENTED_AR], words)
        fresh, _ = self.card(f"fresh cover page of {REF}")
        self.assertEqual(kinds_of(self.voice("نفسه", 0.9, fresh)), [CLEAN_AR, SIGNED_AR])

    def test_a_voice_note_that_names_a_kind_gets_that_kind(self):
        fresh, _ = self.card(f"fresh cover page of {REF}")
        self.assertEqual(kinds_of(self.voice("the commented one", 0.9, fresh)), [COMMENTED_EN])
        self.assertEqual(kinds_of(self.voice("the signed one", 0.9, fresh)), [SIGNED_EN])
        self.assertEqual(kinds_of(self.voice("send it again", 0.9, fresh)), [CLEAN_EN, SIGNED_EN])

    def test_a_voice_note_without_a_quote_does_not_resend(self):
        self.card(f"commented copy of {REF} rev 1")
        out = self.voice("send it again", 0.9, None)
        self.assertEqual(files(out), [])

    def test_a_voice_note_quoting_a_message_older_than_24_hours_is_ignored(self):
        _bot, first = self.card(f"commented copy of {REF} rev 1")
        self.row("OLD1", first[0]["payload"]["message"], True, ts_back=25 * 3600)
        out = self.voice("send it again", 0.9, "OLD1")
        self.assertEqual(files(out), [])


if __name__ == "__main__":
    unittest.main()
