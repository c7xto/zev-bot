"""Panel command line: port and state folder settings, loopback-only host. Offline, temp files only."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.config import REPO
from zevbot.panel.__main__ import main, panel_settings


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panelcli-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_settings(self):
        st = panel_settings({"panel": {"port": 9001, "state_dir": str(self.tmp / "s")}})
        self.assertEqual((st["port"], st["state_dir"]), (9001, self.tmp / "s"))
        self.assertEqual(panel_settings({})["port"], 8095)
        for bad in ({"port": 80}, {"port": "8095"}, {"port": True}, {"state_dir": str(REPO / "panel_state")},
                    {"state_dir": "state/panel"}):
            with self.assertRaises(ValueError, msg=bad):
                panel_settings({"panel": bad})

    def test_main_refuses_other_hosts_and_bad_config(self):
        cfg = self.tmp / "c.json"
        cfg.write_text(json.dumps({"panel": {"state_dir": str(self.tmp / "s")}}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["--config", str(cfg), "--host", "0.0.0.0", "--port", "0"]), 2)
            self.assertEqual(main(["--config", str(self.tmp / "missing.json")]), 2)
        self.assertIn("127.0.0.1", err.getvalue())


if __name__ == "__main__":
    unittest.main()
