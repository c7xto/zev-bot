"""The message catalogue mechanism (zevbot/messages.py), on a throw-away default file and profile folder."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import messages as M
from zevbot import profile as P

DEFAULTS = {"t.hello": {"en": "Hello {name}.", "ar": "مرحبا {name}."},
            "t.only_en": {"en": "{count:g} items"},
            "t.words": {"en": ["go", "start now"]}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "default.json").write_text(json.dumps(DEFAULTS, ensure_ascii=False), encoding="utf-8")
        self.addCleanup(P.reset)
        self.addCleanup(M.reset)
        self.patch(mock.patch.object(M, "DEFAULT_FILE", self.root / "default.json"))
        self.use_profile()

    def patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    def use_profile(self, content=None):
        folder = self.root / "profile"
        folder.mkdir(exist_ok=True)
        if content is not None:
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            (folder / M.PROFILE_FILE).write_text(text, encoding="utf-8")
        P.reset()
        M.reset()
        P.use(P.Profile("t", folder, {}))

    def lenient(self):
        self.patch(mock.patch.dict(os.environ, {M.STRICT_ENV: ""}))


class Defaults(Base):
    def test_tests_run_strict(self):
        self.assertEqual(os.environ.get(M.STRICT_ENV), "1")

    def test_a_profile_without_the_file_reads_the_defaults(self):
        self.assertEqual(M.msg("t.hello", name="Sam"), "Hello Sam.")
        self.assertEqual(M.msg("t.hello", "ar", name="Sam"), "مرحبا Sam.")
        self.assertEqual(M.msg("t.only_en", "ar", count=2.0), "2 items")          # no Arabic: English
        self.assertEqual(M.msg("t.hello", "fr", name="Sam"), "Hello Sam.")
        self.assertEqual(M.words("t.words"), ("go", "start now"))

    def test_mistakes_raise_in_strict_mode(self):
        with self.assertRaises(M.MessageError):
            M.msg("t.nothing")
        with self.assertRaises(M.MessageError):
            M.msg("t.hello")
        with self.assertRaises(M.MessageError):
            M.words("t.nothing")

    def test_mistakes_never_crash_the_bot(self):
        self.lenient()
        with self.assertLogs("zevbot.messages", "WARNING"):
            self.assertEqual(M.msg("t.nothing"), "t.nothing")
            self.assertEqual(M.msg("t.hello"), "Hello {name}.")
            self.assertEqual(M.words("t.nothing"), ())


class Overrides(Base):
    BAD = ({"t.nothing": {"en": "x"}}, {"t.hello": "x"}, {"t.hello": {"fr": "x"}}, {"t.hello": {"en": "{other}"}},
           {"t.hello": {"en": "{name.__class__}"}}, {"t.hello": {"en": "{0}"}}, {"t.hello": {"en": "{name"}},
           {"t.hello": {"en": ["a"]}}, {"t.words": {"en": []}}, {"t.words": {"en": [""]}}, {"t.words": {"en": "go"}},
           "{not json", "[]")

    def test_one_language_is_overridden_the_rest_stays(self):
        self.use_profile({"_comment": "x", "t.hello": {"en": "Hi {name}!"}, "t.words": {"ar": ["ابدأ"]}})
        self.assertEqual(M.msg("t.hello", name="Sam"), "Hi Sam!")
        self.assertEqual(M.msg("t.hello", "ar", name="Sam"), "مرحبا Sam.")
        self.assertEqual(M.words("t.words"), ("go", "start now", "ابدأ"))
        self.assertEqual(M.words("t.words", "ar"), ("ابدأ",))

    def test_an_english_override_is_used_for_arabic_when_there_is_no_arabic_default(self):
        self.use_profile({"t.only_en": {"en": "{count:g} things"}})
        self.assertEqual(M.msg("t.only_en", "ar", count=3.0), "3 things")

    def test_a_wording_may_leave_a_field_out(self):
        self.use_profile({"t.hello": {"en": "Hello."}})
        self.assertEqual(M.msg("t.hello", name="Sam"), "Hello.")

    def test_a_bad_file_raises_in_strict_mode(self):
        for content in self.BAD:
            self.use_profile(content)
            with self.assertRaises(M.MessageError, msg=repr(content)):
                M.overrides()

    def test_a_bad_file_falls_back_to_the_defaults(self):
        self.lenient()
        for content in self.BAD:
            self.use_profile(content)
            with self.assertLogs("zevbot.messages", "WARNING"):
                self.assertEqual(M.msg("t.hello", name="Sam"), "Hello Sam.", repr(content))
            self.assertEqual(M.words("t.words"), ("go", "start now"), repr(content))

    def test_a_value_that_cannot_be_formatted_falls_back(self):
        self.lenient()
        self.use_profile({"t.only_en": {"en": "{count:d} things"}})
        with self.assertLogs("zevbot.messages", "WARNING"):
            self.assertEqual(M.msg("t.only_en", count=2.5), "2.5 items")


PROBE = """
import datetime as dt, json, sys
from zevbot import profile as P
P.select_config(sys.argv[1])
from zevbot.closeouts import commands as C
from zevbot.hse import noise_desk as ND
item = {"kind": "SOR", "ref": "R-1", "due_at": "2026-11-13T09:30:00+04:00"}
today = dt.date(2026, 11, 16)
out = {"added": [C.added_text(item, lg) for lg in ("en", "ar")],
       "ncr": [C.added_text(dict(item, kind="NCR"), lg) for lg in ("en", "ar")],
       "closed": C.closed_text(item, "en"),
       "parse": [repr(ND.parse_command(t, today, 9)) for t in ("sound night", "noise night", "sound day today")]}
print(json.dumps(out))
"""


class AnotherProfile(unittest.TestCase):
    """A company's own profile: wording and command words from its messages.json, deadlines from its closeouts hours."""

    def run_probe(self, sor_hours, ncr_hours):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "other"
            shutil.copytree(repo / "profiles" / "demo", folder)
            prof = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
            prof["closeouts"] = {"sor_hours": sor_hours, "ncr_hours": ncr_hours}
            (folder / "profile.json").write_text(json.dumps(prof, ensure_ascii=False), encoding="utf-8")
            (folder / M.PROFILE_FILE).write_text(json.dumps(
                {"closeout.closed": {"en": "Done: {ref}"}, "noise.words.noise": {"en": ["sound"]}}), encoding="utf-8")
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"profile": str(folder)}), encoding="utf-8")
            r = subprocess.run([sys.executable, "-X", "utf8", "-c", PROBE, str(cfg)], cwd=repo, capture_output=True,
                               text=True, timeout=120, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        return json.loads(r.stdout)

    def test_wording_command_words_and_hours(self):
        out = self.run_probe(120, 24)
        self.assertEqual(out["closed"], "Done: R-1")
        self.assertIn("(5 working days). It becomes an NCR", out["added"][0])
        self.assertIn("(5 أيام عمل).", out["added"][1])
        self.assertIn("(24 h).", out["ncr"][0])
        self.assertIn("(24 ساعة).", out["ncr"][1])
        self.assertEqual(out["parse"][1], "None")
        self.assertTrue(out["parse"][0].startswith("('night'"), out["parse"])
        self.assertTrue(out["parse"][2].startswith("('day'"), out["parse"])

    def test_arabic_forms_and_a_sor_that_is_not_whole_days(self):
        out = self.run_probe(48, 2)
        self.assertIn("(2 working days)", out["added"][0])
        self.assertIn("(يومي عمل)", out["added"][1])
        self.assertIn("(ساعتين)", out["ncr"][1])
        out = self.run_probe(36, 6)
        self.assertIn("(36 h)", out["added"][0])
        self.assertIn("(6 ساعات)", out["ncr"][1])


class Shipped(unittest.TestCase):
    """The built-in catalogue itself."""

    def test_every_entry_is_well_formed(self):
        data = json.loads(Path(M.__file__).with_name("messages_default.json").read_text(encoding="utf-8"))
        for key, entry in data.items():
            if key.startswith('_'):
                continue
            self.assertIn("en", entry, key)
            self.assertLessEqual(set(entry), set(M.LANGS), key)
            if isinstance(entry["en"], list):
                self.assertTrue(all(M._is_words(v) for v in entry.values()), key)
            else:
                english = M._fields_of(entry["en"])
                for lang, text in entry.items():
                    self.assertLessEqual(M._fields_of(text), english, f"{key} ({lang})")

    def test_the_shipped_profile_files_are_valid(self):
        for f in (Path(__file__).resolve().parents[1] / "profiles").glob("*/" + M.PROFILE_FILE):
            self.assertEqual(M.check(json.loads(f.read_text(encoding="utf-8-sig")))[1], [], f.parent.name)


if __name__ == "__main__":
    unittest.main()
