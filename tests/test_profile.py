"""zevbot/profile.py: loading, typed read-only access, clear errors, config-driven choice. Synthetic temp profiles only.

This file keeps the real default (`demo`): it drops the demo default the test run sets (tests/__init__.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import profile as P

REPO = Path(__file__).resolve().parents[1]
OWNER_ID = P.owner_profile_id()                           # ZEVBOT_OWNER_PROFILE, else the config "profile" key
OWNER_DIR = P.find_profile_dir(OWNER_ID)                 # profiles/ or the private folder
needs_owner = unittest.skipUnless(OWNER_DIR, "the owner profile is not on this machine")

DATA = {
    "id": "demo",
    "bot": {"name_en": "DemoBot", "flag": True, "count": 3},
    "words": ["alpha", "beta"],
    "mixed": ["a", 1],
    "tag": "Δ ünï",
}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(P.DEFAULT_ENV, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.make("demo", DATA)
        self.addCleanup(P.reset)

    def make(self, name: str, data, raw: str | None = None) -> Path:
        d = self.root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "profile.json").write_text(raw if raw is not None else json.dumps(data), encoding="utf-8")
        return d

    def load(self, name="demo") -> P.Profile:
        return P.load_profile(name, profiles_dir=self.root)

    def test_typed_getters(self):
        p = self.load()
        self.assertEqual(p.get_str("bot.name_en"), "DemoBot")
        self.assertEqual(p.get_int("bot.count"), 3)
        self.assertIs(p.get_bool("bot.flag"), True)
        self.assertEqual(p.get_strs("words"), ("alpha", "beta"))
        self.assertEqual(p.get_str("tag"), "Δ ünï")
        self.assertEqual(p.get("bot")["name_en"], "DemoBot")
        self.assertTrue(p.has("bot.count"))
        self.assertFalse(p.has("bot.nope"))

    def test_missing_key_is_a_clear_error_but_default_is_allowed(self):
        p = self.load()
        with self.assertRaises(P.ProfileKeyError) as cm:
            p.get_str("bot.missing")
        self.assertIn("demo", str(cm.exception))
        self.assertIn("bot.missing", str(cm.exception))
        with self.assertRaises(KeyError):                    # ProfileKeyError is a KeyError too
            p.get("nope.deeper")
        self.assertEqual(p.get("nope", "dflt"), "dflt")
        self.assertIsNone(p.get("bot.missing", None))
        with self.assertRaises(P.ProfileKeyError):           # a path through a non-object
            p.get("tag.sub")

    def test_wrong_type_is_an_error(self):
        p = self.load()
        for call, path in ((p.get_str, "bot.count"), (p.get_int, "bot.name_en"), (p.get_int, "bot.flag"),
                           (p.get_bool, "bot.count"), (p.get_strs, "mixed"), (p.get_list, "bot"), (p.get_map, "words")):
            with self.assertRaises(P.ProfileKeyError, msg=path):
                call(path)

    def test_values_are_read_only(self):
        p = self.load()
        with self.assertRaises(TypeError):
            p.get("bot")["name_en"] = "x"
        self.assertIsInstance(p.get_list("words"), tuple)
        with self.assertRaises((TypeError, AttributeError)):
            p.get("bot").update({})

    def test_unknown_missing_file_and_bad_json(self):
        with self.assertRaises(P.ProfileError):
            self.load("absent")
        self.make("broken", None, raw="{not json")
        with self.assertRaises(P.ProfileError) as cm:
            self.load("broken")
        self.assertNotIn("not json", str(cm.exception))      # never echoes file content
        self.make("listy", None, raw="[1, 2]")
        with self.assertRaises(P.ProfileError):
            self.load("listy")

    def test_name_cannot_walk_out_and_path_form_works(self):
        d = self.make("viapath", {"id": "viapath"})
        self.assertEqual(P.load_profile(str(d)).get_str("id"), "viapath")        # absolute path
        with self.assertRaises(P.ProfileError):
            self.load("../demo")                                                   # not a name, resolved as a path: not found
        with self.assertRaises(P.ProfileError):
            P.load_profile("x\x00y/z", profiles_dir=self.root)

    def test_text_template_and_traversal(self):
        d = self.make("tpl", {"id": "tpl"})
        (d / "templates").mkdir()
        (d / "templates" / "hello.txt").write_text("Hi {name}\n", encoding="utf-8")
        (self.root / "secret.txt").write_text("no", encoding="utf-8")
        p = self.load("tpl")
        self.assertEqual(p.text("templates/hello.txt"), "Hi {name}\n")
        with self.assertRaises(P.ProfileError):
            p.text("templates/absent.txt")
        with self.assertRaises(P.ProfileError):
            p.text("../secret.txt")

    def test_config_key_picks_the_profile_and_default_is_demo(self):
        cfg = self.root / "config.json"
        self.assertEqual(P.configured_name(cfg), P.DEFAULT_PROFILE)                # no file: silent
        cfg.write_text(json.dumps({"other": 1}), encoding="utf-8")
        self.assertEqual(P.configured_name(cfg), P.DEFAULT_PROFILE)                 # key absent: silent
        cfg.write_text(json.dumps({"profile": " demo "}), encoding="utf-8")
        self.assertEqual(P.configured_name(cfg), "demo")

    def test_unusable_profile_key_warns_without_leaking_content(self):
        cfg = self.root / "config.json"
        for raw in ("{not json SECRET-TOKEN", json.dumps({"profile": 7}), json.dumps({"profile": "  "}),
                    json.dumps({"profile": ["SECRET-TOKEN"]})):
            cfg.write_text(raw, encoding="utf-8")
            with self.assertLogs("zevbot.profile", level="WARNING") as cm:
                self.assertEqual(P.configured_name(cfg), P.DEFAULT_PROFILE)
            self.assertNotIn("SECRET-TOKEN", " ".join(cm.output))
        with self.assertNoLogs("zevbot.profile", level="WARNING"):
            self.assertEqual(P.configured_name(self.root / "absent.json"), P.DEFAULT_PROFILE)

    def test_active_follows_the_selected_config_not_the_repo_one(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"profile": str(self.root / "demo")}), encoding="utf-8")
        P.reset()
        P.select_config(cfg)
        self.assertEqual(P.active().name, "demo")
        self.assertEqual(P.get_str("bot.name_en"), "DemoBot")
        self.assertIs(P.active(), P.active())                                        # cached

    @needs_owner
    def test_select_from_argv_reads_both_spellings_and_ignores_the_rest(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"profile": str(self.root / "demo")}), encoding="utf-8")
        for argv in (["--once", "--config", str(cfg)], [f"--config={cfg}"]):
            P.reset()
            P.select_from_argv(argv)
            self.assertEqual(P.active().name, "demo")
        P.reset()
        P.select_from_argv(["--once", "--config"])                                   # flag without a value: ignored
        P.select_from_argv([])
        self.assertEqual(P.active().name, P.configured_name())

    @needs_owner
    def test_profile_is_fixed_once_read(self):
        P.reset()
        a = P.active()
        with self.assertRaises(P.ProfileError):
            P.use(self.load())                                                       # replaced after a read
        P.use(a)                                                                     # the same object is fine
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"profile": str(self.root / "demo")}), encoding="utf-8")
        with self.assertRaises(P.ProfileError):
            P.select_config(cfg)                                                     # a config naming another profile
        P.select_config(self.root / "no-such-config.json")                          # names the default: fine
        self.assertIs(P.active(), a)

    @needs_owner
    def test_use_before_any_read_and_reset(self):
        P.reset()
        demo = self.load()
        P.use(demo)
        self.assertIs(P.active(), demo)
        self.assertEqual(P.get_str("bot.name_en"), "DemoBot")
        self.assertEqual(P.get_strs("words"), ("alpha", "beta"))
        P.reset()
        self.assertIsNot(P.active(), demo)

    @needs_owner
    def test_entry_point_selects_the_profile_before_core_modules_read_it(self):
        """python -m zevbot.agent --config X: the imports it triggers (responder, display, ...) see X's profile."""
        data = json.loads((OWNER_DIR / "profile.json").read_text(encoding="utf-8"))
        data["bot"]["name_en"] = "EntryBotMarker"
        prof = self.make("entry", data)
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"profile": str(prof)}), encoding="utf-8")
        code = "\n".join([
            "import sys, runpy",
            f"sys.argv = ['zevbot.agent', 'report', '--config', {str(cfg)!r}, '--dir', {str(self.root)!r}]",
            "try:",
            "    runpy.run_module('zevbot.agent', run_name='__main__')",
            "except SystemExit:",
            "    pass",
            "from zevbot import profile as P, responder",
            "print(P.active().name, 'EntryBotMarker' in str(responder._HEADS))",
        ])
        r = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.stdout.split()[-2:], ["entry", "True"], r.stdout[-300:] + r.stderr[-300:])

    def test_the_default_env_changes_only_the_unnamed_case(self):
        cfg = self.root / "config.json"
        os.environ[P.DEFAULT_ENV] = " demo "
        self.assertEqual(P.configured_name(cfg), "demo")                           # no file
        cfg.write_text(json.dumps({"profile": "other"}), encoding="utf-8")
        self.assertEqual(P.configured_name(cfg), "other")                          # a named profile wins
        self.assertEqual(P.load_profile().name, "demo")

    @needs_owner
    def test_shipped_profile_has_the_keys_the_core_reads(self):
        p = P.load_profile(OWNER_ID)
        for key in ("bot.name_en", "bot.name_ar", "project.team_intro", "project.agent_facts", "project.consultant_name",
                    "replies.out_of_scope_note_en", "replies.out_of_scope_note_ar", "examples.card_heading",
                    "examples.topic_word", "voice.hint"):
            self.assertTrue(p.get_str(key), key)
        for key in ("project.own_project_words", "mail.own_domains", "vault.skill_names"):
            self.assertTrue(p.get_strs(key), key)


if __name__ == "__main__":
    unittest.main()
