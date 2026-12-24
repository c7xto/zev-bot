"""Leftover findings about admin sign orders (24 Dec). Synthetic ids, passes and DUMMY signatures only."""
from __future__ import annotations

import sqlite3
from unittest import mock
from zevbot import quotes as QU
from zevbot.approvals import adminsign as AS
from zevbot.approvals import engine as E
from zevbot.config import mask_id
from tests.zevbot import test_admin_sign as TA
from tests.zevbot.helpers import OWNER
from tests.zevbot.test_admin_sign import pass_pdf, raw_plain
from tests.zevbot.test_jobs_inbox import db_ts
from tests.zevbot import test_mediums_sign as MS


class Left(TA.PilotCase):
    second_pdf = MS.TwoPdfs.second_pdf
    signed = MS.TwoPdfs.signed
    head = MS.TwoPdfs.head
    bot_said = MS.NumberAfterWhichPass.bot_said

    def swipe(self, mid, text, to):
        con = sqlite3.connect(self.msgs)
        con.execute("INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, "
                    "reply_to_message_id, raw_proto) VALUES (?, ?, 'x', ?, ?, 0, '', '', ?, ?)",
                    (mid, OWNER, text, db_ts(self.clock.t + 4), to, raw_plain()))
        con.commit()
        con.close()
        return self.send(mid, text)

    def two_loose(self):
        self.second_pdf()
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.send("PDF2", "Pass 1036, CM signed", media="document")

    def test_a_swiped_number_on_the_which_card_signs_that_pdf(self):
        self.two_loose()
        card = self.send("ORD9", "Approve RE")[-1]["payload"]["message"]
        self.bot_said(card, "BOT-W")
        out = self.swipe("N1", "1035", "BOT-W")
        self.assertEqual(self.head(out), "✍️ *RE signed*", out)
        self.assertIn("📄 *Pass:* 1035", out[-1]["payload"]["message"])

    def test_the_which_card_names_the_role_and_the_older_card_keeps_its_own(self):
        self.two_loose()
        re_card = self.send("ORD9", "Approve RE")[-1]["payload"]["message"]
        self.bot_said(re_card, "BOT-RE")
        cm_card = self.send("ORD8", "Approve CM and RE")[-1]["payload"]["message"]
        self.assertIn("*Sign as:* RE", re_card)
        self.assertIn("*Sign as:* CM and RE", cm_card)
        self.clock.t += 2
        self.bot_said(cm_card, "BOT-CM")
        out = self.swipe("N1", "1035", "BOT-RE")
        self.assertEqual(self.head(out), "✍️ *RE signed*", out)

    def test_a_number_nothing_has_never_takes_an_unnumbered_pdf(self):
        pdf = pass_pdf(self.tmp / "nonum.pdf")
        self.mstub.add("PDF3", OWNER, pdf.read_bytes(), "application/pdf", "document", "nonum.pdf")
        self.send("PDF3", "", media="document")
        out = self.send("ORD9", "Approve RE 1035")
        self.assertEqual(self.signed(), [], out)
        self.assertEqual(self.head(out), "❓ *Which pass?*", out)
        self.assertIn("not found", out[-1]["payload"]["message"])

    def test_a_confirmed_forwarded_order_never_signs_an_unnumbered_pdf(self):
        pdf = pass_pdf(self.tmp / "nonum.pdf")
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.mstub.add("PDF3", OWNER, pdf.read_bytes(), "application/pdf", "document", "nonum.pdf")
        self.send("PDF3", "", media="document")
        with mock.patch.object(QU, "forwarded_state", return_value=True):
            card = self.send("ORD9", "Approve RE 1035")[-1]["payload"]["message"]
        self.bot_said(card, "BOT-C")
        out = self.send("Y1", "yes")
        self.assertEqual(len(self.signed()), 1, out)
        info = AS.read_pass(self.signed()[0])
        self.assertTrue(info.signed["cm"], info)          # the real 1035 (CM signed), not the unnumbered one

    def test_a_confirmed_forwarded_order_with_only_an_unnumbered_pdf_says_not_found(self):
        pdf = pass_pdf(self.tmp / "nonum.pdf")
        self.mstub.add("PDF3", OWNER, pdf.read_bytes(), "application/pdf", "document", "nonum.pdf")
        self.send("PDF3", "", media="document")
        with mock.patch.object(QU, "forwarded_state", return_value=True):
            card = self.send("ORD9", "Approve RE 1035")[-1]["payload"]["message"]
        self.bot_said(card, "BOT-C")
        out = self.send("Y1", "yes")
        self.assertEqual(self.signed(), [], out)
        self.assertIn("not found", out[-1]["payload"]["message"])

    def test_a_number_swiped_onto_the_card_of_another_pass_asks(self):
        self.two_loose()
        card = self.send("ORD9", "Approve RE 1036")[-1]["payload"]["message"]
        self.assertIn("1036", card)
        self.bot_said(card, "BOT-36")
        before = len(self.signed())
        out = self.swipe("N1", "Approve RE 1035", "BOT-36")
        self.assertEqual(len(self.signed()), before, out)
        self.assertEqual(self.head(out), "❓ *Which pass?*", out)


class ErrorAfterTheSave(TA.TestForwardedPassOnRecord):
    """The signature is saved, then sending fails or the process dies."""
    test_an_error_after_the_signature_sends_no_error_card = None
    test_put_re_sign_runs_the_engines_stamping_and_sending_path = None

    def got(self, out, jid):
        return [o["payload"] for o in out if o["payload"].get("recipient") == mask_id(jid)]

    def pdfs(self, out, jid):
        return [p for p in self.got(out, jid) if p.get("media_path")]

    def later(self):
        n = len(self.dry())
        self.clock.t += 60
        self.p.tick()
        return self.dry()[n:]

    def heads(self, out, jid):
        return [p["message"].splitlines()[0] for p in self.got(out, jid)]

    def test_the_final_pdf_still_goes_once(self):
        self.send("ORD0", "sign as CM 1035")
        with mock.patch.object(self.p.approvals, "dispatch", side_effect=RuntimeError("x")):
            out = self.send("ORD1", "approve RE 1035")
        self.assertEqual(self.eng.store.get("1035")["state"], E.DONE)
        self.assertNotIn("not applied", str(out))
        out += self.later()
        self.assertEqual(self.heads(out, OWNER), ["\u270d\ufe0f *RE signed*"], out)
        self.assertEqual(len(self.pdfs(out, TA.REQ2)), 1, out)
        again = self.later() + self.send("ORD2", "approve RE 1035")
        self.assertEqual(self.pdfs(again, TA.REQ2), [], again)

    def test_the_admins_card_says_signed_at_once_and_only_once(self):
        with mock.patch.object(self.p.approvals, "dispatch", side_effect=RuntimeError("x")):
            out = self.send("ORD1", "approve CM 1035")
        self.assertEqual(self.heads(out, OWNER), ["\u270d\ufe0f *CM signed*"], out)
        out += self.later()
        self.assertEqual(self.heads(out, OWNER), ["\u270d\ufe0f *CM signed*"], out)
        self.assertTrue(self.pdfs(out, TA.RE), out)

    def test_a_crash_after_the_save_is_made_good_at_the_restart(self):
        with mock.patch.object(self.p.approvals, "dispatch", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.send("ORD1", "approve RE and CM 1035")
        n = len(self.dry())
        self.p.close()
        self.clock.t += 30
        self.p, _ = self.pilot(self.cfg, self.model, jobs=self.jobstore(), messages_db=self.msgs)
        self.p.start()
        self.p.run_ready()
        out = self.dry()[n:] + self.later()
        self.assertEqual(len(self.got(out, OWNER)), 1, out)
        self.assertEqual(len(self.pdfs(out, TA.REQ2)), 1, out)


class ResendLooksAtThePassAgain(ErrorAfterTheSave):
    """The admin signs CM, sending fails; by the time of the resend the pass has moved on."""
    test_the_final_pdf_still_goes_once = None
    test_the_admins_card_says_signed_at_once_and_only_once = None
    test_a_crash_after_the_save_is_made_good_at_the_restart = None

    def fail_cm(self):
        with mock.patch.object(self.p.approvals, "dispatch", side_effect=RuntimeError("x")):
            self.send("ORD1", "approve CM 1035")

    def quiet(self, out):
        self.assertEqual(self.got(out, TA.RE), [], out)
        self.assertEqual(self.got(out, TA.REQ2), [], out)

    def test_a_completed_pass_asks_nobody(self):
        self.fail_cm()
        self.send("ORD2", "approve RE 1035")
        self.assertEqual(self.eng.store.get("1035")["state"], E.DONE)
        self.quiet(self.later())

    def test_a_rejected_pass_asks_nobody(self):
        self.fail_cm()
        self.eng.handle(TA.RE, "NO 1035 wrong truck", "no", self.clock.t + 1, now=self.clock.t + 1)
        self.assertEqual(self.eng.store.get("1035")["state"], E.REJECTED)
        self.quiet(self.later())

    def test_after_a_day_it_is_given_up(self):
        self.fail_cm()
        self.clock.t += 25 * 3600
        out = self.later()
        self.assertEqual([p for p in self.got(out, TA.RE) if p.get("media_path")], [], out)
        self.assertEqual(self.eng.store.read().get("unsent") or {}, {})


class LoosePdfQueuedThenError(Left):
    def test_no_error_card_and_no_second_copy(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        real, calls = self.p.outbox.flush, []

        def boom():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("x")
            return real()
        with mock.patch.object(self.p.outbox, "flush", side_effect=boom):
            out = self.send("ORD9", "Approve RE 1035")
        self.assertNotIn("not applied", str(out))
        out = self.send("ORD8", "Approve RE 1035")          # a new order: the signed PDF again, once
        pdfs = [o for o in out if o["payload"].get("media_path") and "ORD" not in o["payload"]["media_path"]]
        self.assertEqual(self.head(out), "\u2139\ufe0f *RE already signed*", out)
        self.assertTrue(out[-1]["payload"].get("media_path"), out)
        self.assertEqual(len([o for o in out if "already signed" in o["payload"].get("message", "")]), 1, out)
        self.assertEqual(AS.read_pass(self.signed()[-1]).signed, {"cm": True, "re": True})
