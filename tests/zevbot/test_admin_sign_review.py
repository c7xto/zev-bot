"""Opus review of 4828d67 (admin sign orders): status / complaint / question phrases never sign (H1), the PDF's own number
beats a number in the text (H2), a forwarded message gets ONE confirm card (L3); a clear voice order signs and a low-confidence one gets the heard card (H3, owner's change), an RE order before YES asks the
CM (M1), several PDFs or a non-pass PDF ask which (M2, M3), one card per event (L1), several passes in one order (L2), groups
and the bot's own messages never act. Synthetic ids, passes and DUMMY signatures only."""
from __future__ import annotations

import sqlite3
import unittest

from zevbot import housestyle as HS
from zevbot import quotes as QU
from zevbot.approvals import adminsign as AS
from zevbot.approvals import engine as E
from zevbot.approvals.engine import Engine
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_admin_sign import EngineCase, PilotCase, StubModel, pass_pdf, raw_plain
from tests.zevbot.test_jobs_inbox import db_ts
from zevbot import voice as VC
from tests.zevbot.test_voice import FakeTranscriber, ogg_opus, tr
from tests.fixtures.approvals_synthetic import CM, OWNER2, REQ, REQ2, Env, at, make_draft

GROUP = "120363000000000001@g.us"


# ---------------------------------------------------------------- H1: only order forms are orders
class TestOnlyOrdersAreOrders(unittest.TestCase):
    NOT_ORDERS = (
        "Waiting for RE signature", "RE signature pending", "RE needs to sign", "RE refused to sign", "remove RE signature",
        "the RE signature is wrong, fix", "sent to RE for signature", "please ask the RE to sign",
        "the RE will approve tomorrow", "Contractor signature attached", "CM signature done", "RE sign?", "RE approve?",
        "can you approve RE?", "الاستشاري وقع", "الاستشاري ما وقع", "بانتظار توقيع الاستشاري", "Pass 1035, CM signed",
        "CM approved", "RE signed it yesterday", "did the RE sign?", "don't sign as RE", "approve 1035", "sign here",
        "Re: gate pass", "hello", "approve RE 150 pcs", "RE sign tomorrow", "RE signature", "approve the plan with RE",
        "sign the contract", "تم توقيع المقاول", "لم يوقع الاستشاري", "اعتمد المقاول؟")
    ORDERS = (
        ("Please put RE sign", ("re",)), ("Approve RE", ("re",)), ("RE approve", ("re",)), ("sign as CM", ("cm",)),
        ("approve as CM", ("cm",)), ("put CM signature", ("cm",)), ("Sign RE and CM", ("cm", "re")),
        ("please sign as the consultant", ("re",)), ("RE sign", ("re",)), ("add the CM sign", ("cm",)),
        ("approve RE now", ("re",)), ("RE sign for pass 1035", ("re",)), ("approve the RE signature on it", ("re",)),
        ("وقع الاستشاري", ("re",)), ("اعتمد المقاول", ("cm",)), ("ضع توقيع RE على التصريح", ("re",)),
        ("من فضلك وقع الاستشاري", ("re",)))

    def test_status_complaint_and_question_phrases_do_not_parse(self):
        for text in self.NOT_ORDERS:
            self.assertIsNone(AS.parse(text), text)

    def test_the_order_forms_still_parse(self):
        for text, stages in self.ORDERS:
            o = AS.parse(text)
            self.assertIsNotNone(o, text)
            self.assertEqual(o.stages, stages, text)

    def test_bare_means_nothing_but_the_order(self):
        self.assertTrue(AS.parse("Approve RE").bare)
        self.assertTrue(AS.parse("please put RE sign now").bare)
        self.assertFalse(AS.parse("approve RE for pass 1035").bare)
        self.assertFalse(AS.parse("put the RE signature on it").bare)


# ---------------------------------------------------------------- H2: which number
class TestPassNumbers(unittest.TestCase):
    def test_a_text_number_needs_a_prefix(self):
        for text in ("150 pcs of rebar", "2025", "gate 2 at 14:30", "30 min", "RE 150"):
            self.assertIsNone(AS.pass_number_in(text), text)
        for text, n in (("Pass 1035, CM signed", "1035"), ("GP-1035", "1035"), ("#1035", "1035"), ("رقم ١٠٣٥", "1035"),
                        ("📄 Pass: *GP-1101*", "1101")):
            self.assertEqual(AS.pass_number_in(text), n, text)
        self.assertEqual(AS.pass_number_in("1035", bare=True), "1035")             # only when it is the lone number
        self.assertIsNone(AS.pass_number_in("150 pcs 1035", bare=True))

    def test_an_order_number_is_part_of_the_order_only(self):
        self.assertEqual(AS.parse("RE sign 1035").number, "1035")
        self.assertIsNone(AS.parse("approve RE 150 pcs"))


class TestWhichPass(PilotCase):
    def sent_pdfs(self):
        return list(self.out.rglob("*.pdf"))

    def test_the_pdfs_number_beats_a_number_in_the_text(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.send("ORD1", "Please put RE sign")                  # swipe-replies the PDF: its own number, 1035
        self.assertIn("📄 *Pass:* 1035", out[0]["payload"]["message"])

    def test_a_conflicting_number_is_one_which_pass_card_and_nothing_is_signed(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.send("ORD9", "Approve RE for pass 1036")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "❓ *Which pass?*")
        self.assertEqual(self.sent_pdfs(), [])
        self.assertEqual(self.model.calls, [])

    def test_the_same_number_in_the_text_is_fine(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.send("ORD9", "Approve RE for pass 1035")
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")

    def test_a_status_or_complaint_goes_to_the_model_not_to_the_stamper(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        for i, text in enumerate(("Waiting for RE signature", "RE needs to sign", "RE sign?")):
            self.send(f"S{i}", text)
        self.assertEqual(self.sent_pdfs(), [])
        self.assertEqual(len(self.model.calls), 3)

    def test_a_non_pass_pdf_sent_earlier_is_never_signed(self):
        pass_pdf(self.tmp / "other.pdf", title=False)
        self.mstub.add("PDF3", OWNER, (self.tmp / "other.pdf").read_bytes(), "application/pdf", "document", "Invoice.pdf")
        self.send("PDF3", "", media="document")
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(out[-1]["payload"]["message"].splitlines()[0], "❓ *Which pass?*")
        self.assertEqual(self.sent_pdfs(), [])

    def test_several_pdfs_in_one_job_and_no_number_ask_which(self):
        pdf2 = pass_pdf(self.tmp / "p2.pdf", log=[{"role": "cm", "pass": "1036"}])
        self.mstub.add("PDF2", OWNER, pdf2.read_bytes(), "application/pdf", "document", "p2.pdf")
        o = AS.parse("Approve RE")
        ev = lambda eid, mid, kind, mt, text: {"eid": eid, "kind": kind, "media_type": mt, "message_id": mid,  # noqa: E731
                                               "text": text, "ts": self.clock.t - 3, "while_down": 0}
        events = [ev(1, "PDF1", "media", "document", ""), ev(2, "PDF2", "media", "document", ""),
                  ev(3, "ORDX", "text", "", "Approve RE")]
        self.row("ORDX", "Approve RE")
        taken = self.p._answer_adminsign(900, OWNER, "owner", events, self.clock.t)
        self.assertEqual(self.dry_texts()[-1].splitlines()[0], "❓ *Which pass?*")
        self.assertEqual(self.sent_pdfs(), [])
        self.assertEqual(taken, {1, 2, 3})                    # both are recognised passes: handled, not left to the model
        self.assertIsNotNone(o)
        # with the number, the matching one is signed
        events[2] = ev(4, "ORDY", "text", "", "Approve RE 1036")
        self.row("ORDY", "Approve RE 1036")
        self.p._answer_adminsign(901, OWNER, "owner", events, self.clock.t)
        self.assertEqual(self.dry_texts()[-1].splitlines()[0], "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1036", self.dry_texts()[-1])

    def test_a_document_that_is_not_a_pass_stays_the_models(self):
        pass_pdf(self.tmp / "other.pdf", title=False)
        self.mstub.add("PDF3", OWNER, (self.tmp / "other.pdf").read_bytes(), "application/pdf", "document", "Invoice.pdf")
        ev = lambda eid, mid, kind, mt, text: {"eid": eid, "kind": kind, "media_type": mt, "message_id": mid,  # noqa: E731
                                               "text": text, "ts": self.clock.t - 3, "while_down": 0}
        events = [ev(1, "PDF1", "media", "document", ""), ev(2, "PDF3", "media", "document", ""),
                  ev(3, "ORDX", "text", "", "Approve RE 1035")]
        self.row("ORDX", "Approve RE 1035")
        taken = self.p._answer_adminsign(902, OWNER, "owner", events, self.clock.t)
        self.assertIn(1, taken)
        self.assertNotIn(2, taken)


# ---------------------------------------------------------------- H3 + L3: voice and forwarded orders are confirmed
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def raw_forwarded() -> bytes:
    def ld(field, payload):
        return _varint((field << 3) | 2) + _varint(len(payload)) + payload
    ctx = _varint(22 << 3) + _varint(1)                         # ContextInfo.isForwarded = true
    return ld(6, ld(17, ctx))                                   # extendedTextMessage.contextInfo


class TestForwardedProto(unittest.TestCase):
    def test_the_flag_is_read(self):
        self.assertTrue(QU.forwarded_proto(raw_forwarded()))
        self.assertFalse(QU.forwarded_proto(b""))
        self.assertFalse(QU.forwarded_proto(None))
        self.assertFalse(QU.forwarded_proto(bytes([(6 << 3) | 2, 2, 8, 1])))          # no context at all
        plain = _varint((6 << 3) | 2)
        ctx = _varint(22 << 3) + _varint(0)                                          # isForwarded = false
        inner = _varint((17 << 3) | 2) + _varint(len(ctx)) + ctx
        self.assertFalse(QU.forwarded_proto(plain + _varint(len(inner)) + inner))


class ConfirmCase(PilotCase):
    def setUp(self):
        super().setUp()
        con = sqlite3.connect(self.msgs)
        try:
            con.execute("ALTER TABLE messages ADD COLUMN raw_proto BLOB")
        except sqlite3.OperationalError:
            pass
        con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, "
                    "raw_proto) VALUES ('FWD1', ?, 'x', 'Please put RE sign', ?, 0, '', '', ?)",
                    (OWNER, db_ts(self.clock.t), raw_forwarded()))
        con.commit()
        con.close()

    def bot_said(self, text, mid="BOT1"):
        con = sqlite3.connect(self.msgs)
        con.execute("INSERT OR REPLACE INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, "
                    "filename) VALUES (?, ?, '000000000000', ?, ?, 1, '', '')",
                    (mid, OWNER, text.replace("*", ""), db_ts(self.clock.t - 1)))
        con.commit()
        con.close()


class TestForwardedOrder(ConfirmCase):
    def test_a_forwarded_order_never_acts_the_bot_asks_once_and_a_typed_yes_signs(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        n_before = len(self.dry())
        self.clock.t += 5
        self.p.intake(event(chat=OWNER, mid="FWD1", content="Please put RE sign", ts=self.clock.t - 1))
        self.p.run_ready()
        out = self.dry()[n_before:]
        self.assertEqual(len(out), 1)
        card = out[0]["payload"]["message"]
        self.assertEqual(card.splitlines()[0], "✍️ *Sign as RE?*")
        self.assertIn("forwarded message", card)
        self.assertIn("_Reply YES to sign_", card)
        self.assertEqual(HS.problems(card), [])
        self.assertEqual(list(self.out.rglob("*.pdf")), [], "nothing was signed")
        self.bot_said(card)
        signed = self.send("YES1", "yes")
        self.assertEqual(signed[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        self.assertEqual(len(list(self.out.rglob("*.pdf"))), 1)
        self.send("YES2", "yes")                                 # used once
        self.assertEqual(len(list(self.out.rglob("*.pdf"))), 1)

    def test_a_yes_without_a_card_signs_nothing(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.send("YES0", "yes")
        self.assertEqual(list(self.out.rglob("*.pdf")), [])


class TestVoiceOrder(ConfirmCase):
    """Owner, 23 Nov: "voice orders can sign directly too". The strict parser still decides what an order is."""

    def setUp(self):
        super().setUp()
        self.cfg["voice"] = {"enabled": True}
        self.p, self.ob = self.pilot(self.cfg, self.model, messages_db=self.msgs, jobs=self.jobstore("v.db"))

    def note(self, mid, words, conf=0.95):
        self.mstub.add(mid, OWNER, ogg_opus(5.0), "audio/ogg", "audio", f"{mid}.ogg")
        self.p.voice.tr = FakeTranscriber([tr(words, conf=conf)])
        self.clock.t += 5
        self.row(mid, "", "audio", raw=bytes([(8 << 3) | 2, 1]) + b"x")
        n = len(self.dry())
        self.p.handle(event(chat=OWNER, mid=mid, media="audio", content="", ts=self.clock.t - 1))
        return self.dry()[n:]

    def test_m17_a_clear_spoken_order_is_repeated_back_and_a_typed_yes_signs(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.note("V1", "Please put RE sign")
        self.assertEqual(len(out), 1)
        card = out[0]["payload"]["message"]
        self.assertEqual(card.splitlines()[0], "✍️ *Sign as RE?*")
        self.assertIn("📄 *Pass:* 1035", card)
        self.assertIn("voice order", card)
        self.assertEqual(list(self.out.rglob("*.pdf")), [])
        self.bot_said(card, "BOT-V")
        signed = self.send("Y1", "yes")
        self.assertEqual(signed[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        self.assertEqual(len(list(self.out.rglob("*.pdf"))), 1)
        self.assertEqual(self.model.calls, [])

    def test_m17_a_spoken_yes_to_the_repeated_order_signs(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.bot_said(self.note("V1", "Please put RE sign")[0]["payload"]["message"], "BOT-V")
        out = self.note("V4", "yes")
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        self.assertEqual(len(list(self.out.rglob("*.pdf"))), 1)

    def test_m17_a_doubtful_spoken_yes_signs_nothing(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.bot_said(self.note("V1", "Please put RE sign")[0]["payload"]["message"], "BOT-V")
        self.note("V5", "yes", conf=0.3)
        self.assertEqual(list(self.out.rglob("*.pdf")), [])

    def test_a_low_confidence_spoken_order_gets_the_heard_card_and_signs_nothing(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.note("V2", "Please put RE sign", conf=0.3)
        self.assertEqual(len(out), 1)
        card = out[0]["payload"]["message"]
        self.assertEqual(card, VC.card("heard", "en", heard="Please put RE sign"))
        self.assertEqual(list(self.out.rglob("*.pdf")), [])
        self.assertEqual(self.model.calls, [])
        self.bot_said(card, "BOT-V")                              # the admin types yes: now it signs
        signed = self.send("Y1", "yes")
        self.assertEqual(signed[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        self.assertEqual(len(list(self.out.rglob("*.pdf"))), 1)

    def test_a_spoken_status_or_question_never_signs(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        for i, words in enumerate(("Waiting for RE signature", "did the RE sign", "the RE refused to sign")):
            self.note(f"VS{i}", words)
        self.assertEqual(list(self.out.rglob("*.pdf")), [])

    def test_a_spoken_yes_is_still_never_an_approval(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.note("V3", "yes")
        self.assertEqual(list(self.out.rglob("*.pdf")), [])
        self.assertNotIn("RE signed", " ".join(d["payload"]["message"] for d in out))


class TestNotFromAdminsDms(PilotCase):
    def test_a_group_message_never_acts(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        n = len(self.dry())
        self.clock.t += 5
        self.p.intake(event(chat=GROUP, sender=OWNER.split("@")[0], mid="G1", content="Approve RE", ts=self.clock.t - 1))
        self.p.run_ready()
        self.assertEqual(self.dry()[n:], [])
        self.assertEqual(list(self.out.rglob("*.pdf")), [])

    def test_the_bots_own_message_never_acts(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        n = len(self.dry())
        self.clock.t += 5
        res = self.p.intake(event(chat=OWNER, mid="B1", content="Approve RE", from_me=True, ts=self.clock.t - 1))
        self.assertEqual(res["action"], "drop")
        self.p.run_ready()
        self.assertEqual(self.dry()[n:], [])
        self.assertEqual(list(self.out.rglob("*.pdf")), [])

    def test_a_site_user_is_never_an_admin(self):
        self.clock.t += 5
        self.p.intake(event(chat=SECOND, mid="S1", content="Approve RE", ts=self.clock.t - 1))
        self.p.run_ready()
        self.assertFalse(any("RE signed" in t for t in self.dry_texts()))


# ---------------------------------------------------------------- M1: an RE order before YES asks the CM
class TestREBeforeYes(EngineCase):
    def test_the_cm_is_asked_with_the_re_signed_copy_and_the_requester_is_told(self):
        self.assertEqual(self.rec()["state"], E.AWAIT_PROCEED)
        status, acts = self.go(stage="re")
        r = self.rec()
        self.assertEqual((status, r["state"]), ("done", E.AWAIT_CM))
        ask = [a for a in acts if a["to"] == CM]
        self.assertEqual(len(ask), 1, "the CM is asked")
        self.assertEqual(ask[0]["file"], r["files"]["re"], "with the RE-signed copy")
        self.assertEqual(AS.read_pass(ask[0]["file"]).signed, {"cm": False, "re": True})
        self.assertTrue(any(a["to"] == REQ2 and not a["file"] for a in acts), "the requester hears it went to the CM")
        self.assertEqual(len([a for a in acts if a["to"] == OWNER2]), 1, "one card for the admin")
        _c, out = self.e.handle(CM, "approve", "cm1", at(5), now=at(5), role="approver")
        self.assertEqual(self.rec()["state"], E.DONE)
        self.assertEqual(AS.read_pass(self.rec()["files"]["final"]).signed, {"cm": True, "re": True})

    def test_the_reminder_sends_the_re_signed_copy(self):
        self.go(stage="re")
        self.assertEqual(self.e._current_send_file(self.rec(), "cm"), self.rec()["files"]["re"])

    def test_a_cm_order_before_yes_still_asks_nobody(self):
        _s, acts = self.go(stage="cm")
        self.assertFalse(any(a["to"] == CM for a in acts))

    def test_nothing_changes_when_the_signature_image_is_missing(self):
        env = Env()
        self.addCleanup(env.cleanup)
        env.cfg["approvals"]["approvers"]["re"]["signature_file"] = "nope.png"
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(11, "req2")
        e.create_pass(11, REQ2, "req2", meta={"plate": "P"}, now=at(0))
        status, acts = e.admin_sign(OWNER2, "re", 11, "m", now=at(1))
        self.assertEqual(status, "failed")
        self.assertEqual(e.store.get("11")["state"], E.AWAIT_PROCEED, "the order did not half-start the pass")
        self.assertFalse(e.store.get("11")["files"].get("stamped"))


# ---------------------------------------------------------------- L1: one card per event
class TestOneCard(EngineCase):
    def test_a_dead_pass_with_cm_and_re_gives_one_card(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        self.e.handle(CM, f"reject {self.n} wrong truck", "no", at(2), now=at(2), role="approver")
        status, acts = self.e.admin_sign(OWNER2, ("cm", "re"), self.n, "x", now=at(3))
        self.assertEqual(status, "dead")
        self.assertEqual(len(acts), 1)

    def test_cm_and_re_in_one_order_is_one_card_and_no_ask(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        status, acts = self.e.admin_sign(OWNER2, ("cm", "re"), self.n, "x", now=at(2))
        r = self.rec()
        self.assertEqual((status, r["state"]), ("done", E.DONE))
        self.assertEqual(len([a for a in acts if a["to"] == OWNER2]), 1)
        self.assertFalse(any(a["to"] == "000000000004@s.whatsapp.net" and a["file"] for a in acts), "no RE ask: it signed")
        self.assertTrue(any(a["to"] == REQ2 and a["file"] == r["files"]["final"] for a in acts))
        self.assertEqual(AS.read_pass(r["files"]["final"]).signed, {"cm": True, "re": True})

    def test_the_owners_done_message_is_folded_into_the_admins_card(self):
        env = Env(final_to_owners=True)
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(12, "req2")
        e.create_pass(12, REQ2, "req2", meta={"plate": "P"}, now=at(0))
        e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        status, acts = e.admin_sign(OWNER2, ("cm", "re"), 12, "x", now=at(2))
        mine = [a for a in acts if a["to"] == OWNER2]
        self.assertEqual(len(mine), 1, "the card, not the card plus the owners' done message")
        self.assertEqual(mine[0]["file"], e.store.get("12")["files"]["final"])
        self.assertTrue(any(a["to"] == REQ and a["file"] for a in acts), "the other owner still gets the final PDF")


# ---------------------------------------------------------------- L2: several passes in one order
class TestSeveralPasses(unittest.TestCase):
    def test_the_order_is_split_per_pass(self):
        o = AS.parse("RE sign 1035, CM 1036")
        self.assertTrue(o.multi)
        self.assertEqual(o.items, (("re", "1035"), ("cm", "1036")))
        o = AS.parse("sign RE and CM 1035")
        self.assertFalse(o.multi)
        self.assertEqual((o.stages, o.number), (("cm", "re"), "1035"))


class TestSeveralPassesPilot(PilotCase):
    onrecord = True

    def add_pass(self, n):
        import hashlib
        import json
        d = self.tmp / "apv_drafts" / "req2"
        make_draft(d / f"GP-{n}.pdf", salt=str(n))
        pdf = d / f"GP-{n}.pdf"
        (d / f"GP-{n}.json").write_text(json.dumps(
            {"draft_id": f"GP-{n}", "pass_type": "material_exit", "date": "03/11/2026", "warnings": [], "pages": 1,
             "signed": False, "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}), encoding="utf-8")
        eng = self.p.approvals.engine
        eng.create_pass(n, REQ2, "req2", meta={"plate": f"P{n}"}, lang="en", now=self.clock.t)
        eng.handle(REQ2, "yes", f"y{n}", self.clock.t + 1, now=self.clock.t + 1, role="site")

    def test_what_was_done_and_what_was_skipped_are_in_one_card(self):
        self.add_pass(1035)
        self.add_pass(1036)
        self.clock.t += 10
        out = self.send("M1", "RE sign 1035, CM 1036")
        self.assertEqual(len([d for d in out if d["payload"]["message"].startswith("✍️ *Sign orders*")]), 1)
        card = [d for d in out if d["payload"]["message"].startswith("✍️ *Sign orders*")][0]["payload"]["message"]
        self.assertIn("1035", card)
        self.assertIn("1036", card)
        self.assertEqual(HS.problems(card), [])
        eng = self.p.approvals.engine
        self.assertTrue(eng.store.get("1035")["approved"]["re"])
        self.assertTrue(eng.store.get("1036")["approved"]["cm"])
        out = self.send("M2", "RE sign 1035, CM 1099")
        card = [d for d in out if d["payload"]["message"].startswith("✍️ *Sign orders*")][0]["payload"]["message"]
        self.assertIn("skipped, not on record", card)
        self.assertEqual(self.model.calls, [])


if __name__ == "__main__":
    unittest.main()
