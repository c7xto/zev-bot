"""Golden check: the HSE noise, closeout and gate pass texts are word for word what they were before the message
catalogue.

Each profile runs in a fresh process (the profile is fixed per process). The owner's profile is the live one; it is
skipped in a checkout that does not have it. To re-capture after an intended wording change:
python -m tests.golden_texts CONFIG.json  (or tests.golden_gatepass; a config naming the `demo` profile) into
tests/golden/.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from zevbot import profile as P

REPO = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).resolve().parent / "golden"
SETS = {"tests.golden_texts": "hse_closeout_texts.json", "tests.golden_gatepass": "gatepass_texts.json"}
OWNER_DIR = P.find_profile_dir(P.owner_profile_id())


def run(module: str, profile: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "config.json"
        cfg.write_text(json.dumps({"profile": profile}), encoding="utf-8")
        r = subprocess.run([sys.executable, "-X", "utf8", "-m", module, str(cfg)], cwd=REPO,
                           capture_output=True, text=True, timeout=300, encoding="utf-8")
    if r.returncode != 0:
        raise AssertionError(r.stderr[-2000:])
    return json.loads(r.stdout)


class GoldenTexts(unittest.TestCase):
    maxDiff = None

    def check(self, profile: str) -> None:
        for module, name in SETS.items():
            with self.subTest(module):
                want = json.loads((GOLDEN / name).read_text(encoding="utf-8"))
                got = run(module, profile)
                self.assertEqual(sorted(got), sorted(want))
                self.assertEqual({k: got[k] for k in want if got[k] != want[k]},
                                 {k: want[k] for k in want if got[k] != want[k]})

    def test_demo_profile(self):
        self.check("demo")

    @unittest.skipUnless(OWNER_DIR, "the owner profile is not on this machine")
    def test_owner_profile(self):
        self.check(P.owner_profile_id())


if __name__ == "__main__":
    unittest.main()
