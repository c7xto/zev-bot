"""Opus re-review of c5a2f28: M-a (CM and RE: check every stage before signing any, keep the earlier stage's actions when a
later one fails), M-b (a forwarded document WITH a caption is forwarded), M-c (forwarded detection that cannot decide asks
first), and the LOWs (the ask remembers its PDF, a swiped YES keeps for 24 h, the licence override only after signing, the
forwarded ask also takes the separate PDF event). Synthetic ids, passes and DUMMY signatures only."""
from __future__ import annotations

import sqlite3
import unittest
from unittest import mock

from zevbot import quotes as QU
from zevbot import voice as VC
from zevbot.approvals import adminsign as AS
from zevbot.approvals import engine as E
from zevbot.approvals import stamp as S
from zevbot.approvals.engine import Engine
from tests.zevbot.helpers import OWNER, event
from tests.zevbot.test_admin_sign import EngineCase, PilotCase, pass_pdf, raw_plain
from tests.zevbot.test_admin_sign_review import ConfirmCase, _varint, raw_forwarded
from tests.zevbot.test_jobs_inbox import db_ts
from tests.fixtures.approvals_synthetic import CM, OWNER2, RE, REQ2, Env, at


# ---------------------------------------------------------------- M-a
class TestCmAndReAreCheckedTogether(unittest.TestCase):
    def env(self, **cfg):
        env = Env()
        self.addCleanup(env.cleanup)
        for k, v in cfg.items():
            env.cfg["approvals"]["approvers"]["re"][k] = v
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(1035, "req2")
        e.create_pass(1035, REQ2, "req2", meta={"plate": "P1"}, lang="en", now=at(0))
        e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        return e

    def test_a_missing_re_image_signs_nothing_at_all(self):
        e = self.env(signature_file="missing_re.png")
        status, acts = e.admin_sign(OWNER2, ("cm", "re"), 1035, "m1", now=at(2))
        r = e.store.get("1035")
        self.assertEqual(status, "failed")
        self.assertEqual((r["state"], r["approved"]), (E.AWAIT_CM, {}), "CM was not signed either")
        self.assertEqual(len(acts), 1)
        self.assertIn("RE signature not applied", acts[0]["text"])
        self.assertIn("Nothing was signed", acts[0]["text"])

    def test_no_re_configured_signs_nothing_at_all(self):
        e = self.env(jids=[])
        status, acts = e.admin_sign(OWNER2, ("cm", "re"), 1035, "m1", now=at(2))
        self.assertEqual((status, e.store.get("1035")["approved"]), ("failed", {}))

    def test_a_later_stage_that_still_fails_keeps_the_earlier_stages_actions_and_says_so(self):
        e = self.env()
        real = S.stamp_signature

        def flaky(pdf_in, pdf_out, role, *a, **kw):
            if role == "re":
                raise S.StampRefused("boom")
            return real(pdf_in, pdf_out, role, *a, **kw)
        with mock.patch.object(S, "stamp_signature", flaky):
            status, acts = e.admin_sign(OWNER2, ("cm", "re"), 1035, "m1", now=at(2))
        r = e.store.get("1035")
        self.assertEqual(status, "failed")
        self.assertEqual(list(r["approved"]), ["cm"])
        self.assertTrue(any(a["to"] == RE and a["file"] for a in acts), "the RE is still asked, with the CM-signed copy")
        self.assertTrue(any(a["to"] == REQ2 and not a["file"] for a in acts), "the requester still hears the CM signed")
        card = [a for a in acts if a["to"] == OWNER2 and a.get("admin_card")]
        self.assertEqual(len(card), 1)
        self.assertIn("CM signed · RE not signed", card[0]["text"])


# ---------------------------------------------------------------- LOW: the licence override only after signing
class TestLicenceOverride(unittest.TestCase):
    def test_a_failed_order_leaves_no_override_behind(self):
        env = Env(stamp_image="nope.png")
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(7, "req2")
        e.create_pass(7, REQ2, "req2", meta={"plate": "P", "expired": ["licence"]}, now=at(0))
        status, acts = e.admin_sign(OWNER2, "cm", 7, "x", now=at(1))
        r = e.store.get("7")
        self.assertEqual((status, r["state"]), ("failed", E.AWAIT_PROCEED))
        self.assertFalse(r.get("override"))
        self.assertIn("company stamp", acts[0]["text"].lower())


# ---------------------------------------------------------------- M-b, M-c
def raw_doc_with_caption(forwarded: bool) -> bytes:
    def ld(field, payload):
        return _varint((field << 3) | 2) + _varint(len(payload)) + payload
    ctx = _varint(22 << 3) + _varint(1 if forwarded else 0)
    return ld(53, ld(1, ld(7, ld(17, ctx))))                    # documentWithCaptionMessage > message > document > context


class TestForwardedDetection(unittest.TestCase):
    def test_a_forwarded_document_with_a_caption_is_forwarded(self):
        self.assertTrue(QU.forwarded_proto(raw_doc_with_caption(True)))
        self.assertFalse(QU.forwarded_proto(raw_doc_with_caption(False)))

    def test_it_says_unknown_when_it_cannot_tell(self):
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp(prefix="fwd_"))
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        self.assertIsNone(QU.forwarded_state(tmp / "none.db", OWNER, "M1"))            # no database
        db = tmp / "m.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, content TEXT, is_from_me BOOLEAN)")
        con.execute("INSERT INTO messages VALUES ('M1', ?, 'x', 0)", (OWNER,))
        con.commit()
        self.assertIsNone(QU.forwarded_state(db, OWNER, "M1"), "no raw_proto column")
        con.execute("ALTER TABLE messages ADD COLUMN raw_proto BLOB")
        con.commit()
        self.assertIsNone(QU.forwarded_state(db, OWNER, "M1"), "raw_proto not written")
        self.assertIsNone(QU.forwarded_state(db, OWNER, "M2"), "no such row yet")
        con.execute("UPDATE messages SET raw_proto=?", (raw_plain(),))
        con.commit()
        self.assertIs(QU.forwarded_state(db, OWNER, "M1"), False)
        con.execute("UPDATE messages SET raw_proto=?", (raw_forwarded(),))
        con.commit()
        self.assertIs(QU.forwarded_state(db, OWNER, "M1"), True)
        con.close()


class TestForwardedPilot(ConfirmCase):
    def test_a_forwarded_caption_order_never_signs(self):
        self.mstub.add("FWD2", OWNER, open(self.tmp / "fwd.pdf", "rb").read(), "application/pdf", "document", "p.pdf")
        self.row("FWD2", "Please put RE sign", "document", raw=raw_doc_with_caption(True))
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=OWNER, mid="FWD2", content="Please put RE sign", media="document", ts=self.clock.t - 1))
        self.p.run_ready()
        out = self.dry()[n:]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *Sign as RE?*")
        self.assertEqual(list(self.out.rglob("*.pdf")), [])

    def test_when_it_cannot_tell_the_bot_asks_first_and_logs_it(self):
        logs = []
        self.p.log = logs.append
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=OWNER, mid="NOROW", content="Please put RE sign", ts=self.clock.t - 1))   # no row at all
        self.p.run_ready()
        out = self.dry()[n:]
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *Sign as RE?*")
        self.assertEqual(list(self.out.rglob("*.pdf")), [])
        self.assertTrue(any("forwarded status unknown" in m for m in logs))
        self.row("NULLRAW", "Please put RE sign", raw=b"")
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=OWNER, mid="NULLRAW", content="Please put RE sign", ts=self.clock.t - 1))
        self.p.run_ready()
        self.assertEqual(self.dry()[n:][0]["payload"]["message"].splitlines()[0], "✍️ *Sign as RE?*")


# ---------------------------------------------------------------- the ask remembers its PDF; keeps 24 h; one reply
class TestTheAsk(ConfirmCase):
    def ask(self):
        """PDF1 (pass 1035) forwarded, then the forwarded order: ONE card, which remembers PDF1."""
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=OWNER, mid="FWD1", content="Please put RE sign", ts=self.clock.t - 1))
        self.p.run_ready()
        card = self.dry()[n:][0]["payload"]["message"]
        self.bot_said(card, "BOT1")
        return card

    def swipe_yes(self, mid="YQ1"):
        con = sqlite3.connect(self.msgs)
        con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, "
                    "reply_to_message_id, raw_proto) VALUES (?, ?, 'x', 'yes', ?, 0, '', '', 'BOT1', ?)",
                    (mid, OWNER, db_ts(self.clock.t), raw_plain()))
        con.commit()
        con.close()
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=OWNER, mid=mid, content="yes", ts=self.clock.t - 1))
        self.p.run_ready()
        return self.dry()[n:]

    def test_a_swiped_yes_signs_the_pdf_the_card_was_about(self):
        self.ask()
        pdf2 = pass_pdf(self.tmp / "p2.pdf", log=[{"role": "cm", "pass": "1036"}])
        self.mstub.add("PDF2", OWNER, pdf2.read_bytes(), "application/pdf", "document", "p2.pdf")
        self.send("PDF2", "Pass 1036, CM signed", media="document")      # a newer pass arrives meanwhile
        out = self.swipe_yes()
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1035", out[0]["payload"]["message"])
        self.assertEqual(len(list(self.out.rglob("Material Exit Pass - 1035 - RE signed.pdf"))), 1)

    def test_a_swiped_yes_two_hours_later_still_signs_and_after_a_day_it_does_not(self):
        card = self.ask()
        self.clock.t += 2 * 3600
        self.assertEqual(self.swipe_yes("YQ2")[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        puts = self.p.sign_asks
        puts.put("k", VC.VoiceAsk("RE sign", "en", None), card)
        self.assertIsNotNone(puts.find("k", card))
        self.clock.t += 25 * 3600
        self.assertIsNone(puts.find("k", card))

    def test_the_forwarded_ask_takes_the_separate_pdf_event_too(self):
        self.mstub.add("PDFX", OWNER, (self.tmp / "fwd.pdf").read_bytes(), "application/pdf", "document", "p.pdf")
        self.row("PDFX", "", "document")
        self.row("ORDF", "Please put RE sign", raw=raw_forwarded())
        ev = lambda eid, mid, kind, mt, text: {"eid": eid, "kind": kind, "media_type": mt, "message_id": mid,  # noqa: E731
                                               "text": text, "ts": self.clock.t - 3, "while_down": 0}
        events = [ev(1, "PDFX", "media", "document", ""), ev(2, "ORDF", "text", "", "Please put RE sign")]
        n = len(self.dry())
        taken = self.p._answer_adminsign(950, OWNER, "owner", events, self.clock.t)
        self.assertEqual(taken, {1, 2}, "the PDF event is handled: no second reply from the model")
        self.assertEqual(len(self.dry()) - n, 1)


if __name__ == "__main__":
    unittest.main()
