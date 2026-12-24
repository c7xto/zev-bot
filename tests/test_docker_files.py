"""The Docker packaging (Dockerfile, docker-compose.yml, docker/*): static checks only. No Docker is run here: the image
has to be built on a machine that has it (docs/DOCKER.md)."""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOCKERFILE = (REPO / "Dockerfile").read_text(encoding="utf-8")
COMPOSE = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
ENTRY = REPO / "docker" / "entrypoint.sh"

spec = importlib.util.spec_from_file_location("patch_bridge", REPO / "docker" / "patch_bridge.py")
PB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PB)


class TestDockerfile(unittest.TestCase):
    def test_every_base_image_is_pinned_to_a_version(self):
        froms = re.findall(r"^FROM\s+(\S+)", DOCKERFILE, re.M)
        self.assertEqual(len(froms), 2)
        for image in froms:
            tag = image.split(":", 1)[1] if ":" in image else ""
            self.assertRegex(tag, r"^\d+\.\d+\.\d+", image)
            self.assertNotIn("latest", tag)

    def test_runs_as_a_non_root_user_and_publishes_nothing(self):
        users = re.findall(r"^USER\s+(\S+)", DOCKERFILE, re.M)
        self.assertEqual(users, ["zevbot"])
        self.assertNotIn("EXPOSE", DOCKERFILE.replace("# No EXPOSE", ""))
        self.assertIn("useradd --uid 10001", DOCKERFILE)

    def test_the_bridge_is_built_patched_and_the_claude_cli_is_installed(self):
        self.assertIn("patch_bridge.py", DOCKERFILE)
        self.assertIn("sqlite_fts5", DOCKERFILE)
        self.assertIn("zevbot-bridge-patch-v2", DOCKERFILE)
        self.assertIn("@anthropic-ai/claude-code", DOCKERFILE)
        self.assertIn("TestLoggedOutMarker|TestZevbotDirectPath", DOCKERFILE)

    def test_the_patch_id_matches_the_start_scripts(self):
        self.assertIn("zevbot-bridge-patch-v2", (REPO / "scripts" / "start_all.sh").read_text(encoding="utf-8"))


class TestCompose(unittest.TestCase):
    def test_only_loopback_ports_are_published(self):
        ports = re.findall(r'^\s*-\s*"([^"]*:[^"]*)"\s*(?:#.*)?$', COMPOSE, re.M)
        self.assertTrue(ports)
        for p in ports:
            self.assertTrue(p.startswith("127.0.0.1:"), p)
        self.assertNotIn("0.0.0.0", COMPOSE.split("ports:")[1].split("volumes:")[0])
        self.assertNotIn("network_mode", COMPOSE)
        self.assertNotIn("privileged", COMPOSE)

    def test_volumes_hold_config_session_state_and_the_claude_login(self):
        for target in ("/app/config", "/app/zevbot/bridge_data", "/app/zevbot-state", "/home/zevbot"):
            self.assertIn(target, COMPOSE)

    def test_defaults_are_off(self):
        self.assertIn("ZEVBOT_PANEL:-0", COMPOSE)
        self.assertIn("ZEVBOT_KILL:-0", COMPOSE)
        self.assertNotRegex(COMPOSE, r"ZEVBOT_IMAP_PASSWORD:\s*\"[^$\"]+\"")        # no password value in the file


class TestEntrypoint(unittest.TestCase):
    def test_uses_lf_line_endings_and_parses(self):
        data = ENTRY.read_bytes()
        self.assertNotIn(b"\r", data)
        bash = shutil.which("bash")
        if bash:
            r = subprocess.run([bash, "-n", str(ENTRY)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_gitattributes_keeps_lf_for_shell_files(self):
        text = (REPO / ".gitattributes").read_text(encoding="utf-8")
        for rule in ("*.sh text eol=lf", "Dockerfile text eol=lf", "docker/* text eol=lf"):
            self.assertIn(rule, text)


class TestPatchTable(unittest.TestCase):
    ps1 = (REPO / "scripts" / "build_bridge_patched.ps1").read_text(encoding="utf-8")

    def test_the_table_and_version_come_from_the_powershell_script(self):
        version, table = PB.read_ps1(self.ps1)
        self.assertRegex(version, r"^v\d+\.\d+\.\d+-\d{14}-[0-9a-f]{12}$")
        self.assertEqual(len(table), len(re.findall(r"^\s*'[^']*'\s*=\s*'[^']*'\s*$", self.ps1, re.M)))
        self.assertGreaterEqual(len(table), 13)

    def test_every_target_must_occur_exactly_once(self):
        _, table = PB.read_ps1(self.ps1)
        code = "\n".join(table)                                   # each target once (keys never contain each other)
        out = PB.apply_patches(code, table)
        self.assertNotEqual(out, code)
        with self.assertRaises(SystemExit):
            PB.apply_patches(code + "\n" + next(iter(table)), table)     # one target twice
        with self.assertRaises(SystemExit):
            PB.apply_patches("package main", table)                      # targets missing

    def test_the_required_patch_files_exist(self):
        for f in PB.REQUIRED:
            hits = list((REPO / "scripts" / "bridge_patch").rglob(f))
            self.assertEqual(len(hits), 1, f)


if __name__ == "__main__":
    unittest.main()
