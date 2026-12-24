"""The chat-path scenarios of the QA harness (bench/qa/chat_acts.py), run through the REAL Pilot on a small synthetic
MASTER LOGS + cover sheet cache (the harness normally runs on a copy of the live data). Every record must pass: a topic +
kind request never reaches the chat model, a retype reply becomes one 'Send this?' card, a non-admin gets nothing, a yes
with nothing proposed confirms nothing. Synthetic refs only; no network, no `claude -p`."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from bench.qa import chat_acts as CA
from bench.qa.env import QAEnv
from bench.qa.universe import Universe
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0
from tests.zevbot.test_comment_sheets import make_sheet_only

CS = T0.CS
GEO = "HVP-PLAZA-MAT-LAN-NGB-KES-0042"
ROWS = list(T0.ROWS) + [
    (GEO, "MAT-LAN-0042", "MAT", "LAN", "Quillcell ground stabilisation material", 0, "2026-09-01", "2026-09-10", "C"),
    ("HVP-PLAZA-SD-LAN-NGB-KES-0060", "SD-LAN-0060", "SD", "LAN", "Quillcell retaining wall details", 0, "2026-10-04", "", "UR"),
    ("HVP-PLAZA-MAT-LAN-NGB-KES-0070", "MAT-LAN-0070", "MAT", "LAN", "Irrigation controllers and valves", 0, "2026-10-05",
     "", "UR")]


class TestChatScenarios(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-qa-chat-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        data = self.tmp / "data"
        data.mkdir()
        T0.make_index(data / "gmail_index.sqlite", ROWS)
        cache = TX.Cache(data / "tx_src")
        for kind, src in ((CS.COMMENTED, "commented"), (CS.FRESH_CLEAN, "clean"), (CS.FRESH_SIGNED, "signed")):
            f = T0.make_form(self.tmp / f"g{kind}.pdf", GEO, 0, src)
            cache.put(("MAT", "LAN", 42), 0, kind, f.read_bytes(), 1, TX.RANK_LOCAL, str(f), f.stat().st_mtime)
        sheet = make_sheet_only(self.tmp / "sheet.pdf")
        cache.put(("MAT", "LAN", 42), 0, TX.COMMENT, sheet.read_bytes(), 1, TX.RANK_LOCAL, str(sheet), sheet.stat().st_mtime)
        self.U = Universe.load(data / "gmail_index.sqlite", data / "tx_src" / "index.sqlite")
        self.env = QAEnv(data, senders_per_role=300, gmail_fetch=False)
        self.addCleanup(self.env.close)

    def test_every_chat_scenario_passes_and_each_family_ran(self):
        recs = CA.chat_acts(self.env, self.U, n=4)
        failed = [(r["id"], [f["code"] + ": " + f["detail"] for f in r["findings"]]) for r in recs if not r["pass"]]
        self.assertEqual(failed, [], json.dumps(failed, ensure_ascii=False)[:1500])
        fams = {r["family"] for r in recs}
        self.assertEqual(fams, {"chat_topic_kind", "chat_retype", "chat_act", "chat_permission", "chat_arabic", "chat_yes"})
        self.assertEqual(self.env.bridge.refused, [])                 # nothing went to a real bridge

    def test_the_offered_choice_scenarios_pass(self):
        from bench.qa import chat_pick as CP
        recs = CP.chat_pick(self.env, self.U, n=2)
        failed = [(r["id"], [f["code"] + ": " + f["detail"] for f in r["findings"]]) for r in recs if not r["pass"]]
        self.assertEqual(failed, [], json.dumps(failed, ensure_ascii=False)[:1500])
        self.assertEqual({r["family"] for r in recs}, {"chat_pick_card", "chat_pick_reply", "chat_pick_nomatch"})
        self.assertEqual(self.env.bridge.refused, [])

    def test_the_file_watch_scenarios_pass(self):
        from bench.qa import file_watch as FWT
        recs = FWT.file_watch(self.env, self.U, n=2) + FWT.swipe(self.env, self.U, n=1) + FWT.not_taken(self.env, self.U, n=1)
        failed = [(r["id"], [f["code"] + ": " + f["detail"] for f in r["findings"]]) for r in recs if not r["pass"]]
        self.assertEqual(failed, [], json.dumps(failed, ensure_ascii=False)[:1500])
        self.assertEqual({r["family"] for r in recs}, {"watch_register", "watch_notify", "watch_permission", "watch_manage",
                                                      "watch_swipe", "watch_not_taken"})
        self.assertEqual(self.env.bridge.refused, [])

    def test_the_detector_catches_a_retype_instruction_and_a_cant_send_claim(self):
        found = CA._tags(["Great, to get it out, send this exact line: full copy of X", "I can't send files from here.",
                          "ok [[act: {}]]", "\U0001F4AC *Fine*\n\U0001F4AC *Answer:* Done."])
        self.assertEqual(sorted(f["code"] for f in found), ["action_line_leaked", "claims_cannot_send", "retype_instruction"])


if __name__ == "__main__":
    unittest.main()
