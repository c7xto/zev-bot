"""Panel config service: validation, phone normalisation, consistency, backups, masked audit. Offline,
synthetic ids only (9715000000xx), temp folders only."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.panel.configsvc import ConfigError, ConfigService, KEEP_BACKUPS, normalize_phone, scrub

OWNER_A = "971500000001@s.whatsapp.net"
OWNER_B = "971500000002@s.whatsapp.net"
SITE = "971500000004@s.whatsapp.net"
FULL_DIGITS = ("971500000001", "971500000002", "971500000004", "971500000077")


def synthetic_config() -> dict:
    return {
        "bot_account_jid": "971500000000@s.whatsapp.net",
        "owner_jid": OWNER_A,
        "allowed_senders": [OWNER_A, OWNER_B, SITE],
        "allowed_recipients": [OWNER_A, OWNER_B, SITE],
        "roles": {"_note": "keep me", OWNER_A: "owner", OWNER_B: "owner", SITE: "site",
                  "000000000000-0000000000@g.us": "group_readonly"},
        "people": {OWNER_A: {"first_name": "OwnerOne", "language": "English"},
                   OWNER_B: {"first_name": "OwnerTwo", "language": "English"},
                   SITE: {"first_name": "Store", "language": "Arabic"}},
        "default_role": "viewer", "SEND_ENABLED": False, "DRY_RUN": True,
        "rate_limit": {"max": 5, "window_s": 60}, "daily_cap": 100,
        "bridge": {"host": "127.0.0.1", "port": 1},
        "approvals": {"enabled": False, "mode": "test", "cm_jid": OWNER_A, "re_jid": OWNER_B,
                      "timers": {"remind_after_h": 2, "owners_after_h": 6, "expire_after_h": 24}},
    }


class TempConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panelcfg-"))
        self.cfg_path = self.tmp / "config.local.json"
        self.cfg_path.write_text(json.dumps(synthetic_config()), encoding="utf-8")
        self.state = self.tmp / "state"
        self.svc = ConfigService(self.cfg_path, self.state)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self) -> dict:
        return json.loads(self.cfg_path.read_text(encoding="utf-8"))

    def pid_of(self, jid):
        return self.svc.pid(jid)

    def assert_consistent(self, cfg):
        people = {k: v for k, v in cfg["people"].items()}
        for jid, role in cfg["roles"].items():
            if jid.startswith("_") or jid.endswith("@g.us"):
                continue
            self.assertIn(jid, people)
            enabled = not people[jid].get("disabled")
            self.assertEqual(jid in cfg["allowed_senders"], enabled, jid)
            self.assertEqual(jid in cfg["allowed_recipients"], enabled, jid)
        for jid in cfg["allowed_senders"] + cfg["allowed_recipients"]:
            self.assertIn(jid, cfg["roles"])

    def no_full_numbers(self, text: str):
        for d in FULL_DIGITS:
            self.assertNotIn(d, text)


class PhoneTests(unittest.TestCase):
    def test_uae_forms(self):
        for raw in ("+971 50 000 0077", "00971500000077", "971500000077", "050 000 0077", "50-000-0077",
                    "(050) 0000077", "971500000077@s.whatsapp.net"):
            self.assertEqual(normalize_phone(raw), "971500000077@s.whatsapp.net", raw)

    def test_foreign_needs_plus(self):
        self.assertEqual(normalize_phone("+44 7700 900123"), "447700900123@s.whatsapp.net")
        with self.assertRaises(ConfigError):
            normalize_phone("447700900123")

    def test_invalid(self):
        for raw in ("", "abc", "+971 4 000 0000", "+9715000", "12", "+1 2", "0500000077x", "50+1",
                    "+971500000077; drop", "<script>"):
            with self.assertRaises(ConfigError, msg=raw):
                normalize_phone(raw)

    def test_scrub(self):
        self.assertEqual(scrub("x 971500000077 y 12 z"), "x ***0077 y 12 z")


class PersonTests(TempConfig):
    def test_add_keeps_all_four_consistent(self):
        self.svc.add_person("Dina", "+971 50 000 0077", "dc", "English", "panel session t1")
        cfg = self.cfg()
        new = "971500000077@s.whatsapp.net"
        self.assertEqual(cfg["roles"][new], "dc")
        self.assertEqual(cfg["people"][new], {"first_name": "Dina", "language": "English"})
        self.assertIn(new, cfg["allowed_senders"])
        self.assertIn(new, cfg["allowed_recipients"])
        self.assertEqual(cfg["roles"]["_note"], "keep me")
        self.assert_consistent(cfg)

    def test_add_refuses_duplicates_bad_role_bad_phone(self):
        with self.assertRaises(ConfigError):
            self.svc.add_person("X", "+971500000004", "site", "English", "w")
        with self.assertRaises(ConfigError):
            self.svc.add_person("X", "+971500000077", "superuser", "English", "w")
        with self.assertRaises(ConfigError):
            self.svc.add_person("X", "+971500000077", "group_readonly", "English", "w")
        with self.assertRaises(ConfigError):
            self.svc.add_person("X", "12345", "site", "English", "w")
        with self.assertRaises(ConfigError):
            self.svc.add_person("X", "+971500000000", "site", "English", "w")   # the bot's own number
        self.assertEqual(self.cfg(), synthetic_config())
        self.assertFalse((self.state / "backups").exists())

    def test_edit_number_moves_everything(self):
        self.svc.edit_person(self.pid_of(SITE), "Store2", "0500000077", "director", "Arabic", "w")
        cfg = self.cfg()
        new = "971500000077@s.whatsapp.net"
        self.assertNotIn(SITE, cfg["roles"])
        self.assertNotIn(SITE, cfg["people"])
        self.assertEqual(cfg["roles"][new], "director")
        self.assertEqual(cfg["people"][new]["first_name"], "Store2")
        self.assert_consistent(cfg)

    def test_disable_and_enable(self):
        self.svc.set_disabled(self.pid_of(SITE), True, "w")
        cfg = self.cfg()
        self.assertTrue(cfg["people"][SITE]["disabled"])
        self.assertEqual(cfg["roles"][SITE], "site")
        self.assertNotIn(SITE, cfg["allowed_senders"])
        self.assertNotIn(SITE, cfg["allowed_recipients"])
        self.assert_consistent(cfg)
        self.assertIn(SITE, [p["masked"] and self.svc.jid_for(cfg, p["id"]) for p in self.svc.people()])
        self.svc.set_disabled(self.pid_of(SITE), False, "w")
        cfg = self.cfg()
        self.assertIn(SITE, cfg["allowed_senders"])
        self.assertNotIn("disabled", cfg["people"][SITE])
        self.assert_consistent(cfg)

    def test_remove(self):
        self.svc.remove_person(self.pid_of(SITE), "w")
        cfg = self.cfg()
        for k in ("roles", "people"):
            self.assertNotIn(SITE, cfg[k])
        for k in ("allowed_senders", "allowed_recipients"):
            self.assertNotIn(SITE, cfg[k])
        self.assert_consistent(cfg)

    def test_two_owners_and_last_owner_guard(self):
        self.svc.add_person("Third", "+971500000077", "owner", "English", "w")
        cfg = self.cfg()
        cfg["approvals"]["cm_jid"] = cfg["approvals"]["re_jid"] = ""
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.svc.remove_person(self.pid_of(OWNER_B), "w")
        self.svc.remove_person(self.pid_of("971500000077@s.whatsapp.net"), "w")
        with self.assertRaises(ConfigError):
            self.svc.remove_person(self.pid_of(OWNER_A), "w")
        with self.assertRaises(ConfigError):
            self.svc.set_disabled(self.pid_of(OWNER_A), True, "w")
        with self.assertRaises(ConfigError):
            self.svc.edit_person(self.pid_of(OWNER_A), "OwnerOne", "", "site", "English", "w")

    def test_approver_cannot_be_removed(self):
        with self.assertRaises(ConfigError):
            self.svc.remove_person(self.pid_of(OWNER_B), "w")

    def test_cm_and_re_in_one_person_can_change_number_but_not_be_demoted(self):
        cfg = self.cfg()
        cfg["approvals"].update(cm_jid=OWNER_B, re_jid=OWNER_B, approvers={
            w: {"name": "Boss", "first_name_ar": "x", "signature_file": f"sig_{w}.png", "jids": [OWNER_B]}
            for w in ("cm", "re")})
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        with self.assertRaises(ConfigError):                                  # demoting stays blocked
            self.svc.edit_person(self.pid_of(OWNER_B), "Boss", "+971500000077", "site", "English", "w")
        role = self.cfg()["roles"][OWNER_B]
        before = self.cfg()
        for confirm in (None, "change"):                                      # one wrong digit would give it all away
            with self.assertRaises(ConfigError):
                self.svc.edit_person(self.pid_of(OWNER_B), "Boss", "+971500000077", role, "English", "w", confirm)
        with self.assertRaises(ConfigError):                                  # never the bot's own number
            self.svc.edit_person(self.pid_of(OWNER_B), "Boss", "+971500000000", role, "English", "w", "CHANGE")
        self.assertEqual(self.cfg(), before)
        self.assertTrue([p for p in self.svc.people() if p["cm_and_re"]])
        self.svc.edit_person(self.pid_of(OWNER_B), "Boss", "+971500000077", role, "English", "w", "CHANGE")
        ap, new = self.cfg()["approvals"], "971500000077@s.whatsapp.net"
        self.assertEqual((ap["cm_jid"], ap["re_jid"]), (new, new))
        for w in ("cm", "re"):
            self.assertEqual(ap["approvers"][w], {"name": "Boss", "first_name_ar": "x",
                                                  "signature_file": f"sig_{w}.png", "jids": [new]})
        self.assert_consistent(self.cfg())

    def test_unknown_pid(self):
        with self.assertRaises(ConfigError):
            self.svc.remove_person("0" * 16, "w")


class WriteTests(TempConfig):
    def test_backup_and_atomic_and_prune(self):
        before = self.cfg_path.read_text(encoding="utf-8")
        self.svc.set_limits(6, 60, 100, "w")
        backups = sorted((self.state / "backups").glob("config-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), before)
        self.assertEqual(self.cfg()["rate_limit"]["max"], 6)
        self.assertEqual([p.name for p in self.tmp.glob(".tmp-*")], [])
        for i in range(KEEP_BACKUPS + 5):
            self.svc.set_limits(7 + i % 3, 60, 100, "w")
        self.assertEqual(len(list((self.state / "backups").glob("config-*.json"))), KEEP_BACKUPS)

    def test_invalid_write_leaves_file_untouched(self):
        cfg = self.cfg()
        cfg["roles"][SITE] = "god"
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        before = self.cfg_path.read_text(encoding="utf-8")
        with self.assertRaises(ConfigError):
            self.svc.set_limits(6, 60, 100, "w")
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), before)

    def test_limits_validated(self):
        for args in ((0, 60, 100), (5, 0, 100), (5, 60, 0), ("x", 60, 100), (True, 60, 100), (5.5, 60, 100)):
            with self.assertRaises(ConfigError, msg=args):
                self.svc.set_limits(*args, "w")

    def test_audit_masked(self):
        self.svc.add_person("Dina", "+971500000077", "dc", "English", "panel session ab")
        self.svc.edit_person(self.pid_of("971500000077@s.whatsapp.net"), "Dina", "+971500000078", "dc", "English", "w")
        self.svc.set_approver("cm", "+971500000004", "CHANGE", "w")
        self.svc.reveal(self.pid_of(SITE), "w")
        text = (self.state / "audit.jsonl").read_text(encoding="utf-8")
        self.no_full_numbers(text)
        self.assertNotIn("971500000078", text)
        self.assertIn("***0077", text)
        self.assertEqual(self.svc.audit.read()[0]["action"], "number revealed")

    def test_approvals_confirmations(self):
        with self.assertRaises(ConfigError):
            self.svc.set_approver("cm", "+971500000004", "change", "w")
        with self.assertRaises(ConfigError):
            self.svc.set_approvals_mode("live", "", "w")
        self.assertEqual(self.cfg()["approvals"]["mode"], "test")
        self.svc.set_approvals_mode("live", "LIVE", "w")
        self.assertEqual(self.cfg()["approvals"]["mode"], "live")
        self.svc.set_approvals_mode("test", "", "w")       # going back to test needs no word
        self.svc.set_approver("re", "+971500000004", "CHANGE", "w")
        self.assertEqual(self.cfg()["approvals"]["re_jid"], SITE)

    def test_sending_needs_confirmation(self):
        with self.assertRaises(ConfigError):
            self.svc.set_flags(True, True, "", "w")
        with self.assertRaises(ConfigError):
            self.svc.set_flags(False, False, "send", "w")
        self.svc.set_flags(True, False, "SEND", "w")
        cfg = self.cfg()
        self.assertIs(cfg["SEND_ENABLED"], True)
        self.assertIs(cfg["DRY_RUN"], False)
        self.svc.set_flags(False, True, "", "w")            # turning sending off needs no word
        self.assertIs(self.cfg()["SEND_ENABLED"], False)
        with self.assertRaises(ConfigError):
            self.svc.set_flags("yes", True, "SEND", "w")


if __name__ == "__main__":
    unittest.main()
