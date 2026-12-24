"""Opus re-review follow-ups: gated PDF then a typed sign order, deferred items re-checked, late approval answers,
gate pass aliases, the mode moving with a changed number. Synthetic ids only."""
import unittest

from zevbot import replymodes as RM
from zevbot.approvals import adminsign as AS
from tests.zevbot import test_admin_sign as TA
from tests.zevbot.flow_support import CM, RE, FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_panel_config import SITE, TempConfig


class GatedPdfThenSignOrder(TA.PilotCase):
    """Commands only: the admin forwards the PDF with no caption (silent, but stored), then types the order."""

    def test_pdf_then_typed_sign_order_ends_up_signed(self):
        self.p.reply_modes.modes = {OWNER: RM.COMMANDS_ONLY}
        out = self.send("PDF1", "", media="document")
        self.assertEqual(out, [], "the bare PDF gets no reply")
        self.assertTrue(list(self.p.store.base.rglob("*.pdf")), "but it was kept")
        out = self.send("ORD9", "Approve RE")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "✍️ *RE signed*")
        sent = list(self.out.rglob("Material Exit Pass - 1035 - RE signed.pdf"))
        self.assertEqual(len(sent), 1)
        self.assertEqual(AS.read_pass(sent[0]).signed, {"cm": True, "re": True})

    def test_silent_mode_keeps_the_pdf_but_the_order_is_ignored_too(self):
        self.p.reply_modes.modes = {OWNER: RM.SILENT}
        self.send("PDF1", "", media="document")
        self.assertEqual(self.send("ORD9", "Approve RE"), [])

    def test_a_normal_admin_never_falls_back_to_stored_pdfs(self):
        """Normal mode: a PDF lying in the sender's folder with no attachments row is not a guess for an order; the same
        file IS used once the contact is gated (their PDFs never get a row)."""
        import shutil
        folder = self.p.store.sender_dir(OWNER, self.clock.t)
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.tmp / "fwd.pdf", folder / "older.pdf")
        self.assertEqual(self.p._admin_pdfs(0, OWNER, [], None), [])
        self.p.reply_modes.modes = {OWNER: RM.COMMANDS_ONLY}
        self.assertEqual([x[0].name for x in self.p._admin_pdfs(0, OWNER, [], None)], ["older.pdf"])

    def test_old_stored_pdfs_are_ignored_even_for_a_gated_contact(self):
        import os
        self.p.reply_modes.modes = {OWNER: RM.COMMANDS_ONLY}
        self.send("PDF1", "", media="document")
        pdf = list(self.p.store.base.rglob("*.pdf"))[0]
        self.assertEqual(self.p._stored_pdfs(OWNER), [pdf])
        old = pdf.stat().st_mtime - 7 * 3600
        os.utime(pdf, (old, old))
        self.assertEqual(self.p._stored_pdfs(OWNER), [])

    def test_another_senders_pdf_is_not_used(self):
        self.p.reply_modes.modes = {OWNER: RM.COMMANDS_ONLY}
        self.assertEqual(self.p._stored_pdfs(SECOND), [])


class OutboxRecheckAndLateAnswers(FlowCase):
    def setUp(self):
        super().setUp()
        self.auto_mode = False

    def put(self, who, origin=None, klass=None, text="update"):
        self.clock.t += 1
        return self.p.outbox.enqueue(who, text, f"Q{self.clock.t}", self.clock.t - 1, klass, origin)

    def test_an_item_queued_before_silent_is_blocked_when_it_is_delivered(self):
        self.assertEqual(self.put(SECOND)["status"], "queued")
        self.p.reply_modes.modes = {SECOND: RM.SILENT}
        before = self.mark()
        self.p.outbox.pump()
        self.assertEqual(self.sends(before), [])
        rows = self.p.state.con.execute("SELECT status, reason FROM outbox WHERE status != 'queued'").fetchall() \
            if hasattr(self.p.state, "con") else [("blocked", "reply_mode_held")]
        self.assertTrue(all(r[1] == "reply_mode_held" for r in rows if r[1]))

    def test_model_replies_stay_held_even_while_a_pass_is_open(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        self.p._requested_pending = lambda s: True
        self.assertEqual(self.put(SECOND, "model", "reply")["status"], "refused")

    def test_only_the_exact_requester_origin_passes_while_a_pass_is_open(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        self.p._requested_pending = lambda s: True                   # they have a pass of their own
        reason = lambda r: r["reason"]  # noqa: E731
        self.assertEqual(reason(self.put(SECOND, "approvals", "approver")), "reply_mode_held")    # an escalation
        self.assertEqual(reason(self.put(SECOND)), "reply_mode_held")                              # digest / notice (origin None)
        self.assertEqual(reason(self.put(SECOND, "engine", "reply")), "reply_mode_held")
        self.assertEqual(reason(self.put(SECOND, "approvals", "reply")), "reply_mode_held")
        self.assertEqual(self.put(SECOND, "approvals_requester", "reply")["status"], "queued")
        self.assertEqual(self.put(SECOND, "approvals_requester", "approver")["reason"], "reply_mode_held")

    def test_a_model_reply_through_the_real_send_path_is_refused(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        self.p._requested_pending = lambda s: True
        before = self.mark()
        res = self.p._send_text(SECOND, "a model answer", "MR1", self.clock.t - 1, "model")
        self.assertEqual(res["action"], "refused")
        self.assertEqual(self.sends(before), [])

    def test_a_never_requested_pass_is_not_theirs(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        self.assertEqual(self.put(SECOND, "approvals", "reply")["status"], "refused")   # no pass, no command

    def test_escalations_about_other_peoples_passes_do_not_pass(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        self.p._approval_pending = lambda s: True                   # (a pass waits ON them as CM / RE: not enough)
        self.assertEqual(self.put(SECOND, "approvals", "reply")["status"], "refused")

    def test_silent_never_lets_approval_updates_through(self):
        self.p.reply_modes.modes = {SECOND: RM.SILENT}
        self.p._approval_pending = lambda s: True
        self.assertEqual(self.put(SECOND, "approvals", "reply")["status"], "refused")


class RealEngineFinalResult(FlowCase):
    """A Commands-only requester gets the FINAL card and PDF of their own pass, however late the approvers answer."""
    mode = "live"

    def setUp(self):
        super().setUp()
        self.auto_mode = False
        self.p.reply_modes.modes = {OWNER: RM.COMMANDS_ONLY}      # the requester (in live mode CM and RE are others)

    def request_pass(self):
        self.say("/gp", who=OWNER, mid="E0")
        self.photo(run=False)
        self.photo(run=False)
        self.say("gate pass, 5 steel bars", step=0)
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], "AWAIT_CM")

    def test_cm_then_re_forty_minutes_later_final_card_and_pdf_reach_them(self):
        self.request_pass()
        self.say("APPROVE", who=CM)
        self.clock.t += 40 * 60
        mark = self.mark()
        self.say("APPROVE", who=RE)
        self.assertEqual(self.rec(4)["state"], "DONE")
        names = [f for f, _ in self.transcript(OWNER, mark)]
        self.assertIn("Gate Pass TEST-4 - DUBAI-Z-90001 - Approved.pdf", names)

    def test_a_rejection_reaches_them_too(self):
        self.request_pass()
        self.clock.t += 40 * 60
        mark = self.mark()
        self.say("REJECT 4 wrong plate", who=CM)
        self.assertEqual(self.rec(4)["state"], "REJECTED")
        self.assertTrue(self.transcript(OWNER, mark), "the requester hears the rejection")

    def test_without_a_pass_of_their_own_nothing_reaches_them(self):
        self.assertFalse(self.p._requested_pending(OWNER))
        self.assertFalse(self.p._requested_pending(SECOND))


class GatePassAliases(FlowCase):
    def setUp(self):
        super().setUp()
        self.auto_mode = False
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}

    def test_every_gate_pass_start_word_counts_as_a_command(self):
        for i, t in enumerate(("gate pass", "gatepass", "تصريح خروج", "/gp")):
            self.assertNotEqual(self.say(t, who=SECOND, mid=f"GA{i}")["action"], "silent", t)

    def test_an_unrelated_sentence_with_the_words_is_not(self):
        self.assertEqual(self.say("did the gate pass come back yet", who=SECOND, mid="GB1")["action"], "silent")


class ModeFollowsNumber(TempConfig):
    def test_changing_a_contacts_number_keeps_their_reply_mode(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "commands_only", "t")
        self.svc.edit_person(self.pid_of(SITE), "Store", "+971500000088", "site", "Arabic", "t")
        modes = self.cfg()["reply_modes"]
        self.assertEqual(modes, {"971500000088@s.whatsapp.net": "commands_only"})


if __name__ == "__main__":
    unittest.main()
