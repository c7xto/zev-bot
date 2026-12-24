"""Per-contact reply modes: pilot behaviour (silent / commands only / normal), the config service, the panel API.
Synthetic ids only."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from zevbot import replymodes as RM
from zevbot.panel.configsvc import ConfigError, card_label
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_panel_config import OWNER_A, SITE, TempConfig
from tests.zevbot.test_panel_server import PanelCase

CHAT = "can you tell me what time the site office opens tomorrow morning"


class PilotModeTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.auto_mode = False

    def set_mode(self, jid, mode):
        self.p.reply_modes.modes = {jid: mode} if mode != RM.NORMAL else {}

    def test_normal_is_unchanged(self):
        self.say(CHAT, who=SECOND)
        self.assertTrue(self.model.calls or self.transcript(SECOND), "a normal contact gets handled as before")

    def test_silent_contact_gets_zero_outbound_and_no_model_call(self):
        self.set_mode(SECOND, RM.SILENT)
        before = self.mark()
        for i, t in enumerate((CHAT, "/gp", "status", "OK", "hello")):
            res = self.say(t, who=SECOND, mid=f"S{i}")
            self.assertEqual(res["action"], "silent")
        self.settle()
        self.assertEqual(self.sends(before), [])
        self.assertEqual(self.model.calls, [])

    def test_silent_media_gets_no_reply(self):
        self.set_mode(SECOND, RM.SILENT)
        before = self.mark()
        self.photo(who=SECOND)
        self.assertEqual(self.sends(before), [])

    def test_silent_applies_to_one_contact_only(self):
        self.set_mode(SECOND, RM.SILENT)
        before = self.mark()
        self.say("/gp", who=OWNER)
        self.assertTrue(self.transcript(OWNER, before), "the owner is untouched")

    def test_commands_only_blocks_chat_but_answers_commands(self):
        self.set_mode(SECOND, RM.COMMANDS_ONLY)
        before = self.mark()
        res = self.say(CHAT, who=SECOND, mid="C1")
        self.assertEqual(res["action"], "silent")
        self.assertEqual(self.sends(before), [])
        self.assertEqual(self.model.calls, [])
        res = self.say("/gp", who=SECOND, mid="C2")                 # a command: handled as normal
        self.assertNotEqual(res["action"], "silent")
        self.assertTrue(self.transcript(SECOND, before))

    def test_commands_only_answers_approval_words_only_when_a_pass_is_pending(self):
        self.set_mode(SECOND, RM.COMMANDS_ONLY)
        self.p._approval_pending = lambda s: True
        for i, t in enumerate(("STATUS", "OK", "no 12")):
            self.assertNotEqual(self.say(t, who=SECOND, mid=f"A{i}").get("action"), "silent", t)
        self.p._approval_pending = lambda s: False
        for i, t in enumerate(("OK", "yes")):
            self.assertEqual(self.say(t, who=SECOND, mid=f"B{i}").get("action"), "silent", t)

    def test_commands_only_keeps_an_open_gate_pass_mode_flowing(self):
        self.say("/gp", who=SECOND, mid="G0")                        # mode opened while normal
        self.set_mode(SECOND, RM.COMMANDS_ONLY)
        res = self.say("ABC 12345 sand 2 trips", who=SECOND, mid="G1")
        self.assertNotEqual(res["action"], "silent")

    def test_commands_only_sign_order_from_owner_passes(self):
        from zevbot.approvals import adminsign as AS
        order = "sign as CM"
        if AS.parse(order) is None:
            self.skipTest("no sign phrase recognised by this build")
        self.set_mode(OWNER, RM.COMMANDS_ONLY)
        res = self.say(order, who=OWNER, mid="SG1")
        self.assertNotEqual(res.get("action"), "silent")

    def test_commands_only_media_without_open_mode_is_silent(self):
        self.set_mode(SECOND, RM.COMMANDS_ONLY)
        before = self.mark()
        self.photo(who=SECOND)
        self.assertEqual(self.sends(before), [])

    def test_log_line_has_no_text_or_full_number(self):
        lines = []
        self.p.log = lines.append
        self.set_mode(SECOND, RM.SILENT)
        self.say(CHAT, who=SECOND, mid="L1")
        joined = " ".join(lines)
        self.assertIn("reply mode silent", joined)
        self.assertNotIn("site office", joined)
        self.assertNotIn(SECOND.split("@")[0], joined)


class ReplyModesFileTests(unittest.TestCase):
    def test_parse_ignores_bad_values_and_normal(self):
        cfg = {"reply_modes": {OWNER: "silent", SECOND: "normal", "x@s.whatsapp.net": "bogus", "_note": "silent"}}
        self.assertEqual(RM.parse(cfg), {OWNER: "silent"})
        self.assertEqual(RM.parse({}), {})
        self.assertEqual(RM.parse({"reply_modes": []}), {})

    def test_live_reload_when_the_file_changes_and_keeps_last_good_on_damage(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"reply_modes": {OWNER: "silent"}}))
            rm = RM.ReplyModes({}, p)
            self.assertEqual(rm.mode(OWNER), "silent")
            time.sleep(0.02)
            p.write_text(json.dumps({"reply_modes": {OWNER: "commands_only"}}))
            self.assertEqual(rm.mode(OWNER), "commands_only")
            time.sleep(0.02)
            p.write_text("{broken")
            self.assertEqual(rm.mode(OWNER), "commands_only")
            self.assertEqual(rm.mode(SECOND), "normal")
            self.assertEqual(rm.mode(None), "normal")


class ConfigServiceTests(TempConfig):
    def test_set_mode_persists_audits_masked_and_reverts(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "silent", "tester")
        self.assertEqual(self.cfg()["reply_modes"], {SITE: "silent"})
        self.svc.set_reply_mode(self.pid_of(SITE), "commands_only", "tester")
        self.assertEqual(self.cfg()["reply_modes"], {SITE: "commands_only"})
        self.svc.set_reply_mode(self.pid_of(SITE), "normal", "tester")
        self.assertNotIn("reply_modes", self.cfg())
        entries = [e for e in self.svc.audit.read() if e["action"] == "reply mode changed"]
        self.assertEqual(len(entries), 3)
        blob = json.dumps(entries)
        self.assertNotIn("9715000000", blob)
        self.assertIn("silent", blob)

    def test_a_backup_is_taken_before_each_change(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "silent", "tester")
        self.assertEqual(len(list(self.svc.backups.glob("config-*.json"))), 1)

    def test_bad_mode_and_unknown_person_refused(self):
        with self.assertRaises(ConfigError):
            self.svc.set_reply_mode(self.pid_of(SITE), "mute", "t")
        with self.assertRaises(ConfigError):
            self.svc.set_reply_mode("nobody", "silent", "t")

    def test_approver_contacts_cannot_be_silenced(self):
        with self.assertRaises(ConfigError):             # OWNER_A is set as CM in the synthetic approvals section
            self.svc.set_reply_mode(self.pid_of(OWNER_A), "silent", "t")
        self.svc.set_reply_mode(self.pid_of(OWNER_A), "normal", "t")   # putting back to normal is always fine

    def test_people_view_shows_card_not_number(self):
        self.svc.set_reply_mode(self.pid_of(SITE), "commands_only", "t")
        row = [p for p in self.svc.people() if p["role"] == "site"][0]
        self.assertEqual(row["reply_mode"], "commands_only")
        self.assertEqual(row["card"], card_label("Store", SITE))
        self.assertTrue(row["card"].endswith("004"))
        self.assertNotIn("9715000000", row["card"])

    def test_card_label_initials_and_last_three(self):
        self.assertTrue(card_label("Test Person", "971500000123@s.whatsapp.net").startswith("TP"))
        self.assertTrue(card_label("Test Person", "971500000123@s.whatsapp.net").endswith("123"))
        self.assertTrue(card_label("", "971500000123@s.whatsapp.net").startswith("?"))

    def test_bad_reply_modes_in_the_file_fail_validation(self):
        from zevbot.panel.configsvc import validate
        for bad in ([], {"123@s.whatsapp.net": "silent"}, {SITE: "mute"}):
            cfg = self.cfg()
            cfg["reply_modes"] = bad
            with self.assertRaises(ConfigError):
                validate(cfg)


class PanelApiTests(PanelCase):
    def test_requires_login_and_csrf_and_roundtrips(self):
        st, _ = self.c.post("person/reply_mode", {"id": "x", "mode": "silent"}, csrf=False)
        self.assertEqual(st, 401)
        c = self.logged_in()
        people = c.get("people")[1]["people"]
        pid = [p for p in people if p["role"] == "site"][0]["id"]
        st, _ = c.post("person/reply_mode", {"id": pid, "mode": "silent"}, csrf=False)
        self.assertEqual(st, 403)
        st, _ = c.post("person/reply_mode", {"id": pid, "mode": "silent"})
        self.assertEqual(st, 200)
        _, data = c.get("people")
        self.assertIn("silent", [p["reply_mode"] for p in data["people"]])
        self.assertEqual(data["reply_modes"], list(RM.MODES))
        self.assertNotIn("9715000000", json.dumps(data))
        st, _ = c.post("person/reply_mode", {"id": pid, "mode": "mute"})
        self.assertEqual(st, 400)


if __name__ == "__main__":
    unittest.main()
