"""The setup wizard (zevbot/setup.py): config from answers, never overwrites, backup with --force, no password in the file,
checks only report. Input and the environment checks are mocked: nothing is installed, logged in or started."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from zevbot import chatmode
from zevbot import setup as S
from zevbot.config import merge

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "config.example.json"
NUM1, NUM2, BOT = "15550001111", "15550002222", "15550003333"
SECRET = "s3cret-app-password-xyz"


def fake_runner(login=True, method="claude.ai"):
    def run(argv, timeout=20):
        if "--version" in argv:
            return 0, "9.9.9 (Claude Code)"
        return 0, json.dumps({"loggedIn": login, "authMethod": method, "apiProvider": "firstParty"})
    return run


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.target = self.dir / "config.local.json"
        self.lines: list[str] = []

    def run_wizard(self, argv, answers=None, **kw):
        it = iter(answers or [])
        argv = ["--config", str(self.target), "--example", str(EXAMPLE), *argv]
        return S.main(argv, input_fn=lambda _p: next(it), out=self.lines.append, check_runner=fake_runner(),
                      which=lambda n: "/usr/bin/claude", port_probe=lambda p: True, **kw)

    def cfg(self):
        return json.loads(self.target.read_text(encoding="utf-8"))


class TestParsing(unittest.TestCase):
    def test_numbers(self):
        for raw in ("+1 555-000-1111", "15550001111", "(1) 555 000 1111", f"{NUM1}@s.whatsapp.net"):
            self.assertEqual(S.parse_number(raw), NUM1 + "@s.whatsapp.net")
        for bad in ("", "abc", "123", "1" * 16, "1555000111x", None):
            with self.assertRaises(S.SetupError):
                S.parse_number(bad)

    def test_role_suffix(self):
        self.assertEqual(S.parse_allowed(NUM1 + ":Director"), (NUM1 + "@s.whatsapp.net", "director"))
        self.assertEqual(S.parse_allowed(NUM1)[1], "")
        with self.assertRaises(S.SetupError):
            S.parse_allowed(NUM1 + ":approver")

    def test_folders(self):
        self.assertEqual(S.parse_folders(" INBOX , Sent "), ["INBOX", "Sent"])
        self.assertEqual(S.parse_folders(""), ["INBOX"])


class TestNonInteractive(Base):
    def test_yes_with_defaults_is_the_general_chatbot_with_everything_off(self):
        self.assertEqual(self.run_wizard(["--yes", "--number", NUM1]), 0)
        c = self.cfg()
        self.assertTrue(chatmode.is_general(c))
        self.assertEqual(c["allowed_senders"], [NUM1 + "@s.whatsapp.net"])
        self.assertEqual(c["allowed_recipients"], c["allowed_senders"])
        self.assertEqual(c["owner_jid"], c["allowed_senders"][0])
        self.assertEqual(c["roles"][NUM1 + "@s.whatsapp.net"], "owner")
        self.assertEqual(c["bot_account_jid"], "")
        self.assertIs(c["SEND_ENABLED"], False)
        self.assertIs(c["DRY_RUN"], True)
        for path in ("gatepass.enabled", "approvals.enabled", "file_index.enabled", "mail_files.enabled", "hse.noise.enabled",
                     "voice.enabled", "media.enabled", "dc.corrections.enabled"):
            cur = c
            for part in path.split("."):
                cur = cur[part]
            self.assertIs(cur, False, path)
        self.assertNotIn("0000000000", self.target.read_text(encoding="utf-8").split('"roles"')[1].split('"people"')[0])

    def test_the_written_config_loads_through_the_real_loader(self):
        self.run_wizard(["--yes", "--number", NUM1, "--number", NUM2 + ":director", "--bot-number", "+" + BOT])
        c = merge(self.cfg())
        self.assertEqual(len(c["allowed_senders"]), 2)
        self.assertEqual(c["roles"][NUM2 + "@s.whatsapp.net"], "director")
        self.assertEqual(c["bot_account_jid"], BOT + "@s.whatsapp.net")

    def test_modules_switch_to_project_mode_and_only_those_on(self):
        self.run_wizard(["--yes", "--number", NUM1, "--enable", "gatepass,hse"])
        c = self.cfg()
        self.assertFalse(chatmode.is_general(c))
        self.assertIs(c["gatepass"]["enabled"], True)
        self.assertIs(c["hse"]["noise"]["enabled"], True)
        self.assertIs(c["media"]["enabled"], True)
        self.assertIs(c["file_index"]["enabled"], False)
        self.assertIs(c["mail_files"]["enabled"], False)

    def test_unknown_module_and_general_with_modules_are_refused(self):
        self.assertEqual(self.run_wizard(["--yes", "--enable", "banana"]), 2)
        self.assertEqual(self.run_wizard(["--yes", "--mode", "general", "--enable", "mail"]), 2)
        self.assertEqual(self.run_wizard(["--yes", "--number", "12"]), 2)
        self.assertFalse(self.target.exists())

    def test_yes_without_numbers_writes_a_config_that_answers_nobody_and_warns(self):
        self.assertEqual(self.run_wizard(["--yes"]), 0)
        self.assertEqual(self.cfg()["allowed_senders"], [])
        self.assertTrue(any("answers nobody" in line for line in self.lines))

    def test_mail_block_has_the_imap_settings_and_never_a_password(self):
        os.environ[S.PASSWORD_ENV] = SECRET
        self.addCleanup(os.environ.pop, S.PASSWORD_ENV, None)
        self.run_wizard(["--yes", "--number", NUM1, "--enable", "mail", "--imap-host", "imap.example.com",
                         "--imap-user", "me@example.com", "--imap-folders", "INBOX,Archive"])
        text = self.target.read_text(encoding="utf-8")
        c = json.loads(text)
        self.assertEqual(c["mail"]["connector"], "imap")
        self.assertEqual(c["mail"]["imap"]["host"], "imap.example.com")
        self.assertEqual(c["mail"]["imap"]["username"], "me@example.com")
        self.assertEqual(c["mail"]["imap"]["folders"], ["INBOX", "Archive"])
        self.assertIs(c["mail_files"]["enabled"], True)
        self.assertNotIn(SECRET, text)
        self.assertNotIn('"password"', text)
        self.assertTrue(any(S.PASSWORD_ENV in line for line in self.lines), "the instruction is printed")
        self.assertFalse(any(SECRET in line for line in self.lines))

    def test_numbers_are_never_printed(self):
        self.run_wizard(["--yes", "--number", NUM1, "--bot-number", BOT])
        joined = "\n".join(self.lines)
        for n in (NUM1, BOT):
            self.assertNotIn(n, joined)


class TestNeverOverwrites(Base):
    def test_existing_file_is_refused_unchanged_and_nothing_is_asked(self):
        self.target.write_text('{"keep": 1}', encoding="utf-8")
        asked = []
        rc = S.main(["--config", str(self.target), "--example", str(EXAMPLE)], input_fn=lambda p: asked.append(p) or "",
                    out=self.lines.append)
        self.assertEqual(rc, 2)
        self.assertEqual(asked, [])
        self.assertEqual(self.target.read_text(encoding="utf-8"), '{"keep": 1}')
        self.assertEqual(self.run_wizard(["--yes", "--number", NUM1]), 2)
        self.assertEqual(self.target.read_text(encoding="utf-8"), '{"keep": 1}')
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.local.json"])

    def test_force_writes_a_backup_first_and_never_loses_the_old_file(self):
        self.target.write_text('{"keep": 1}', encoding="utf-8")
        self.assertEqual(self.run_wizard(["--yes", "--number", NUM1, "--force"]), 0)
        backups = [p for p in self.dir.iterdir() if ".bak-" in p.name]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"keep": 1}')
        self.assertIn("allowed_senders", self.cfg())
        self.assertEqual(self.run_wizard(["--yes", "--number", NUM2, "--force"]), 0)      # a second backup, not an overwrite
        self.assertEqual(len([p for p in self.dir.iterdir() if ".bak-" in p.name]), 2)

    def test_backup_names_do_not_collide_within_one_second(self):
        self.target.write_text("{}", encoding="utf-8")
        now = datetime(2026, 11, 29, 12, 0, 0)
        first = S.backup_path(self.target, now)
        first.write_text("x", encoding="utf-8")
        self.assertNotEqual(S.backup_path(self.target, now), first)

    def test_a_missing_example_writes_nothing(self):
        rc = S.main(["--yes", "--config", str(self.target), "--example", str(self.dir / "nope.json")], out=self.lines.append)
        self.assertEqual(rc, 3)
        self.assertFalse(self.target.exists())


class TestInteractive(Base):
    def test_general_chatbot_session(self):
        answers = ["not a number", NUM1, "", "", "", ""]      # bad entry, own number, no more, no bot number, default mode
        self.assertEqual(self.run_wizard([], answers), 0)
        c = self.cfg()
        self.assertEqual(c["allowed_senders"], [NUM1 + "@s.whatsapp.net"])
        self.assertTrue(chatmode.is_general(c))
        self.assertTrue(any("7 to 15 digits" in line for line in self.lines))

    def test_project_session_asks_every_module_and_defaults_to_no(self):
        # number, end of list, bot number, mode project, then one answer per module (gatepass + mail yes), then mail details
        order = list(S.MODULES)
        yes = {"gatepass", "mail"}
        answers = [NUM1, "", BOT, "project"] + ["y" if m in yes else "" for m in order] + ["imap.example.com", "me@example.com", "INBOX, Sent"]
        self.assertEqual(self.run_wizard([], answers), 0)
        c = self.cfg()
        self.assertFalse(chatmode.is_general(c))
        self.assertIs(c["gatepass"]["enabled"], True)
        self.assertIs(c["mail_files"]["enabled"], True)
        self.assertIs(c["hse"]["noise"]["enabled"], False)
        self.assertIs(c["voice"]["enabled"], False)
        self.assertEqual(c["mail"]["imap"]["folders"], ["INBOX", "Sent"])
        self.assertEqual(c["bot_account_jid"], BOT + "@s.whatsapp.net")

    def test_end_of_input_takes_the_defaults(self):
        def eof(_p):
            raise EOFError
        rc = S.main(["--config", str(self.target), "--example", str(EXAMPLE), "--no-checks"], input_fn=eof,
                    out=self.lines.append)
        self.assertEqual(rc, 0)                                  # no hang, no crash
        self.assertEqual(self.cfg()["allowed_senders"], [])
        self.assertTrue(chatmode.is_general(self.cfg()))


class TestChecks(unittest.TestCase):
    def names(self, checks):
        return {n: s for n, s, _ in checks}

    def test_everything_present(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "bin").mkdir()
            (Path(d) / "bin" / "whatsapp-bridge").write_bytes(b"\0" + S.PATCH_ID.encode() + b"\0")
            r = S.run_checks({"bridge": {"port": 8080}}, Path(d), runner=fake_runner(), which=lambda n: "claude",
                             port_probe=lambda p: True)
        self.assertEqual(self.names(r), {"python": "ok", "claude CLI": "ok", "claude login": "ok",
                                         "bridge program": "ok", "bridge port": "ok"})

    def test_problems_are_warnings_and_nothing_is_run_without_the_cli(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            r = S.run_checks({}, Path(d), runner=lambda *a: calls.append(a), which=lambda n: None, port_probe=lambda p: False,
                             py=(3, 8, 0))
        s = self.names(r)
        self.assertEqual((s["python"], s["claude CLI"], s["bridge program"], s["bridge port"]), ("fail", "warn", "warn", "warn"))
        self.assertEqual(calls, [])

    def test_not_logged_in_and_api_key_login_warn_and_never_log_in(self):
        seen = []

        def run(argv, timeout=20):
            seen.append(argv)
            return fake_runner(False)(argv, timeout)
        with tempfile.TemporaryDirectory() as d:
            r = S.run_checks({}, Path(d), runner=run, which=lambda n: "claude", port_probe=lambda p: True)
            self.assertEqual(self.names(r)["claude login"], "warn")
            r = S.run_checks({}, Path(d), runner=fake_runner(True, "apiKey"), which=lambda n: "claude", port_probe=lambda p: True)
            self.assertEqual(self.names(r)["claude login"], "warn")
        for argv in seen:
            self.assertNotIn("login", argv[1:2])           # only --version and auth status

    def test_a_bridge_without_the_patch_id_warns(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "bin").mkdir()
            (Path(d) / "bin" / "whatsapp-bridge").write_bytes(b"old build")
            r = S.run_checks({}, Path(d), runner=fake_runner(), which=lambda n: "claude", port_probe=lambda p: True)
        self.assertEqual(self.names(r)["bridge program"], "warn")


if __name__ == "__main__":
    unittest.main()
