"""P1 slice 3: patterns, thresholds and schemas built from the profile; the child process follows --config.

Synthetic temp profiles only: a copy of the shipped profile with every project word changed to a made-up one, run in a
fresh process (the profile is fixed per process), proves each module takes its words from the profile and nothing else.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from zevbot import profile as P
from tests.owner_words import probe_env

REPO = Path(__file__).resolve().parents[1]
OWNER_ID = P.owner_profile_id()                           # ZEVBOT_OWNER_PROFILE, else the config "profile" key
OWNER_DIR = P.find_profile_dir(OWNER_ID)                 # profiles/ or the private folder
SHIPPED = (OWNER_DIR or REPO / "profiles" / OWNER_ID) / "profile.json"
needs_owner = unittest.skipUnless(OWNER_DIR, "the owner profile is not on this machine")


def synthetic(root: Path) -> Path:
    """A profile folder whose project words, thresholds and schema all differ from the shipped ones."""
    d = json.loads(SHIPPED.read_text(encoding="utf-8"))
    d["id"] = "demo3"
    d["refs"].update(project_prefix="ZQ-DEMO", party_suffix="XX-YY", prefix_variants=["ZQ-DEMO-", "ZQ-DEMOO-"],
                     party_codes=["XX", "YY"])
    d["project"].update(consultant_name="ACMEX", consultant_words=["acmex"], consultant_rx_en="acmex(?:ya)?",
                        consultant_words_en=["acmex", "acmexya"], consultant_words_ar=["اكمكس"],
                        site_words_en=["north", "yard"], register_words_en=["yard"])
    d["coversheet"].update(red_stamp=11.0, comment_ink=2.0, tick_ink=3.0, our_stamp=4.0, clean_blue_max=5.0)
    d["cutoff"].update(utc_offset_hours=1, weekday_cutoff="12:30", saturday_cutoff="09:15", incoming_directions=["inbox"])
    d["masterlogs"]["skip_sheet_rx"] = "(?i)scratch"
    d["masterlogs"]["columns"][0] = ["ref", "^zref$"]
    d["gatepass"]["form"]["material_exit"]["title"] = "DEMO EXIT PASS"
    d["gatepass"]["pass_names"] = {"material_exit": "Demo Exit", "gate_access": "Demo Access"}
    d["gatepass"]["sized_items"] = {"widget": 3}
    d["hse"]["noise"]["meter_words"] = ["ZZMETER"]
    d["hse"]["noise"]["sop_day_hours"] = [8, 18]
    folder = root / "demo3"
    folder.mkdir()
    (folder / "profile.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    (folder / "arabic_topics.json").write_bytes((SHIPPED.parent / "arabic_topics.json").read_bytes())
    return folder


PROBE = r'''
import json, os, sys, datetime as dt
W = json.loads(os.environ["ZEVBOT_PROBE_WORDS"])
from zevbot import profile as P
from zevbot import transmittals as T, fileindex as FI, coversheet as CS
from zevbot.dc import submittal_ask as SA, masterlogs as ML, cutoff as CU
from zevbot.gatepass import rules as R, builder as B
from zevbot.hse import noise as N, noise_ocr as NO
out = {"profile": P.active().name}
refs = ["PRQ-LAN-0003"]
out["pick"] = [T.topic_pick_ref(t, refs) for t in ("zq-demo-prq-lan-0003", "zq-demo-prq-lan-xx-yy-0003", "prq-lan-xx-yy-0003",
                                                     W["prefix"] + "-prq-lan-0003")]
out["party"] = [bool(FI._PARTY_REF.search(t)) for t in ("LTR-YY-XX-0123", "TRN-XX-0045", "LTR-" + W["party"] + "-0123")]
out["ask"] = [repr(SA.parse(t, dt.date(2026, 3, 4))) for t in ("what is pending with acmexya", "pending with " + W["en"],
                                                                "status of the yard", "status of the park")]
out["ask_ar"] = [repr(SA.parse(t, dt.date(2026, 3, 4))) for t in ("ايش المعلق عند اكمكس", "ايش المعلق عند " + W["ar"])]
out["cs"] = [CS.RED_STAMP, CS.COMMENT_INK, CS.TICK_INK, CS.OUR_STAMP, CS.CLEAN_BLUE_MAX]
cu = CS.Cues(); cu.received_word = True
out["why"] = CS._decide(cu, False, [0]).why
out["cut"] = [repr(CU.DUBAI), str(CU.WEEKDAY_CUTOFF), str(CU.SATURDAY_CUTOFF), sorted(CU.INCOMING)]
out["hdr"] = [ML.map_header([(1, {1: "zref", 2: "Description"})])[1], ML.map_header([(1, {1: "Ref No"})])[1],
              bool(ML._SKIP_SHEET.search("Scratch")), bool(ML._SKIP_SHEET.search("Readme"))]
out["gp"] = [R.PASS_NAMES, R.SIZED, R.format_item("widget 2 5")]
out["noise"] = [NO.METER_WORDS, list(N.SOP_DAY_HOURS)]
import pymupdf
data = B.material_exit_pdf({"pass_no": "GP-1", "date": "d", "lines": ["x"], "reason": "r"}, {})
out["title_in_pdf"] = "DEMO EXIT PASS" in pymupdf.open(stream=data, filetype="pdf")[0].get_text()
print(json.dumps(out, ensure_ascii=False))
'''


@needs_owner
class Slice3Profile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        folder = synthetic(root)
        cfg = root / "config.json"
        cfg.write_text(json.dumps({"profile": str(folder)}), encoding="utf-8")
        cls.cfg = cfg
        r = subprocess.run([sys.executable, "-X", "utf8", "-c", "import sys\nfrom zevbot import profile as P\nP.select_config(sys.argv[1])\n" + PROBE,
                            str(cfg)], cwd=REPO, capture_output=True, text=True, timeout=180, encoding="utf-8", env=probe_env())
        assert r.returncode == 0, r.stderr[-800:]
        cls.out = json.loads(r.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_pick_and_party_patterns_follow_the_profile(self):
        o = self.out
        self.assertEqual(o["profile"], "demo3")
        self.assertEqual(o["pick"], [1, 1, 1, None])           # the new prefix and parties are stripped, the old prefix is not
        self.assertEqual(o["party"], [True, True, False])      # the new party codes match in either order, the old ones do not

    def test_ask_words_follow_the_profile(self):
        o = self.out
        self.assertIn("kind='pending'", o["ask"][0])           # the fragment "acmex(?:ya)?" gives acmexya
        self.assertEqual(o["ask"][1], "None")                  # the shipped consultant is no longer a cue
        self.assertIn("kind='overview'", o["ask"][2])
        self.assertEqual(o["ask"][3], "None")
        self.assertIn("kind='pending'", o["ask_ar"][0])
        self.assertEqual(o["ask_ar"][1], "None")

    def test_thresholds_reasons_cutoff_and_schema_follow_the_profile(self):
        o = self.out
        self.assertEqual(o["cs"], [11.0, 2.0, 3.0, 4.0, 5.0])
        self.assertEqual(o["why"], "ACMEX stamp word")
        self.assertEqual(o["cut"], ["datetime.timezone(datetime.timedelta(seconds=3600))", "12:30:00", "09:15:00", ["inbox"]])
        self.assertEqual(o["hdr"], [{"ref": 1, "title": 2}, {}, True, False])
        self.assertEqual(o["gp"][0], {"material_exit": "Demo Exit", "gate_access": "Demo Access"})
        self.assertEqual(o["gp"][1], {"widget": 3})
        self.assertEqual(o["gp"][2], "Widget (2.000m): 5")
        self.assertEqual(o["noise"], [["ZZMETER"], [8, 9, 10, 11, 12, 13, 14, 15, 16, 17]])
        self.assertTrue(o["title_in_pdf"])


class ShippedPatterns(unittest.TestCase):
    """The shipped profile reproduces the literals the code held before slice 3 (pattern text and flags)."""

    def test_rx_literal_keeps_dash_and_space_plain(self):
        self.assertEqual(P.rx_literal("ab-cd ef"), "ab-cd ef")
        self.assertEqual(P.rx_literal("a.b+c"), r"a\.b\+c")
        self.assertTrue(re.fullmatch(P.rx_literal("a-b c.d"), "a-b c.d"))
        self.assertFalse(re.fullmatch(P.rx_literal("a-b c.d"), "a-b c-d"))

    def test_pick_and_strip_patterns(self):
        from zevbot import transmittals as T
        pre, suf = P.get_str("refs.project_prefix").lower(), P.get_str("refs.party_suffix").lower()
        self.assertEqual(T._PICK_REF.pattern, "(?:(?:" + pre + r"-)?(?:([a-z]{2,4})-)?([a-z]{2,4})-)?(\d{1,5})")
        self.assertEqual(T._PARTY_STRIP.pattern, "-" + suf + r"(?=-\d)")
        self.assertEqual((T._PICK_REF.flags, T._PARTY_STRIP.flags), (re.compile("x").flags,) * 2)

    def test_party_ref_pattern_order(self):
        from zevbot import fileindex as FI
        a, b = P.get_strs("refs.party_codes")
        self.assertEqual(FI._PARTY_REF.pattern, r"(?<![A-Za-z0-9])(LTR|TRN)[-_](" + f"{b}|{a}" + r")(?:[-_](?:" + f"{a}|{b}"
                         + r"))?[-_](\d{3,5})(?![0-9])")
        self.assertTrue(FI._PARTY_REF.flags & re.I)

    def test_party_codes_match_the_suffix(self):
        self.assertEqual("-".join(P.get_strs("refs.party_codes")), P.get_str("refs.party_suffix"))


class ChildProcessFollowsConfig(unittest.TestCase):
    def tearDown(self):
        P.reset()

    def test_child_env_is_empty_without_a_config_and_names_it_with_one(self):
        P.reset()
        self.assertEqual(P.child_env(), {})
        P.select_config("somewhere/config.json")
        self.assertEqual(P.child_env(), {P.CONFIG_ENV: str(Path("somewhere/config.json").resolve())})
        self.assertEqual(P.config_path(), Path("somewhere/config.json"))

    def test_select_from_env(self):
        P.reset()
        P.select_from_env({})
        self.assertIsNone(P.config_path())
        P.select_from_env({P.CONFIG_ENV: "  "})
        self.assertIsNone(P.config_path())
        P.select_from_env({P.CONFIG_ENV: "x/config.json"})
        self.assertEqual(P.config_path(), Path("x/config.json"))

    def test_mcp_configs_carry_the_config_only_when_there_is_one(self):
        from zevbot import agent, responder
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            P.reset()
            plain = json.loads(responder.write_mcp_config(tmp / "a" / "m.json").read_text(encoding="utf-8"))
            env = plain["mcpServers"][responder.SERVER]["env"]
            self.assertNotIn(P.CONFIG_ENV, env)
            mcp, _ = agent.write_run_files(tmp, "admin", "k", {})
            self.assertNotIn(P.CONFIG_ENV, json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"][responder.SERVER]["env"])
            P.select_config(tmp / "config.json")
            sel = json.loads(responder.write_mcp_config(tmp / "b" / "m.json").read_text(encoding="utf-8"))
            self.assertEqual(sel["mcpServers"][responder.SERVER]["env"][P.CONFIG_ENV], str((tmp / "config.json").resolve()))
            mcp, _ = agent.write_run_files(tmp, "admin", "k", {})
            self.assertEqual(json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"][responder.SERVER]["env"][P.CONFIG_ENV],
                             str((tmp / "config.json").resolve()))

    @needs_owner
    def test_lookup_server_child_selects_the_parents_profile(self):
        data = json.loads(SHIPPED.read_text(encoding="utf-8"))
        data["id"] = "childdemo"
        data["bot"]["name_en"] = "ChildMarkerBot"
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            folder = root / "childdemo"
            folder.mkdir()
            (folder / "profile.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            (folder / "arabic_topics.json").write_bytes((SHIPPED.parent / "arabic_topics.json").read_bytes())
            cfg = root / "config.json"
            cfg.write_text(json.dumps({"profile": str(folder)}), encoding="utf-8")
            code = ("import runpy, sys\n"
                    "try:\n    runpy.run_path(sys.argv[1], run_name='__main__')\nexcept SystemExit:\n    pass\n"
                    "from zevbot import profile as P\nprint(P.active().name)\n")
            script = str(REPO / "zevbot" / "lookup_server.py")
            dropped = (P.CONFIG_ENV, P.LEGACY_CONFIG_ENV, P.DEFAULT_ENV)
            env = {k: v for k, v in __import__("os").environ.items() if k not in dropped}
            by_env = subprocess.run([sys.executable, "-X", "utf8", "-c", code, script], cwd=REPO, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=120, env={**env, P.CONFIG_ENV: str(cfg)})
            self.assertEqual(by_env.stdout.split()[-1:], ["childdemo"], by_env.stderr[-400:])
            by_argv = subprocess.run([sys.executable, "-X", "utf8", "-c", code, script, "--config", str(cfg)], cwd=REPO,
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(by_argv.stdout.split()[-1:], ["childdemo"], by_argv.stderr[-400:])
            plain = subprocess.run([sys.executable, "-X", "utf8", "-c", code, script], cwd=REPO, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(plain.stdout.split()[-1:], [P.configured_name()], plain.stderr[-400:])     # no --config: the config.local.json choice, unchanged


if __name__ == "__main__":
    unittest.main()
