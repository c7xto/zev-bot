"""Opus review fixes for the panel work: H1 outbox choke point, H2 admin PDFs, H3 approver conflicts, M1 guarded undo,
M2 stricter commands, M4 polls do not keep a session alive, L1 restart status, L3 event-log location."""
import json
import tempfile
import unittest
from pathlib import Path

from zevbot import replymodes as RM
from zevbot.brain import events as EV
from zevbot.panel.auth import IDLE_S
from zevbot.panel.configsvc import ConfigError, validate
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_panel_config import OWNER_A, OWNER_B, SITE, TempConfig
from tests.zevbot.test_panel_server import PanelCase

CHAT = "can you tell me what time the site office opens tomorrow morning"
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class OutboxGateTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.auto_mode = False

    def put(self, who, text="status update", key=None):
        self.clock.t += 1
        return self.p.outbox.enqueue(who, text, key or f"K{self.clock.t}", self.clock.t - 1)

    def test_silent_contact_gets_nothing_the_bot_starts_itself(self):
        self.p.reply_modes.modes = {SECOND: RM.SILENT}
        res = self.put(SECOND)
        self.assertEqual((res["status"], res["reason"]), ("refused", "reply_mode_held"))
        self.assertEqual(self.put(OWNER)["status"], "queued")          # everyone else is untouched

    def test_silent_blocks_secrets_and_files_too(self):
        self.p.reply_modes.modes = {SECOND: RM.SILENT}
        self.clock.t += 1
        res = self.p.outbox.send_secret(SECOND, "code card", "SK1", self.clock.t - 1)
        self.assertEqual(res["reason"], "reply_mode_held")
        f = self.tmp / "x.pdf"
        f.write_bytes(PDF)
        res = self.p.outbox.enqueue_file(SECOND, f, "FK1", self.clock.t - 1, "reply", "model")
        self.assertEqual(res["reason"], "reply_mode_held")

    def test_held_messages_are_counted_by_masked_contact_only(self):
        self.p.reply_modes.modes = {SECOND: RM.SILENT}
        self.put(SECOND, "secret words")
        self.put(SECOND, "more secret words")
        raw = self.p.reply_modes.held_path.read_text()
        self.assertEqual(list(json.loads(raw).values())[0]["count"], 2)
        self.assertNotIn("secret", raw)
        self.assertNotIn(SECOND.split("@")[0], raw)

    def test_commands_only_holds_self_started_messages_until_a_command_was_given(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        self.assertEqual(self.put(SECOND)["reason"], "reply_mode_held")
        self.say("/gp", who=SECOND, mid="CG1")                          # a real command opens replies to that person
        self.assertEqual(self.put(SECOND)["status"], "queued")
        self.clock.t += RM.COMMAND_WINDOW_S + 5
        self.assertEqual(self.put(SECOND)["reason"], "reply_mode_held")

    def test_approvers_are_never_gated(self):
        self.p.reply_modes.modes = {OWNER: RM.SILENT}                   # the owner is also CM in test mode
        self.assertEqual(self.put(OWNER)["status"], "queued")
        res = self.say(CHAT, who=OWNER, mid="AP1")
        self.assertNotEqual(res.get("action"), "silent")

    def test_normal_mode_is_not_held(self):
        self.assertEqual(self.put(SECOND)["status"], "queued")


class AdminMediaTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.auto_mode = False

    def test_admin_pdf_with_a_sign_order_caption_passes_in_commands_only(self):
        self.p.reply_modes.modes = {OWNER: RM.COMMANDS_ONLY}
        self.assertNotEqual(self.pdf(PDF, who=OWNER, caption="sign as CM", run=False)["action"], "silent")

    def test_admin_pdf_without_a_caption_is_silent_but_stored(self):
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}
        before = self.mark()
        res = self.pdf(PDF, who=SECOND, run=False)
        self.assertEqual(res["action"], "silent")
        self.settle()
        self.assertEqual(self.sends(before), [])
        self.assertTrue(list(self.p.store.base.rglob("*.pdf")), "the document is kept for a later typed sign order")

    def test_silent_media_is_stored_too(self):
        self.p.reply_modes.modes = {SECOND: RM.SILENT}
        self.pdf(PDF, who=SECOND, run=False)
        self.assertTrue(list(self.p.store.base.rglob("*.pdf")))


class StricterCommandTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.auto_mode = False
        self.p.reply_modes.modes = {SECOND: RM.COMMANDS_ONLY}

    def test_ok_yes_no_status_are_silent_when_nothing_is_pending(self):
        self.p._approval_pending = lambda s: False
        for i, t in enumerate(("ok", "yes", "no", "status")):
            self.assertEqual(self.say(t, who=SECOND, mid=f"W{i}")["action"], "silent", t)

    def test_they_count_when_a_pass_waits_on_that_person(self):
        self.p._approval_pending = lambda s: True
        self.assertNotEqual(self.say("ok", who=SECOND, mid="W9")["action"], "silent")

    def test_unknown_slash_is_not_a_command_but_known_ones_are(self):
        self.assertEqual(self.say("/whatever", who=SECOND, mid="S1")["action"], "silent")
        self.assertNotEqual(self.say("/gp", who=SECOND, mid="S2")["action"], "silent")
        self.assertNotEqual(self.say("/cancel", who=SECOND, mid="S3")["action"], "silent")


class ApproverConflictTests(TempConfig):
    def test_validate_rejects_a_reply_mode_on_cm_re_or_approver_role(self):
        cfg = self.cfg()
        cfg["reply_modes"] = {OWNER_A: "silent"}              # OWNER_A is the CM
        with self.assertRaises(ConfigError):
            validate(cfg)
        cfg["reply_modes"] = {SITE: "commands_only"}
        cfg["roles"][SITE] = "approver"
        with self.assertRaises(ConfigError):
            validate(cfg)

    def test_naming_a_silenced_contact_as_approver_clears_their_mode(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "silent", "t")
        self.svc.set_approver("cm", "+971500000004", "CHANGE", "t")
        self.assertNotIn("reply_modes", self.cfg())

    def test_making_a_silenced_contact_an_approver_role_clears_their_mode(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "silent", "t")
        self.svc.edit_person(self.pid_of(SITE), "Store", "", "approver", "Arabic", "t")
        self.assertNotIn("reply_modes", self.cfg())

    def test_removing_a_contact_drops_their_mode(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "silent", "t")
        self.svc.remove_person(self.pid_of(SITE), "t")
        self.assertNotIn("reply_modes", self.cfg())


class GuardedUndoTests(TempConfig):
    def test_undo_that_turns_codes_back_on_needs_the_word(self):
        self.svc.set_setting("codes.enabled", True, "CODES", "t")
        self.svc.set_setting("codes.enabled", False, None, "t")
        self.assertEqual(self.svc.undo_info()["needs"], ["CODES"])
        with self.assertRaises(ConfigError):
            self.svc.undo("t")
        with self.assertRaises(ConfigError):
            self.svc.undo("t", "nope")
        self.assertFalse(self.cfg()["codes"]["enabled"])
        self.svc.undo("t", "CODES")
        self.assertTrue(self.cfg()["codes"]["enabled"])

    def test_undo_that_turns_real_sending_on_or_changes_an_approver_needs_words(self):
        self.svc.set_flags(True, False, "SEND", "t")
        self.svc.set_flags(False, True, None, "t")
        self.assertEqual(self.svc.undo_info()["needs"], ["SEND"])
        self.svc.undo("t", "SEND")
        self.svc.set_approver("cm", "+971500000099", "CHANGE", "t")
        self.assertEqual(self.svc.undo_info()["needs"], ["CHANGE"])
        with self.assertRaises(ConfigError):
            self.svc.undo("t")

    def test_an_ordinary_undo_needs_no_word(self):
        self.svc.set_setting("daily_cap", 12, None, "t")
        self.assertEqual(self.svc.undo_info()["needs"], [])
        self.svc.undo("t")

    def test_undo_keeps_edits_made_by_hand_since(self):
        self.svc.set_setting("daily_cap", 12, None, "t")
        cfg = self.cfg()
        cfg["hand_edit"] = {"keep": True}
        cfg["default_role"] = "viewer"
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.svc.undo("t")
        after = self.cfg()
        self.assertEqual(after["daily_cap"], 100)
        self.assertEqual(after["hand_edit"], {"keep": True})


class PollSessionTests(PanelCase):
    def test_a_poll_does_not_keep_an_idle_session_alive_but_a_normal_request_does(self):
        c = self.logged_in()
        self.clock.t += IDLE_S - 60
        self.assertEqual(c.req("GET", "/api/brain", headers={"X-Poll": "1"})[0], 200)
        self.clock.t += 120                                        # past the idle limit counted from the last REAL request
        self.assertEqual(c.req("GET", "/api/brain", headers={"X-Poll": "1"})[0], 401)

    def test_a_normal_request_refreshes_the_timer(self):
        c = self.logged_in()
        self.clock.t += IDLE_S - 60
        self.assertEqual(c.req("GET", "/api/meta")[0], 200)
        self.clock.t += 120
        self.assertEqual(c.req("GET", "/api/meta")[0], 200)

    def test_the_brain_page_sends_the_poll_header(self):
        self.logged_in()
        _, _, js = self.c.req("GET", "/static/app.js")
        self.assertIn(b'"X-Poll"', js)


class HeldViewTests(PanelCase):
    def test_people_view_shows_held_counts_only(self):
        (self.sessions / "reply_held.json").write_text(json.dumps({"***0004": {"count": 3, "last_ts": 1}}))
        rows = self.logged_in().get("people")[1]["people"]
        self.assertEqual([r["held"] for r in rows if r["role"] == "site"], [3])
        self.assertEqual([r["held"] for r in rows if r["role"] != "site"], [0, 0])


class RestartStatusTests(PanelCase):
    def test_stop_is_checked_before_start_and_result_is_read_back(self):
        (self.repo / "state").mkdir(exist_ok=True)
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": None, "pilot": None}))
        for n in ("start_all.ps1", "stop_all.ps1"):
            (self.repo / "scripts" / n).write_text("# stub")
        c = self.logged_in()
        self.assertIsNone(c.get("control")[1]["restart_result"])
        self.assertEqual(c.post("bot/restart", {"confirm": True})[0], 200)
        cmd = self.spawned[0][-1]
        self.assertLess(cmd.index("stop_all.ps1"), cmd.index("stop_failed"))
        self.assertLess(cmd.index("stop_failed"), cmd.index("start_all.ps1"))
        (self.repo / "state" / "panel_restart.json").write_text(json.dumps({"step": "started", "ok": True, "ts": "t"}))
        self.assertEqual(c.get("control")[1]["restart_result"]["step"], "started")


class EventLogLocationTests(unittest.TestCase):
    def test_a_git_worktree_or_bare_folder_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "wt"
            repo.mkdir()
            (repo / ".git").write_text("gitdir: elsewhere")           # a linked worktree has a .git FILE
            self.assertIsNone(EV.path_for({}, repo))

    def test_a_real_checkout_uses_the_state_folder_next_to_it(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "zevbot-rebuild"
            (repo / ".git").mkdir(parents=True)
            self.assertEqual(EV.path_for({}, repo), repo.parent / "zevbot-state" / "brain" / EV.FILE)

    def test_the_configs_panel_state_dir_wins(self):
        with tempfile.TemporaryDirectory() as d:
            st = Path(d) / "mystate" / "panel"
            self.assertEqual(EV.path_for({"panel": {"state_dir": str(st)}}, Path(d) / "wt"),
                             (Path(d) / "mystate" / "brain" / EV.FILE).resolve())


if __name__ == "__main__":
    unittest.main()
