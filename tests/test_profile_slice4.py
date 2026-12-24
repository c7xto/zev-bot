"""P1 slice 4: the three small follow-ups of the slice 3 review, plus the renamed config env var.

(a) profile.child_env() hands a child an absolute path; (b) responder.child_env() drops an inherited config path;
(c) a config merely looked up by find_config() (no --config) is not handed to children, so the MCP config stays
byte-identical.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import profile as P


class ChildEnv(unittest.TestCase):
    def tearDown(self):
        P.reset()

    def test_a_relative_config_becomes_an_absolute_path_for_the_child(self):
        P.reset()
        P.select_config("rel/config.json")
        env = P.child_env()
        self.assertEqual(env, {P.CONFIG_ENV: str(Path("rel/config.json").resolve())})
        self.assertTrue(Path(env[P.CONFIG_ENV]).is_absolute())
        self.assertEqual(P.config_path(), Path("rel/config.json"))        # this process keeps what it was given

    def test_a_config_from_the_parents_env_is_handed_on(self):
        P.reset()
        P.select_from_env({P.CONFIG_ENV: "x/config.json"})
        self.assertEqual(P.child_env(), {P.CONFIG_ENV: str(Path("x/config.json").resolve())})


class LookedUpConfigIsNotInherited(unittest.TestCase):
    """find_config() sets the process-wide config path as a side effect (documented in zevbot/brain/paths.py). Only an
    explicit --config goes on to children; a looked-up one must not change the MCP config."""

    def tearDown(self):
        P.reset()

    def test_a_followed_config_is_used_here_but_not_passed_on(self):
        from zevbot.brain import paths
        with tempfile.TemporaryDirectory() as t:
            cfg = Path(t) / "config.json"
            cfg.write_text("{}", encoding="utf-8")
            P.reset()
            paths._follow_profile(cfg)                                   # what find_config() does without --config
            self.assertEqual(P.config_path(), cfg)
            self.assertEqual(P.child_env(), {})

    def test_an_explicit_config_is_passed_on_and_a_later_lookup_does_not_downgrade_it(self):
        from zevbot.brain import paths
        with tempfile.TemporaryDirectory() as t:
            cfg = Path(t) / "config.json"
            cfg.write_text("{}", encoding="utf-8")
            P.reset()
            self.assertEqual(paths.find_config(str(cfg)), {})            # --config given
            self.assertEqual(P.child_env(), {P.CONFIG_ENV: str(cfg.resolve())})
            paths._follow_profile(cfg)                                   # the same file looked up again
            self.assertEqual(P.child_env(), {P.CONFIG_ENV: str(cfg.resolve())})

    def test_the_mcp_config_is_byte_identical_after_a_lookup(self):
        from zevbot import responder
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            cfg = tmp / "config.json"
            cfg.write_text("{}", encoding="utf-8")
            P.reset()
            before = responder.write_mcp_config(tmp / "a" / "m.json").read_bytes()
            from zevbot.brain import paths
            paths._follow_profile(cfg)
            after = responder.write_mcp_config(tmp / "b" / "m.json").read_bytes()
            self.assertEqual(before, after)
            self.assertNotIn(b"ZEVBOT_CONFIG", after)


class ResponderChildEnv(unittest.TestCase):
    def tearDown(self):
        P.reset()

    def test_an_inherited_config_path_is_dropped_under_both_names(self):
        from zevbot import responder
        P.reset()
        with mock.patch.dict(os.environ, {"ZEVBOT_CONFIG": "inherited.json", "ZEVBOT_CONFIG": "inherited-old.json"}):
            env = responder.child_env()
        self.assertNotIn("ZEVBOT_CONFIG", env)
        self.assertNotIn("ZEVBOT_CONFIG", env)

    def test_other_variables_survive(self):
        from zevbot import responder
        with mock.patch.dict(os.environ, {"ZEVBOT_PROBE_KEEP": "1", "ZEVBOT_CONFIG": "x.json"}):
            env = responder.child_env()
        self.assertEqual(env.get("ZEVBOT_PROBE_KEEP"), "1")


if __name__ == "__main__":
    unittest.main()
