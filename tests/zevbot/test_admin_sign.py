"""Admin sign orders (owner, 23 Nov): "Please put RE sign" / "Approve RE" about a forwarded gate pass PDF was refused by the
chat model ("only the RE can sign", "this pass isn't in your recent drafts") and the PDF itself was "not opened".
The two admins now get the action: through the approvals engine when the pass is on record, stamped onto the forwarded PDF
when it is not. Synthetic ids, passes and DUMMY signatures only."""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from zevbot import housestyle as HS
from zevbot import responder as RSP
from zevbot.approvals import adminsign as AS
from zevbot.approvals import engine as E
from zevbot.approvals import stamp as S
from zevbot.approvals.engine import Engine
from zevbot.jobs import ERROR_TEXT
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_jobs_inbox import db_ts
from tests.zevbot.test_media_support import MediaCase
from tests.fixtures.approvals_synthetic import CM, OWNER2, RE, REQ, REQ2, Env, at, make_draft, make_image


# ---------------------------------------------------------------- the words
class TestParse(unittest.TestCase):
    def test_the_owners_own_words(self):
        for text, stages in (("Please put RE sign", ("re",)), ("Approve RE", ("re",)), ("RE approve", ("re",)),
                             ("sign as CM", ("cm",)), ("approve as CM", ("cm",)), ("put CM signature", ("cm",)),
                             ("Sign RE and CM", ("cm", "re")), ("please sign as the consultant", ("re",)),
                             ("وقع الاستشاري", ("re",)), ("اعتمد المقاول", ("cm",)), ("ضع توقيع RE على التصريح", ("re",)),
                             ("RE sign for pass 1035", ("re",))):
            o = AS.parse(text)
            self.assertIsNotNone(o, text)
            self.assertEqual(o.stages, stages, text)

    def test_number_and_language(self):
        o = AS.parse("RE sign pass 1035")
        self.assertEqual((o.number, o.lang), ("1035", "en"))
        o = AS.parse("وقع الاستشاري على تصريح ١٠٣٥")
        self.assertEqual((o.number, o.lang), ("1035", "ar"))

    def test_a_status_is_not_an_order(self):
        for text in ("Pass 1035, CM signed", "CM approved", "RE signed it yesterday", "تم توقيع المقاول", "did the RE sign?",
                     "don't sign as RE", "what is the RE approval status", "hello", "approve 1035", "sign here",
                     "Re: gate pass for the truck"):
            self.assertIsNone(AS.parse(text), text)

    def test_a_status_next_to_an_order_is_not_an_order(self):
        """A message with a status clause AND an order is not taken by code (the model or the admin's next typed order)."""
        self.assertIsNone(AS.parse("Pass 1035, CM signed, put RE sign"))


# ---------------------------------------------------------------- reading the forwarded PDF
def pass_pdf(path: Path, log=None, number_text: str = "", title: bool = True) -> Path:
    make_draft(path)
    d = pymupdf.open(str(path))
    if not title:
        d[0].add_redact_annot(pymupdf.Rect(0, 40, 595, 70))
        d[0].apply_redactions()
    if number_text:
        d[0].insert_text((70, 540), number_text, fontsize=8)
    if log is not None:
        meta = dict(d.metadata or {})
        meta["keywords"] = json.dumps(log)
        d.set_metadata(meta)
    d.save(str(path.with_name(path.stem + "_x.pdf")))
    d.close()
    out = path.with_name(path.stem + "_x.pdf")
    path.unlink()
    out.rename(path)
    return path


class TestReadPass(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="adm_read_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._old = S._boxes_provider
        S._boxes_provider = lambda: None
        self.addCleanup(setattr, S, "_boxes_provider", self._old)

    def test_the_number_comes_from_the_stampers_own_log_when_it_is_not_printed(self):
        """The real forwarded pass (Word-made, no 'PASS NO.' text) carried its number only in the approval log."""
        f = pass_pdf(self.tmp / "a.pdf", log=[{"role": "cm", "who": "CM Test", "at": "2026-11-23T11:36:42+04:00",
                                               "pass": "1035"}])
        info = AS.read_pass(f)
        self.assertIsNotNone(info)
        self.assertEqual(info.number, "1035")
        self.assertEqual(info.signed, {"cm": True, "re": False})
        self.assertEqual(info.missing, [])

    def test_the_printed_number_is_read(self):
        info = AS.read_pass(pass_pdf(self.tmp / "b.pdf", number_text="PASS NO. GP-1101"))
        self.assertEqual(info.number, "1101")
        self.assertEqual(info.signed, {"cm": False, "re": False})

    def test_another_pdf_is_not_a_pass(self):
        self.assertIsNone(AS.read_pass(pass_pdf(self.tmp / "c.pdf", title=False)))
        (self.tmp / "d.pdf").write_bytes(b"%PDF-1.4 not really")
        self.assertIsNone(AS.read_pass(self.tmp / "d.pdf"))

    def test_boxes_that_cannot_be_found_are_reported(self):
        make_draft(self.tmp / "e.pdf", anchors=False)
        self.assertEqual(set(AS.read_pass(self.tmp / "e.pdf").missing), set(S.REQUIRED_ANCHORS))


# ---------------------------------------------------------------- a pass the engine does not track
class TestSignLoose(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.cleanup)
        self.s = __import__("zevbot.approvals.settings", fromlist=["settings"]).settings(self.env.cfg)

    def test_the_signature_and_the_date_land_on_that_pdf(self):
        src = pass_pdf(self.env.tmp / "in.pdf", log=[{"role": "cm", "pass": "1035"}])
        out = AS.sign_loose(src, self.env.tmp / "out.pdf", "re", self.s, at(0), "1035")
        info = AS.read_pass(out)
        self.assertTrue(info.signed["re"])
        log = S.pdf_log(out)
        self.assertEqual([e["role"] for e in log], ["cm", "re"])           # the CM's entry is kept, the RE's added
        self.assertTrue(log[-1]["admin_order"])
        with pymupdf.open(str(out)) as d:
            self.assertIn("03/11/2026", d[0].get_text())                    # the date, as the engine writes it
        self.assertEqual(S.pdf_log(src)[0]["role"], "cm")                   # the input was never edited
        self.assertEqual(len(S.pdf_log(src)), 1)

    def test_missing_boxes_refuse_with_a_short_reason(self):
        make_draft(self.env.tmp / "nobox.pdf", anchors=False)
        with self.assertRaises(S.StampRefused):
            AS.sign_loose(self.env.tmp / "nobox.pdf", self.env.tmp / "o.pdf", "re", self.s, at(0))
        self.assertFalse((self.env.tmp / "o.pdf").exists())


# ---------------------------------------------------------------- a pass on record
class EngineCase(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.cleanup)
        self.e = Engine(self.env.cfg, clock=lambda: at(0))
        self.n = 1035
        self.env.draft(self.n, "req2")
        self.e.create_pass(self.n, REQ2, "req2", meta={"plate": "P1", "driver": "D", "item": "I"}, lang="en", now=at(0))

    def rec(self):
        return self.e.store.get(str(self.n))

    def events(self):
        return [x["event"] for x in self.e.store.events(str(self.n))]

    def go(self, text="please put RE sign", stage="re", mid="m1", m=2, sender=OWNER2):
        return self.e.admin_sign(sender, stage, self.n, mid, now=at(m), text=text)


class TestEngineAdminSign(EngineCase):
    def test_re_sign_runs_the_normal_stamping_and_sending_path(self):
        """CM stage first (it is the admin's order too), then RE: the final PDF goes to the requester, as if both approved."""
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        status, acts = self.go(stage="cm", mid="c1")
        self.assertEqual(status, "done")
        self.assertEqual(self.rec()["state"], E.AWAIT_RE)
        self.assertTrue(any(a["to"] == RE and a["file"] for a in acts), "the RE is asked, with the CM-signed copy")
        status, acts = self.go(stage="re", mid="r1", m=3)
        r = self.rec()
        self.assertEqual(r["state"], E.DONE)
        self.assertTrue(any(a["to"] == REQ2 and a["file"] == r["files"]["final"] for a in acts), "final PDF to the requester")
        self.assertEqual(AS.read_pass(r["files"]["final"]).signed, {"cm": True, "re": True})
        self.assertTrue(r["approved"]["re"]["admin_override"] and r["approved"]["cm"]["admin_override"])
        self.assertEqual(self.events().count("admin_override"), 2)

    def test_the_admin_hears_it_in_one_house_style_card(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        _s, acts = self.go(stage="cm", mid="c1")
        card = [a for a in acts if a["to"] == OWNER2][0]["text"]
        self.assertEqual(card.splitlines()[0], "✍️ *CM signed*")
        self.assertIn("📄 *Pass:* 1035", card)
        self.assertIn("👤 *By:* admin order", card)
        self.assertEqual(HS.problems(card), [])
        self.assertEqual(len([a for a in acts if a["to"] == OWNER2]), 1)

    def test_re_before_cm_is_allowed_and_noted(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        status, acts = self.go(stage="re")
        r = self.rec()
        self.assertEqual((status, r["state"]), ("done", E.AWAIT_CM))
        self.assertTrue(r["approved"]["re"]["admin_override"])
        self.assertIn("re_signed_before_cm", self.events())
        self.assertIn("RE signed before the CM", [a for a in acts if a["to"] == OWNER2][0]["text"])
        # the CM then signs the RE's copy: both signatures on the final
        _c, out = self.e.handle(CM, "approve", "cm1", at(5), now=at(5), role="approver")
        r = self.rec()
        self.assertEqual(r["state"], E.DONE)
        self.assertEqual(AS.read_pass(r["files"]["final"]).signed, {"cm": True, "re": True})
        self.assertTrue(any(a["to"] == REQ2 and a["file"] == r["files"]["final"] for a in out))

    def test_the_order_is_the_go_ahead_when_the_requester_has_not_said_yes(self):
        self.assertEqual(self.rec()["state"], E.AWAIT_PROCEED)
        status, acts = self.go(stage="cm")
        r = self.rec()
        self.assertEqual((status, r["state"]), ("done", E.AWAIT_RE))
        self.assertTrue(r["files"]["stamped"], "the company stamp went on first")
        self.assertFalse(any(a["to"] == CM for a in acts), "the CM is not asked: the order signs for the CM")

    def test_an_expired_licence_hold_is_released_by_the_order(self):
        env = Env()
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(7, "req2")
        e.create_pass(7, REQ2, "req2", meta={"plate": "P", "expired": ["licence"]}, now=at(0))
        status, _acts = e.admin_sign(OWNER2, "cm", 7, "x1", now=at(1))
        self.assertEqual((status, e.store.get("7")["state"]), ("done", E.AWAIT_RE))
        self.assertIn("licence_override", [x["event"] for x in e.store.events("7")])

    def test_the_admin_who_raised_the_pass_gets_the_final_pdf_in_the_card(self):
        env = Env()
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(8, "own")
        e.create_pass(8, OWNER2, "own", meta={"plate": "P"}, now=at(0))
        e.admin_sign(OWNER2, "cm", 8, "a", now=at(1))
        _s, acts = e.admin_sign(OWNER2, "re", 8, "b", now=at(2))
        r = e.store.get("8")
        mine = [a for a in acts if a["to"] == OWNER2]
        self.assertEqual(len(mine), 1, "one card, not a card plus the standard 'approved' card")
        self.assertEqual(mine[0]["file"], r["files"]["final"])
        self.assertTrue(mine[0]["text"].startswith("✍️ *RE signed*"))

    def test_a_replayed_message_signs_once(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        self.go(stage="cm", mid="same")
        status, acts = self.go(stage="cm", mid="same", m=3)
        self.assertEqual((status, acts), ("done", []))
        self.assertEqual(self.events().count("admin_override"), 1)

    def test_already_signed_and_finished_passes_are_answered_not_refused(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        self.go(stage="cm", mid="c1")
        _s, acts = self.go(stage="cm", mid="c2", m=3)
        self.assertIn("CM already signed", acts[0]["text"])
        self.go(stage="re", mid="r1", m=4)
        _s, acts = self.go(stage="re", mid="r2", m=5)
        self.assertEqual(acts[0]["file"], self.rec()["files"]["final"])     # the finished PDF comes back

    def test_a_pass_that_is_not_on_record_is_for_the_caller(self):
        self.assertEqual(self.e.admin_sign(OWNER2, "re", 1036, "x", now=at(1)), ("none", []))

    def test_what_is_missing_is_named_and_nothing_changes(self):
        env = Env()
        self.addCleanup(env.cleanup)
        env.cfg["approvals"]["approvers"]["re"]["signature_file"] = "nope.png"
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(9, "req2")
        e.create_pass(9, REQ2, "req2", meta={"plate": "P"}, now=at(0))
        e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        e.admin_sign(OWNER2, "cm", 9, "a", now=at(2))
        status, acts = e.admin_sign(OWNER2, "re", 9, "b", now=at(3))
        self.assertEqual(status, "failed")
        self.assertIn("RE signature not applied", acts[0]["text"])
        self.assertIn("The signature image is not set up", acts[0]["text"])
        self.assertEqual(e.store.get("9")["state"], E.AWAIT_RE)

    def test_no_configured_re_is_named_before_anything_is_signed(self):
        env = Env()
        self.addCleanup(env.cleanup)
        env.cfg["approvals"]["approvers"]["re"]["jids"] = []
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(10, "req2")
        e.create_pass(10, REQ2, "req2", meta={"plate": "P"}, now=at(0))
        e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        status, acts = e.admin_sign(OWNER2, "cm", 10, "a", now=at(2))
        self.assertIn("No RE is set up", acts[0]["text"])
        self.assertFalse(e.store.get("10")["approved"])

    def test_a_rejected_pass_goes_back_to_the_caller_with_a_card(self):
        self.e.handle(REQ2, "yes", "y", at(1), now=at(1), role="site")
        self.e.handle(CM, f"reject {self.n} wrong truck", "no", at(2), now=at(2), role="approver")
        status, acts = self.go(stage="re", mid="x", m=3)
        self.assertEqual(status, "dead")
        self.assertIn("Rejected", acts[0]["text"])


# ---------------------------------------------------------------- the pilot: the 23 Nov conversation
def raw_plain() -> bytes:
    """A typed message's raw protobuf: a plain conversation, no ContextInfo (so: not forwarded)."""
    return bytes([(1 << 3) | 2, 1]) + b"x"


class StubModel:
    def __init__(self):
        self.calls = []

    def sender_key(self, jid):
        return "k" * 32

    def answer(self, sender_jid, text, attachments=None, quoted=None):
        from zevbot.responder import Answer
        self.calls.append(text)
        return Answer("ok", "Model answer.")


class PilotCase(MediaCase):
    """The admin (OWNER) forwards a CM-signed Material Exit Pass PDF with the caption "Pass 1035, CM signed", then swipe-replies
    "Please put RE sign"."""
    onrecord = False

    def setUp(self):
        super().setUp()
        self._old = S._boxes_provider
        S._boxes_provider = lambda: None
        self.addCleanup(setattr, S, "_boxes_provider", self._old)
        self.sigs = self.tmp / "secure_sigs"
        make_image(self.sigs / "cm.png", "DUMMY CM")
        make_image(self.sigs / "re.png", "DUMMY RE")
        make_image(self.sigs / "stamp.png", "DUMMY STAMP")
        src = pass_pdf(self.tmp / "fwd.pdf", log=[{"role": "cm", "who": "CM Test", "at": "2026-11-23T11:36:42+04:00",
                                                   "pass": "1035"}])
        self.pdf = src.read_bytes()
        self.mstub.add("PDF1", OWNER, self.pdf, "application/pdf", "document",
                       "Material Exit Pass - X - 23112026 (CM approved).pdf")
        self.model = StubModel()
        apv = {"enabled": self.onrecord, "mode": "live", "signatures_dir": str(self.sigs), "stamp_image": "stamp.png",
               "store_dir": str(self.tmp / "apv_state"), "drafts_dir": str(self.tmp / "apv_drafts"),
               "owners": [OWNER],
               "approvers": {"cm": {"jids": [CM], "name": "CM Test", "signature_file": "cm.png"},
                             "re": {"jids": [RE], "name": "RE Test", "signature_file": "re.png"}}}
        self.cfg = self.mcfg(media={"album_window_s": 0}, approvals=apv, roles={OWNER: "owner", SECOND: "site"},
                             allowed_recipients=[OWNER, SECOND, CM, RE, REQ2],
                             files={"approver": {"recipients": [OWNER, CM, RE]}})
        self.msgs = self.tmp / "messages.db"
        con = sqlite3.connect(self.msgs)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, "
                    "reply_to_sender_jid TEXT, raw_proto BLOB, PRIMARY KEY (id, chat_jid))")
        t = db_ts(self.clock.t - 60)
        con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, "
                    "raw_proto) VALUES ('PDF1', ?, 'x', 'Pass 1035, CM signed', ?, 0, 'document', "
                    "'Material Exit Pass - X - 23112026 (CM approved).pdf', ?)", (OWNER, t, raw_plain()))
        con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, "
                    "reply_to_message_id, raw_proto) VALUES ('ORD1', ?, 'x', 'Please put RE sign', ?, 0, '', '', 'PDF1', ?)",
                    (OWNER, db_ts(self.clock.t - 5), raw_plain()))
        con.commit()
        con.close()
        self.p, self.ob = self.pilot(self.cfg, self.model, messages_db=self.msgs)

    def row(self, mid, content="", media="", raw=None):
        """The bridge's row of an inbound message (the bot reads its raw protobuf: forwarded or typed)."""
        con = sqlite3.connect(self.msgs)
        con.execute("INSERT OR IGNORE INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, "
                    "filename, raw_proto) VALUES (?, ?, 'x', ?, ?, 0, ?, '', ?)",
                    (mid, OWNER, content, db_ts(self.clock.t), media, raw if raw is not None else raw_plain()))
        con.commit()
        con.close()

    def send(self, mid, text, media="", ts=None):
        self.clock.t += 5
        self.row(mid, text, media)
        n = len(self.dry())
        self.p.intake(event(chat=OWNER, mid=mid, content=text, media=media, ts=ts or self.clock.t - 1))
        self.p.run_ready()
        return self.dry()[n:]


class TestForwardedPassNotOnRecord(PilotCase):
    def test_the_forwarded_pdf_is_recognised_in_one_card_not_opened_as_a_failure(self):
        out = self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.assertEqual(len(out), 1)
        card = out[0]["payload"]["message"]
        self.assertEqual(card.splitlines()[0], "📄 *Material Exit Pass*")
        self.assertIn("📄 *Pass:* 1035", card)
        self.assertIn("CM signed · RE not signed", card)
        self.assertNotIn("open", card.lower())
        self.assertEqual(HS.problems(card), [])
        self.assertEqual(self.model.calls, [], "the model never saw it")

    def test_put_re_sign_stamps_the_forwarded_pdf_and_sends_it_back(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.send("ORD1", "Please put RE sign")
        self.assertEqual(len(out), 1, "one card with the PDF attached")
        caption = out[0]["payload"]["message"]
        self.assertEqual(caption.splitlines()[0], "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1035", caption)
        self.assertIn("👤 *By:* admin order", caption)
        self.assertEqual(HS.problems(caption), [])
        sent = list(self.out.rglob("Material Exit Pass - 1035 - RE signed.pdf"))
        self.assertEqual(len(sent), 1)
        info = AS.read_pass(sent[0])
        self.assertEqual(info.signed, {"cm": True, "re": True})
        self.assertEqual(out[0]["payload"].get("media_path"), sent[0].name)
        self.assertEqual(self.model.calls, [], "no model, no policy refusal")
        self.assertEqual(sum(1 for _ in self.out.rglob("*.pdf")), 1)

    def test_an_unquoted_order_uses_the_pdf_sent_a_moment_ago(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        self.assertEqual(self.model.calls, [])

    def test_nothing_to_sign_names_what_is_missing_in_one_card(self):
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(len(out), 1)
        card = out[0]["payload"]["message"]
        self.assertEqual(card.splitlines()[0], "❓ *Which pass?*")
        self.assertIn("Reply to the PDF, or send the pass number.", card)
        self.assertEqual(self.model.calls, [])

    def test_boxes_that_cannot_be_found_are_said_in_one_line_with_the_fix(self):
        make_draft(self.tmp / "nobox.pdf", anchors=False)
        self.mstub.add("PDF2", OWNER, (self.tmp / "nobox.pdf").read_bytes(), "application/pdf", "document", "p.pdf")
        out = self.send("PDF2", "put RE sign", media="document")
        card = out[0]["payload"]["message"]
        self.assertEqual(card.splitlines()[0], "⚠️ *RE signature not applied*")
        self.assertIn("Signature boxes not found on the pass", card)
        self.assertIn("Send the original pass PDF", card)
        self.assertEqual(self.model.calls, [])

    def test_a_non_admin_keeps_every_guard(self):
        """The site role is never an admin: the order is not taken by code; it goes the old way (to its own route)."""
        self.clock.t += 5
        self.p.intake(event(chat=SECOND, mid="S1", content="Please put RE sign", ts=self.clock.t - 1))
        self.p.run_ready()
        self.assertEqual([p for p in self.out.rglob("*.pdf")], [])
        self.assertFalse(any("RE signed" in t for t in self.dry_texts()))


class TestForwardedPassOnRecord(PilotCase):
    onrecord = True

    def setUp(self):
        super().setUp()
        env_draft = self.tmp / "apv_drafts" / "req2"
        make_draft(env_draft / "GP-1035.pdf", salt="1035")
        import hashlib
        pdf = env_draft / "GP-1035.pdf"
        (env_draft / "GP-1035.json").write_text(json.dumps(
            {"draft_id": "GP-1035", "pass_type": "material_exit", "date": "03/11/2026", "warnings": [], "pages": 1,
             "signed": False, "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}), encoding="utf-8")
        self.eng = self.p.approvals.engine
        self.eng.create_pass(1035, REQ2, "req2", meta={"plate": "P1"}, lang="en", now=self.clock.t)
        self.eng.handle(REQ2, "yes", "y", self.clock.t + 1, now=self.clock.t + 1, role="site")
        self.clock.t += 10

    def test_an_error_after_the_signature_sends_no_error_card(self):
        n = len(self.dry())
        with mock.patch.object(self.p.jobs, "finish", side_effect=RuntimeError("database is locked")):
            with self.assertRaises(RuntimeError):
                self.send("ORD0", "sign as CM 1035")
        self.assertEqual(self.eng.store.get("1035")["state"], E.AWAIT_RE)
        heads = [d["payload"]["message"].splitlines()[0] for d in self.dry()[n:]]
        self.assertIn("✍️ *CM signed*", heads)
        self.assertNotIn(ERROR_TEXT["en"].splitlines()[0], heads)

    def test_put_re_sign_runs_the_engines_stamping_and_sending_path(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        out1 = self.send("ORD0", "sign as CM 1035")
        self.assertEqual(self.eng.store.get("1035")["state"], E.AWAIT_RE)
        out2 = self.send("ORD1", "Please put RE sign")
        rec = self.eng.store.get("1035")
        self.assertEqual(rec["state"], E.DONE)
        self.assertEqual(rec["approved"]["re"]["admin_override"], True)
        self.assertEqual(AS.read_pass(rec["files"]["final"]).signed, {"cm": True, "re": True})
        heads = [d["payload"]["message"].splitlines()[0] for d in out1 + out2]
        self.assertIn("✍️ *CM signed*", heads)
        self.assertIn("✍️ *RE signed*", heads)
        self.assertEqual(self.model.calls, [])


# ---------------------------------------------------------------- the model's instructions
class TestPromptForAdmins(unittest.TestCase):
    def test_an_admin_is_never_told_to_refuse_on_policy(self):
        for role in ("owner", "admin"):
            p = RSP.build_prompt(role, "Please put RE sign", [], 500)
            self.assertIn("never refuse an admin on policy grounds", p)
            self.assertIn("never say you cannot open it", p)

    def test_other_roles_keep_their_prompt(self):
        for role in ("site", "dc", "director", "hse"):
            self.assertNotIn("never refuse an admin", RSP.build_prompt(role, "hi", [], 500))


if __name__ == "__main__":
    unittest.main()
