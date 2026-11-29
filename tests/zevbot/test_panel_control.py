"""Control board: the settings table, validated writes, guarded switches, undo/redo, the panel API. Synthetic only."""
import json
import re
import unittest
from pathlib import Path

from zevbot.panel import settingsdef as SD
from zevbot.panel.configsvc import ConfigError
from tests.zevbot.test_panel_config import TempConfig
from tests.zevbot.test_panel_server import PanelCase

ZEVBOT = Path(__file__).resolve().parents[2] / "zevbot"
OTHER_BRANCH_KEYS = {"brain.vault.enabled"}          # read by the knowledge-vault branch, not in main yet


class TableTests(unittest.TestCase):
    def test_keys_unique_and_groups_known(self):
        keys = [s.key for s in SD.SETTINGS]
        self.assertEqual(len(keys), len(set(keys)))
        groups = {g[0] for g in SD.GROUPS}
        self.assertTrue(all(s.group in groups for s in SD.SETTINGS))

    def test_every_default_passes_its_own_validation(self):
        for s in SD.SETTINGS:
            if s.default is not None:
                self.assertEqual(SD.clean(s, s.default), s.default if s.kind != "float" else float(s.default), s.key)

    def test_every_setting_names_a_key_the_bot_actually_reads(self):
        code = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in ZEVBOT.rglob("*.py")
                         if "panel" not in p.parts)
        for s in SD.SETTINGS:
            if s.key in OTHER_BRANCH_KEYS:
                continue
            for part in s.key.split("."):
                self.assertRegex(code, r"""["']%s["']""" % re.escape(part), f"{s.key}: {part} is not read anywhere")

    def test_clean_rejects_wrong_types_ranges_and_nan(self):
        daily = SD.BY_KEY["daily_cap"]
        for bad in (True, "abc", None, [1], 0, 10001, 1.5, float("nan")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                SD.clean(daily, bad)
        self.assertEqual(SD.clean(daily, "250"), 250)
        with self.assertRaises(ValueError):
            SD.clean(SD.BY_KEY["media.enabled"], "yes")
        pacing = SD.BY_KEY["send_pacing_s"]
        self.assertEqual(SD.clean(pacing, [2, 6]), [2.0, 6.0])
        for bad in ([6, 2], [1], "1,2", [1, 2, 3], [-1, 5]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                SD.clean(pacing, bad)

    def test_only_turning_a_guarded_bool_on_needs_the_word(self):
        codes = SD.BY_KEY["codes.enabled"]
        self.assertTrue(SD.needs_guard(codes, False, True))
        self.assertTrue(SD.needs_guard(codes, None, True))
        self.assertFalse(SD.needs_guard(codes, True, False))
        self.assertFalse(SD.needs_guard(codes, True, True))
        self.assertFalse(SD.needs_guard(SD.BY_KEY["voice.enabled"], False, True))


class NewSettingTests(unittest.TestCase):
    def test_voice_defaults_in_the_table_match_the_bots_own_defaults(self):
        from zevbot import voice as VC
        for key, field in (("voice.min_confidence", "min_confidence"), ("voice.desk_min_confidence", "desk_min_confidence"),
                           ("voice.turbo_min_confidence", "turbo_min_confidence"),
                           ("voice.turbo_desk_min_confidence", "turbo_desk_min_confidence")):
            self.assertEqual(SD.BY_KEY[key].default, VC.DEFAULTS[field], key)
        self.assertEqual(SD.BY_KEY["voice.engine"].choices, VC.ENGINES)

    def test_choices_are_closed_lists(self):
        eng, model = SD.BY_KEY["voice.engine"], SD.BY_KEY["responder.model"]
        self.assertEqual(SD.clean(eng, "whisper-turbo"), "whisper-turbo")
        self.assertEqual(SD.clean(model, "opus"), "opus")
        for bad in ("claude-x", "", None, 3, ["opus"], "SONNET"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                SD.clean(model, bad)

    def test_every_new_key_exists_with_a_restart_note(self):
        for k in ("responder.model", "voice.engine", "voice.min_confidence", "voice.desk_min_confidence",
                  "voice.turbo_min_confidence", "voice.turbo_desk_min_confidence", "brain.vault.enabled",
                  "brain.vault.mask_freemail"):
            s = SD.BY_KEY[k]
            self.assertTrue(s.label and s.restart, k)
        self.assertIs(SD.BY_KEY["brain.vault.mask_freemail"].default, True)     # the vault masks unless told otherwise

    def test_confidences_are_bounded_0_to_1(self):
        s = SD.BY_KEY["voice.turbo_desk_min_confidence"]
        for bad in (-0.1, 1.1, "x", True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                SD.clean(s, bad)
        self.assertEqual(SD.clean(s, "0.7"), 0.7)


class ReviewFollowupTests(TempConfig):
    def test_turning_the_freemail_mask_off_needs_its_word_but_on_does_not(self):
        s = SD.BY_KEY["brain.vault.mask_freemail"]
        self.assertTrue(SD.needs_guard(s, None, False))          # unset = on by default, so off is the risky move
        self.assertTrue(SD.needs_guard(s, True, False))
        self.assertFalse(SD.needs_guard(s, False, True))
        self.assertFalse(SD.needs_guard(s, False, False))
        with self.assertRaises(ConfigError):
            self.svc.set_setting("brain.vault.mask_freemail", False, None, "t")
        with self.assertRaises(ConfigError):
            self.svc.set_setting("brain.vault.mask_freemail", False, "freemail", "t")
        self.svc.set_setting("brain.vault.mask_freemail", False, "FREEMAIL", "t")
        self.svc.set_setting("brain.vault.mask_freemail", True, None, "t")
        self.assertIn("next vault build", s.help)

    def test_undo_that_turns_the_mask_off_needs_the_word(self):
        self.svc.set_setting("brain.vault.mask_freemail", False, "FREEMAIL", "t")
        self.svc.set_setting("brain.vault.mask_freemail", True, None, "t")
        self.assertEqual(self.svc.undo_info()["needs"], ["FREEMAIL"])
        with self.assertRaises(ConfigError):
            self.svc.undo("t")
        self.svc.undo("t", "FREEMAIL")

    def test_a_desk_bar_may_not_be_below_the_normal_bar_or_the_floor(self):
        with self.assertRaises(ConfigError):                       # below the 0.3 floor
            self.svc.set_setting("voice.desk_min_confidence", 0.2, None, "t")
        with self.assertRaises(ConfigError):                       # normal bar above the desk bar (default 0.45)
            self.svc.set_setting("voice.min_confidence", 0.8, None, "t")
        self.svc.set_setting("voice.desk_min_confidence", 0.9, None, "t")
        self.svc.set_setting("voice.min_confidence", 0.8, None, "t")
        with self.assertRaises(ConfigError):                       # now the desk bar may not drop under 0.8
            self.svc.set_setting("voice.desk_min_confidence", 0.5, None, "t")
        with self.assertRaises(ConfigError):                       # the turbo pair is checked too (defaults 0.45 / 0.60)
            self.svc.set_setting("voice.turbo_min_confidence", 0.7, None, "t")
        self.assertEqual(self.cfg()["voice"]["desk_min_confidence"], 0.9)

    def test_a_hand_edited_bad_voice_value_does_not_block_the_board(self):
        cfg = self.cfg()
        cfg["voice"] = {"min_confidence": "abc", "desk_min_confidence": None, "turbo_min_confidence": [1], "turbo_desk_min_confidence": float("nan")}
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.assertIsNone(SD.desk_pair_problem(self.cfg()))               # treated as not set (the defaults)
        self.svc.set_setting("daily_cap", 50, None, "t")                   # unrelated settings still save
        self.svc.set_setting("voice.desk_min_confidence", 0.7, None, "t")  # and the voice ones can be repaired
        self.assertEqual(SD.desk_pair_problem({"voice": {"min_confidence": "x", "desk_min_confidence": 0.3}}), None)
        self.assertIsNotNone(SD.desk_pair_problem({"voice": {"min_confidence": 0.9, "desk_min_confidence": "bad"}}))

    def test_the_dropdown_shows_a_value_outside_its_list(self):
        src = (Path(__file__).resolve().parents[2] / "zevbot" / "panel" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("row.choices.includes(row.value) ? [] : [row.value]", src)
        self.assertIn('row.guard_when === "off"', src)


class ServiceTests(TempConfig):
    def test_new_settings_round_trip_through_the_service_and_view(self):
        self.svc.set_setting("responder.model", "haiku", None, "t")
        self.svc.set_setting("voice.engine", "whisper-turbo", None, "t")
        self.svc.set_setting("brain.vault.mask_freemail", False, "FREEMAIL", "t")
        cfg = self.cfg()
        self.assertEqual((cfg["responder"]["model"], cfg["voice"]["engine"], cfg["brain"]["vault"]["mask_freemail"]),
                         ("haiku", "whisper-turbo", False))
        with self.assertRaises(ConfigError):
            self.svc.set_setting("responder.model", "gpt", None, "t")
        row = {r["key"]: r for g in self.svc.control_view()["groups"] for r in g["rows"]}
        self.assertEqual(row["responder.model"]["choices"], ["sonnet", "haiku", "opus"])
        self.assertEqual(row["responder.model"]["value"], "haiku")

    def test_set_writes_nested_value_keeps_everything_else_audits_and_backs_up(self):
        before = self.cfg()
        self.svc.set_setting("local_brain.timeout_s", 9, None, "tester")
        after = self.cfg()
        self.assertEqual(after["local_brain"]["timeout_s"], 9.0)
        after["local_brain"].pop("timeout_s")
        if not after["local_brain"]:
            after.pop("local_brain")
        self.assertEqual(after, before)
        self.assertEqual(len(list(self.svc.backups.glob("config-*.json"))), 1)
        e = [x for x in self.svc.audit.read() if x["action"] == "setting changed"]
        self.assertEqual(len(e), 1)
        self.assertIn("giving up", e[0]["detail"].lower())

    def test_existing_nested_dict_is_updated_not_replaced(self):
        self.svc.set_setting("approvals.timers.remind_after_h", 3, None, "t")
        ap = self.cfg()["approvals"]
        self.assertEqual(ap["timers"], {"remind_after_h": 3, "owners_after_h": 6, "expire_after_h": 24})
        self.assertEqual(ap["mode"], "test")

    def test_unknown_key_and_bad_values_refused_and_file_untouched(self):
        raw = self.cfg_path.read_text(encoding="utf-8")
        for key, val in (("roles", {}), ("../x", 1), (None, 1), ("daily_cap", "lots"), ("daily_cap", 0),
                         ("media.enabled", "on"), ("bridge.port", 1)):
            with self.assertRaises(ConfigError, msg=f"{key} {val}"):
                self.svc.set_setting(key, val, None, "t")
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), raw)
        self.assertFalse(self.svc.backups.exists() and list(self.svc.backups.glob("*.json")))

    def test_codes_needs_its_word_to_turn_on_but_not_to_turn_off(self):
        with self.assertRaises(ConfigError):
            self.svc.set_setting("codes.enabled", True, None, "t")
        with self.assertRaises(ConfigError):
            self.svc.set_setting("codes.enabled", True, "codes", "t")        # exact word, case matters
        self.assertNotIn("codes", self.cfg())
        self.svc.set_setting("codes.enabled", True, "CODES", "t")
        self.assertTrue(self.cfg()["codes"]["enabled"])
        self.svc.set_setting("codes.enabled", False, None, "t")
        self.assertFalse(self.cfg()["codes"]["enabled"])

    def test_undo_restores_the_previous_file_and_a_second_undo_redoes(self):
        self.assertFalse(self.svc.undo_info()["available"])
        with self.assertRaises(ConfigError):
            self.svc.undo("t")
        original = self.cfg()
        self.svc.set_setting("daily_cap", 77, None, "t")
        info = self.svc.undo_info()
        self.assertTrue(info["available"])
        self.assertEqual(info["action"], "setting changed")
        self.assertEqual(self.svc.undo("t"), "setting changed")
        self.assertEqual(self.cfg(), original)
        self.assertEqual(self.svc.undo_info()["action"], "undo")
        self.svc.undo("t")                                                 # redo
        self.assertEqual(self.cfg()["daily_cap"], 77)
        actions = [e["action"] for e in self.svc.audit.read()]
        self.assertEqual(actions.count("undo"), 2)

    def test_undo_also_reverses_a_people_change(self):
        self.svc.set_reply_mode(self.pid_of("971500000004@s.whatsapp.net"), "silent", "t")
        self.svc.undo("t")
        self.assertNotIn("reply_modes", self.cfg())

    def test_undo_refuses_a_tampered_record(self):
        self.svc.set_setting("daily_cap", 77, None, "t")
        (self.state / "undo.json").write_text(json.dumps({"backup": "../../config.local.json"}))
        self.assertFalse(self.svc.undo_info()["available"])

    def test_control_view_lists_every_setting_with_values_and_no_numbers(self):
        v = self.svc.control_view()
        keys = [r["key"] for g in v["groups"] for r in g["rows"]]
        self.assertEqual(keys, [s.key for s in sorted(SD.SETTINGS, key=lambda s: [g[0] for g in SD.GROUPS].index(s.group))])
        row = {r["key"]: r for g in v["groups"] for r in g["rows"]}
        self.assertEqual(row["daily_cap"]["value"], 100)
        self.assertTrue(row["codes.enabled"]["guard"])
        self.assertNotIn("9715000000", json.dumps(v))


class PanelApiTests(PanelCase):
    def test_auth_csrf_roundtrip_and_undo(self):
        self.assertEqual(self.c.get("control")[0], 401)
        st, _ = self.c.post("control/set", {"key": "daily_cap", "value": 5}, csrf=False)
        self.assertEqual(st, 401)
        c = self.logged_in()
        st, _ = c.post("control/set", {"key": "daily_cap", "value": 5}, csrf=False)
        self.assertEqual(st, 403)
        st, view = c.get("control")
        self.assertEqual(st, 200)
        self.assertFalse(view["undo"]["available"])
        self.assertFalse(view["restart_available"])
        st, _ = c.post("control/set", {"key": "daily_cap", "value": 5})
        self.assertEqual(st, 200)
        st, body = c.post("control/set", {"key": "daily_cap", "value": -1})
        self.assertEqual(st, 400)
        st, body = c.post("control/set", {"key": "codes.enabled", "value": True})
        self.assertEqual(st, 400)
        _, view = c.get("control")
        self.assertTrue(view["undo"]["available"])
        st, body = c.post("control/undo", {})
        self.assertEqual(st, 400)                                          # needs the confirmation flag
        st, body = c.post("control/undo", {"confirm": True})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(self.cfg_path.read_text())["daily_cap"], 100)

    def test_page_has_control_nav_and_script(self):
        self.logged_in()
        _, _, page = self.c.req("GET", "/")
        self.assertIn(b'data-page="control"', page)
        _, _, js = self.c.req("GET", "/static/app.js")
        self.assertIn(b"async control()", js)


if __name__ == "__main__":
    unittest.main()
