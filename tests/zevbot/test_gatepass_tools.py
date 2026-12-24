"""MCP tool surface and the counts-only check script (synthetic data, captured output)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from unittest import mock

from zevbot.gatepass import tools as T
from scripts import gatepass_check
from tests.fixtures.gatepass_synthetic import KEY, PERSONAL_STRINGS, TODAY, GatepassEnv


def payload(result):
    return json.loads(result["content"][0]["text"])


class TestToolSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = GatepassEnv()

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def test_names_and_schemas(self):
        self.assertEqual([t["name"] for t in T.GATEPASS_TOOL_DEFS], ["gatepass_prepare", "gatepass_status", "access_pass_prepare"])
        props = T.GATEPASS_PREPARE["inputSchema"]["properties"]
        self.assertEqual(set(props), {"plate", "driver_name", "photo_ids", "items", "reason", "pass_type", "best_photo_id",
                                      "vehicle_type"})
        self.assertEqual(props["items"]["items"]["required"], ["name"])
        for t in T.GATEPASS_TOOL_DEFS:
            self.assertNotIn("path", json.dumps(t["inputSchema"]).replace("never paths", ""))
        for t in (T.GATEPASS_PREPARE, T.ACCESS_PASS_PREPARE):
            self.assertIn("never sends anything", t["description"])
            self.assertIn("UNSIGNED", t["description"])

    def test_call_uses_env_requester_and_attachment_list(self):
        env = {T.SENDER_ENV: KEY, T.ATTACHMENTS_ENV: json.dumps(["extra1.jpg"])}
        with mock.patch.dict(os.environ, env):
            tools = T.GatepassTools(service=self.env.service())
        res = payload(tools.call("gatepass_prepare", {"plate": "DXB Z 90001", "photo_ids": ["extra1.jpg"],
                                                      "items": [{"name": "blocks", "quantity": "40"}]}))
        self.assertEqual(res["status"], "draft_ready")
        self.assertEqual(res["summary"]["photos"]["page1"], "extra1.jpg")
        res = payload(tools.call("gatepass_prepare", {"plate": "DXB Z 90001", "photo_ids": ["truck_sharp.jpg"],
                                                      "items": [{"name": "blocks"}]}))
        self.assertEqual(res["status"], "blocked")                           # not in this job's attachments
        st = payload(tools.call("gatepass_status", {}))
        self.assertEqual(st["status"], "ok")
        acc = payload(tools.call("access_pass_prepare", {"driver_name": "alpha tester"}))
        self.assertEqual(acc["status"], "draft_ready")

    def test_unknown_tool_and_errors_leak_nothing(self):
        tools = T.GatepassTools(service=self.env.service(), requester_key=KEY, attachments=[])
        self.assertTrue(tools.call("gatepass_sign", {})["isError"])
        boom = mock.Mock()
        boom.prepare.side_effect = RuntimeError(str(self.env.root) + " secret")
        res = payload(T.GatepassTools(service=boom, requester_key=KEY).call("gatepass_prepare", {}))
        self.assertEqual(res, {"tool": "gatepass_prepare", "status": "unavailable", "display": T.UNAVAILABLE})

    def test_unreadable_attachment_env_allows_nothing(self):
        with mock.patch.dict(os.environ, {T.ATTACHMENTS_ENV: "not json"}):
            self.assertEqual(T.GatepassTools(service=self.env.service()).attachments, [])


class TestCheckScript(unittest.TestCase):
    def test_counts_only(self):
        with GatepassEnv() as env:
            cfg_path = env.root / "config.json"
            cfg_path.write_text(json.dumps(env.cfg), encoding="utf-8")
            lines = gatepass_check.report(json.loads(cfg_path.read_text(encoding="utf-8")), today=TODAY)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = gatepass_check.main(["--config", str(cfg_path)])
            out = buf.getvalue()
        self.assertEqual(rc, 0)
        joined = "\n".join(lines)
        self.assertIn("Registry: 12 drivers, 10 distinct plates, 2 plates held by more than one driver, 1 past passes", joined)
        self.assertIn("Cards on disk: 4 drivers with all 6 faces, 1 partial, 7 none; 1 marked low resolution", joined)
        self.assertIn("driving licence: 1 expired", joined)
        self.assertIn("Flags: CARDS 1, PLATE_SHARED_WITH 1, MULTIPLE_PLATES_SEEN 1, other 0", joined)
        self.assertIn("Pass numbering: configured", joined)
        for text in (out, joined):
            for s in PERSONAL_STRINGS:
                self.assertNotIn(s, text)
            self.assertNotIn(str(env.root), text)
            self.assertNotIn("PLACEHOLDER", text)

    def test_unreadable_registry_message_has_no_values(self):
        with GatepassEnv() as env:
            (env.registry_dir / "drivers.json").write_text(json.dumps({"ALPHA TESTER": {"name": 5}}), encoding="utf-8")
            lines = gatepass_check.report(env.cfg, today=TODAY)
        self.assertEqual(len(lines), 1)
        self.assertIn("record 1: 'name' is required", lines[0])
        self.assertNotIn("ALPHA", lines[0])


if __name__ == "__main__":
    unittest.main()
