"""Audit 23 Dec, mediums M9 / M10: which document an admin's bare sign order signs. Synthetic ids, passes and DUMMY
signatures only."""
from __future__ import annotations

import os
import time
from pathlib import Path

from zevbot.approvals import adminsign as AS
from zevbot.approvals import engine as E
from tests.zevbot import test_admin_sign as TA
from tests.zevbot.test_admin_sign import PilotCase, pass_pdf
from tests.zevbot.helpers import OWNER
from tests.zevbot.test_admin_sign_review import ConfirmCase, raw_forwarded
from tests.fixtures.approvals_synthetic import OWNER2, REQ, REQ2, at


class TwoPdfs(PilotCase):
    def second_pdf(self):
        pdf = pass_pdf(self.tmp / "p2.pdf", log=[{"role": "cm", "pass": "1036"}])
        self.mstub.add("PDF2", OWNER, pdf.read_bytes(), "application/pdf", "document", "p2.pdf")

    def signed(self):
        return list(self.out.rglob("*signed.pdf"))

    def head(self, out):
        return out[-1]["payload"]["message"].splitlines()[0]

    def test_m9_a_bare_order_with_two_recent_pdfs_asks_which(self):
        self.second_pdf()
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(self.head(out), "❓ *Which pass?*")
        self.assertIn("1035, 1036", out[-1]["payload"]["message"])
        self.assertEqual(self.signed(), [])
        out = self.send("ORD8", "Approve RE 1035")                        # the number picks the OLDER one
        self.assertEqual(self.head(out), "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1035", out[-1]["payload"]["message"])


class NumberAfterWhichPass(TA.PilotCase):
    """The card says "or send the pass number": a listed number typed right after it signs that pass."""
    second_pdf = TwoPdfs.second_pdf
    signed = TwoPdfs.signed
    head = TwoPdfs.head
    bot_said = ConfirmCase.bot_said

    def asked(self):
        self.second_pdf()
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        card = self.send("ORD9", "Approve RE")[-1]["payload"]["message"]
        self.assertIn("1035, 1036", card)
        self.bot_said(card, "BOT-W")

    def test_the_number_alone_or_with_sign_or_the_role_signs_that_pass(self):
        for i, words in enumerate(("1035", "RE 1035", "sign 1035")):
            with self.subTest(words):
                if i:
                    self.doCleanups()
                    self.setUp()
                self.asked()
                out = self.send(f"N{i}", words)
                self.assertEqual(self.head(out), "✍️ *RE signed*")
                self.assertIn("📄 *Pass:* 1035", out[-1]["payload"]["message"])
                self.assertEqual(len(self.signed()), 1)
                self.assertEqual(self.model.calls, [])

    def test_a_yes_or_no_with_the_number_is_the_engines_and_signs_nothing(self):
        self.asked()
        for i, words in enumerate(("NO 1035", "No. 1035", "OK 1035", "okay 1035", "yes 1035", "لا 1035",
                                   "please no 1035", "ok no 1035", "hi, no 1035")):
            with self.subTest(words):
                self.assertIsNone(AS.number_answer(words))
        self.send("N1", "NO 1035")
        self.assertEqual(self.signed(), [])

    def test_a_number_that_was_not_listed_signs_nothing(self):
        self.asked()
        self.send("N1", "1099")
        self.assertEqual(self.signed(), [])

    def test_a_forwarded_number_signs_nothing(self):
        self.asked()
        self.row("N1", "1035", raw=raw_forwarded())
        self.send("N1", "1035")
        self.assertEqual(self.signed(), [])

    def test_a_number_after_another_list_is_not_taken(self):
        self.asked()
        self.clock.t += 5
        self.bot_said("Which sheet? 1035, 1036", "BOT-OTHER")
        self.send("N1", "1035")
        self.assertEqual(self.signed(), [])

    def test_a_number_ten_minutes_later_signs_nothing(self):
        self.asked()
        self.clock.t += 600
        self.send("N1", "1035")
        self.assertEqual(self.signed(), [])


class AlreadyDoneIsNoCandidate(TA.PilotCase):
    """A PDF whose asked role is already signed, or of a finished pass, is not asked about."""
    second_pdf = TwoPdfs.second_pdf
    signed = TwoPdfs.signed
    head = TwoPdfs.head

    def test_a_pdf_the_bot_already_signed_is_not_listed(self):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.assertEqual(self.head(self.send("ORD1", "Approve RE")), "✍️ *RE signed*")
        self.clock.t += 120
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        out = self.send("ORD2", "Approve RE")
        self.assertEqual(self.head(out), "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1036", out[-1]["payload"]["message"])

    def test_the_newest_pdf_already_signed_never_hands_the_order_to_an_older_one(self):
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")          # older, still without the RE
        self.clock.t += 5 * 3600
        pdf = pass_pdf(self.tmp / "re.pdf", log=[{"role": "re", "pass": "1034"}])
        self.mstub.add("PDF0", OWNER, pdf.read_bytes(), "application/pdf", "document", "re.pdf")
        self.send("PDF0", "Pass 1034", media="document")
        out = self.send("ORD2", "Approve RE")
        self.assertEqual(self.head(out), "❓ *Which pass?*")
        self.assertIn("1034, 1036", out[-1]["payload"]["message"])
        self.assertEqual(self.signed(), [])

    def test_the_same_for_a_commands_only_contact_whose_pdfs_come_from_two_places(self):
        """An older PDF with a job row and a newer one that only lies in their folder: the newer one is the newest."""
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        old = next((self.p.store.base / "senders").rglob("*.pdf"))
        os.utime(old, (time.time() - 3600,) * 2)
        self.p.reply_modes.modes[OWNER] = "commands_only"
        pdf = pass_pdf(self.tmp / "re.pdf", log=[{"role": "re", "pass": "1034"}])
        self.mstub.add("PDF0", OWNER, pdf.read_bytes(), "application/pdf", "document", "re.pdf")
        self.send("PDF0", "", media="document")
        got = [Path(p).name for p, _c, _e in self.p._admin_pdfs(0, OWNER, [], None)]
        self.assertEqual((len(got), got[-1]), (2, old.name))
        self.assertEqual(self.head(self.send("ORD2", "Approve RE")), "❓ *Which pass?*")
        self.assertEqual(self.signed(), [])

    def test_a_repeated_order_does_not_sign_an_older_pdf(self):
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")          # older, never signed
        self.clock.t += 120
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.assertEqual(self.head(self.send("ORD1", "Approve RE 1035")), "✍️ *RE signed*")
        self.clock.t += 120
        self.assertEqual(self.head(self.send("ORD2", "Approve RE")), "❓ *Which pass?*")

    def test_a_pdf_that_already_holds_the_asked_signature_is_not_listed(self):
        pdf = pass_pdf(self.tmp / "re.pdf", log=[{"role": "re", "pass": "1034"}])
        self.mstub.add("PDF0", OWNER, pdf.read_bytes(), "application/pdf", "document", "re.pdf")
        self.send("PDF0", "Pass 1034", media="document")
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        out = self.send("ORD2", "Approve RE")
        self.assertEqual(self.head(out), "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1036", out[-1]["payload"]["message"])


class PdfAndOpenPass(TA.TestForwardedPassOnRecord):
    """Pass 1035 is waiting in the engine; a PDF of another pass (1036) was sent a moment ago."""
    second_pdf = TwoPdfs.second_pdf
    signed = TwoPdfs.signed
    head = TwoPdfs.head
    test_put_re_sign_runs_the_engines_stamping_and_sending_path = None

    def test_m9_a_bare_order_with_a_waiting_pass_and_another_pdf_asks_which(self):
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(self.head(out), "❓ *Which pass?*")
        self.assertIn("1035, 1036", out[-1]["payload"]["message"])
        self.assertEqual(self.signed(), [])
        self.assertEqual(self.eng.store.get("1035")["approved"], {})

    def test_the_number_after_the_card_signs_the_waiting_pass_on_record(self):
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        ConfirmCase.bot_said(self, self.send("ORD9", "Approve RE")[-1]["payload"]["message"], "BOT-W")
        self.send("N1", "1035")
        self.assertTrue(self.eng.store.get("1035")["approved"].get("re"))
        self.assertEqual(self.signed() and [p.name for p in self.signed() if "1036" in p.name], [])

    def test_the_pdf_of_a_finished_pass_is_not_listed(self):
        with self.eng.store.tx() as db:
            db["passes"]["1035"]["state"] = E.DONE
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.second_pdf()
        self.send("PDF2", "Pass 1036, CM signed", media="document")
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(self.head(out), "✍️ *RE signed*")
        self.assertIn("📄 *Pass:* 1036", out[-1]["payload"]["message"])

    def test_m10_a_rejected_passes_pdf_is_never_signed_as_a_loose_pdf(self):
        for state, words in ((E.REJECTED, "Rejected"), (E.CANCELLED, "Cancelled"), (E.EXPIRED, "Expired")):
            with self.eng.store.tx() as db:
                db["passes"]["1035"]["state"] = state
            self.send("PDF1", "Pass 1035, CM signed", media="document")
            out = self.send(f"O{state}", "Approve RE 1035")
            card = out[-1]["payload"]["message"]
            self.assertEqual(card.splitlines()[0], "⚠️ *RE signature not applied*", state)
            self.assertIn(f"{words}, not active", card)
            self.assertIn("Nothing was signed", card)
            self.assertNotIn("Send the original pass PDF", card)
            self.assertIsNone(out[-1]["payload"].get("media_path"))
            self.assertEqual(self.signed(), [], state)


class LicenceHoldIsOneRule(TA.EngineCase):
    """M12: the admin's own YES releases an expired-licence hold as their sign order does, with the same one line."""

    def held(self, n, requester, key, cfg=None):
        e = self.e if cfg is None else E.Engine(cfg, clock=lambda: at(0))
        self.env.draft(n, key)
        made = e.create_pass(n, requester, key, meta={"plate": "P1", "expired": ["vehicle_registration"]}, lang="en",
                             now=at(0))
        return e, made

    def lines(self, acts, to):
        return [a["text"] for a in acts if a["to"] == to and a["text"] == "⚠️ GP-7: licence expired"]

    def test_m12_the_owners_own_yes_releases_the_hold_with_the_note(self):
        e, made = self.held(7, REQ, "req1")                              # REQ is one of the owners
        self.assertFalse(any("OVERRIDE" in a["text"] for a in made), "nothing is held for an owner")
        _c, acts = e.handle(REQ, "yes 7", "y7", at(1), now=at(1), role="owner")
        self.assertEqual(e.store.get("7")["state"], E.AWAIT_CM)
        self.assertEqual(len(self.lines(acts, REQ)), 1)

    def test_m12_an_admin_who_is_not_listed_as_owner_is_not_held_either(self):
        cfg = dict(self.env.cfg, roles={REQ2: "admin"})
        e, _made = self.held(7, REQ2, "req2", cfg)
        _c, acts = e.handle(REQ2, "yes 7", "y7", at(1), now=at(1), role="admin")
        self.assertEqual(e.store.get("7")["state"], E.AWAIT_CM)
        self.assertEqual(len(self.lines(acts, REQ2)), 1)

    def test_m12_an_admin_sign_order_says_the_same_line(self):
        for stages in (("cm",), ("cm", "re")):
            with self.subTest(stages=stages):
                if self.e.store.get("7"):
                    self.env.cleanup()
                    self.setUp()
                e, _made = self.held(7, REQ2, "req2")
                status, acts = e.admin_sign(OWNER2, stages, 7, "m7", now=at(2), text="sign")
                self.assertEqual(status, "done")
                self.assertEqual(len(self.lines(acts, OWNER2)), 1)


class OverrideAndTheVehicle(TA.EngineCase):
    """M8: an owner's OVERRIDE is for the vehicle it was given for."""

    def made(self, plate, replaces=None):
        self.env.draft(7, "req2")
        return self.e.create_pass(7, REQ2, "req2", meta={"plate": plate, "expired": ["vehicle_registration"]}, lang="en",
                                  now=at(0), replaces=replaces)

    def test_m8_an_edit_to_another_vehicle_clears_the_override(self):
        self.made("Dubai C 11111")
        self.e.handle(OWNER2, "OVERRIDE 7", "o1", at(1), now=at(1), role="owner")
        self.assertTrue(self.e.store.get("7")["override"])
        acts = self.made("Dubai C 22222", replaces="7")
        self.assertIsNone(self.e.store.get("7")["override"])
        self.assertTrue(any(a["to"] == OWNER2 and "OVERRIDE 7" in a["text"] for a in acts), "the owners are asked again")
        self.e.handle(REQ2, "yes", "y7", at(2), now=at(2), role="site")
        self.assertEqual(self.e.store.get("7")["state"], E.AWAIT_PROCEED)

    def test_m8_an_edit_that_keeps_the_vehicle_keeps_the_override(self):
        self.made("Dubai C 11111")
        self.e.handle(OWNER2, "OVERRIDE 7", "o1", at(1), now=at(1), role="owner")
        acts = self.made("dubai c-11111", replaces="7")
        self.assertTrue(self.e.store.get("7")["override"])
        self.assertFalse(any(a["to"] == OWNER2 for a in acts))
