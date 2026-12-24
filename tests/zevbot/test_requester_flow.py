"""Requester-facing approvals wording (phone test TEST-2): small test-phase pass numbers, replies in the writer's
language, no 'مهندس <name>' to an English-writing owner, a compact 'ready' message with only actionable notes."""
from __future__ import annotations

import json
import unittest

from zevbot.approvals import engine as E
from zevbot.approvals import words as W
from zevbot.approvals.engine import Engine
from tests.fixtures.approvals_synthetic import CM, OWNER2, RE, REQ, Env, at


class TestSmallPassNumbers(unittest.TestCase):
    def test_one_digit_numbers_are_pass_numbers(self):
        self.assertEqual(W.parse("NO 2").num, "2")
        self.assertEqual(W.parse("no 12").num, "12")
        self.assertEqual(W.parse("NO TEST-2").num, "2")
        self.assertEqual(W.parse("Yes 1").num, "1")          # an OK word + one pass number
        self.assertIsNone(W.parse("Yes 1 2"))
        self.assertEqual(W.override_num("OVERRIDE 3"), "3")
        self.assertEqual(W.parse("reject 4 wrong truck").reason, "wrong truck")


class TestOwnerPlaysCM(unittest.TestCase):
    """Test phase: the owner (REQ) is requester AND CM; OWNER2 plays the RE. Both write English."""

    def setUp(self):
        self.env = Env(mode="test", cm_jid=REQ, re_jid=OWNER2)
        self.addCleanup(self.env.cleanup)
        self.e = Engine(self.env.cfg, clock=lambda: at(0))
        self.env.draft(1, "k1")
        self.e.create_pass(1, REQ, "k1", lang="en", now=at(0))

    def send(self, who, text, m, mid):
        return self.e.handle(who, text, mid, at(m), now=at(m), role="owner")

    def texts(self, acts, to=None):
        return [a["text"] for a in acts if to is None or a["to"] == to]

    def test_yes_for_a_finished_pass_is_answered_as_requester_in_english(self):
        self.send(REQ, "Yes", 1, "a")
        self.assertEqual(self.e.store.get("1")["state"], E.AWAIT_CM)
        _, acts = self.send(REQ, "approve", 2, "b")
        # the requester acting as CM gets the requester line only (no second 'signed' line)
        self.assertEqual(self.texts(acts, REQ), ["✍️ CM approved, now with the RE"])
        self.send(OWNER2, "ok", 3, "c")
        self.assertEqual(self.e.store.get("1")["state"], E.DONE)
        consumed, acts = self.send(REQ, "Yes", 4, "d")       # nothing waits on them any more: chat
        self.assertFalse(consumed)
        self.assertEqual(self.texts(acts), [])

    def test_no_engineer_title_or_arabic_to_an_english_writer(self):
        _, acts = self.send(REQ, "Yes", 1, "a")
        ask = [a for a in acts if a["file"]][0]["text"]
        self.assertEqual(ask, "📄 Pass: *GP-1*\n🕐 Waiting for CM approval\n\n✅ APPROVE\n❌ REJECT 1 + reason")
        for a in acts:
            self.assertNotIn("مهندس", a["text"])
            self.assertIsNone(E.ARABIC_RX.search(a["text"]), a["text"])

    def test_arabic_writer_gets_arabic(self):
        self.send(REQ, "Yes", 1, "a")
        _, acts = self.send(REQ, "موافق", 2, "b")
        self.assertIn("مهندس", self.texts(acts, REQ)[0])


class TestLiveCMStaysFormalArabic(unittest.TestCase):
    def test_real_cm_gets_formal_arabic(self):
        env = Env()                                     # live mode, synthetic CM / RE who are not owners
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(5, "k1")
        e.create_pass(5, OWNER2, "k1", now=at(0))
        _, acts = e.handle(OWNER2, "YES", "a", at(1), now=at(1), role="owner")
        ask = [a for a in acts if a["to"] == CM][0]["text"]
        self.assertIn("مهندس", ask)
        _, acts = e.handle(CM, "ok", "b", at(2), now=at(2), role="approver")
        self.assertIn("مهندس", [a for a in acts if a["to"] == CM][0]["text"])


class TestLanguageEvidence(unittest.TestCase):
    def test_bare_commands_say_nothing_words_do(self):
        for t in ("ok", "APPROVE 4", "no 4", "YES", "👍", "approve all", "OVERRIDE 4", "status"):
            self.assertIsNone(E.written_lang(t), t)
        self.assertEqual(E.written_lang("REJECT 4 wrong truck"), "en")
        self.assertEqual(E.written_lang("hello"), "en")
        self.assertEqual(E.written_lang("موافق"), "ar")

    def test_cm_who_writes_english_gets_english_from_then_on(self):
        env = Env()                                     # live mode: a CM with no language yet gets formal Arabic
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        e.handle(CM, "good morning, I will check the passes today", "m0", at(0), now=at(0), role="approver")
        env.draft(6, "k1")
        e.create_pass(6, OWNER2, "k1", now=at(0))
        _, acts = e.handle(OWNER2, "YES", "a", at(1), now=at(1), role="owner")
        ask = [a for a in acts if a["to"] == CM][0]["text"]
        self.assertNotIn("مهندس", ask)
        self.assertIsNone(E.ARABIC_RX.search(ask), ask)


class TestReadyMessage(unittest.TestCase):
    def test_compact_with_only_actionable_notes(self):
        env = Env()
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        pdf = env.draft(7, "k1", warnings=["Stored cards are low resolution", "Missing card faces: dl back",
                                           "2 repeated photo(s) used once", "Driving licence expires on 01/12/2026"])
        side = pdf.with_suffix(".json")
        meta = json.loads(side.read_text(encoding="utf-8"))
        meta.update(plate="DUBAI-4533", driver="TEST DRIVER", items=["Steel Bars: 5"])
        side.write_text(json.dumps(meta), encoding="utf-8")
        acts = e.create_pass(7, OWNER2, "k1", now=at(0))
        self.assertEqual([a["text"] for a in acts], [
            "📄 Pass: *GP-7*\n🚚 Plate: *DUBAI-4533*\n👤 Driver: *TEST DRIVER*\n📦 Material: *Steel Bars: 5*\n"
            "\n✅ YES — send for approval\n✏️ EDIT — change material, plate or driver\n"
            "❌ NO 7 — cancel"])

    def test_expired_licence_line_and_signed_card(self):
        env = Env()
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(8, "k1", warnings=["WARNING: driving licence expired on 01/01/2026"])
        e.is_admin = lambda jid: False                         # M12: an admin's own pass is not held
        acts = e.create_pass(8, OWNER2, "k1", now=at(0))
        self.assertIn("\n⚠️ Licence expired: owner must OVERRIDE 8\n\n", acts[0]["text"])
        self.assertNotIn("WARNING", acts[0]["text"])


class TestSignedCard(unittest.TestCase):
    def test_final_pdf_caption(self):
        env = Env()
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(9, "k1")
        e.create_pass(9, OWNER2, "k1", meta={"plate": "P9", "driver": "D9"}, now=at(0))
        e.handle(OWNER2, "YES", "a", at(1), now=at(1), role="owner")
        e.handle(CM, "approve", "b", at(2), now=at(2), role="approver")
        _, acts = e.handle(RE, "approve", "c", at(3),
                           now=at(3), role="approver")
        final = [a for a in acts if a["to"] == OWNER2 and a["file"]]
        self.assertEqual(len(final), 1)
        self.assertEqual(final[0]["text"], "📄 Pass: *GP-9*\n🚚 Plate: *P9*\n👤 Driver: *D9*\n✅ Approved by CM and RE")


class TestDisplayHidesLogOnlyWarnings(unittest.TestCase):
    def test_low_resolution_not_displayed_but_kept(self):
        from zevbot.gatepass.service import _draft_display
        s = {"pass_no": "GP-1", "driver": "D", "plate": "P", "items": ["x"], "cards": "6 of 6"}
        out = _draft_display("material_exit", s, ["Stored cards are low resolution", "Card faces not on file: dl back"])
        self.assertNotIn("low resolution", out)
        self.assertNotIn("Card faces not on file", out)


if __name__ == "__main__":
    unittest.main()
