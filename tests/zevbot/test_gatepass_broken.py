"""A damaged region pack or form template switches off the gate pass ONLY: the pilot still imports and answers other
messages, and a gate pass request gets one refusal card.

Each case runs in a fresh process (the damage must be in place before any module reads it). Synthetic data only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CASES = ("broken_region_json", "unknown_region", "bad_region_pattern", "broken_template", "healthy")


def _damage(kind: str, tmp: Path) -> None:
    """Put the damage in place. Called in the child before anything but zevbot.profile / zevbot.region is imported."""
    from zevbot import profile as P
    from zevbot import region as R
    demo = ROOT / "profiles" / "demo"
    data = json.loads((demo / "profile.json").read_text(encoding="utf-8"))
    folder = tmp / "demo"
    folder.mkdir()
    (folder / "arabic_topics.json").write_bytes((demo / "arabic_topics.json").read_bytes())
    shipped = (ROOT / "regions" / "ae" / "region.json").read_text(encoding="utf-8")
    if kind in ("broken_region_json", "bad_region_pattern"):
        pack = tmp / "regions" / "ae"
        pack.mkdir(parents=True)
        if kind == "broken_region_json":
            text = shipped[:200]
        else:
            bad = json.loads(shipped)
            bad["words"]["plant_rx"] = "("
            text = json.dumps(bad)
        (pack / "region.json").write_text(text, encoding="utf-8")
        R.REGIONS_DIR = tmp / "regions"
    elif kind == "unknown_region":
        data["region"] = "zz"
    elif kind == "broken_template":
        data["form_template"] = "form.json"
        (folder / "form.json").write_text('{"page": {', encoding="utf-8")
    (folder / "profile.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    P.use(P.load_profile(str(folder)))


def _child(kind: str) -> int:
    with tempfile.TemporaryDirectory() as td:
        _damage(kind, Path(td))
        import zevbot.pilot  # noqa: F401  (must not raise)
        from zevbot.approvals import stamp
        from zevbot.gatepass import health
        from zevbot.gatepass.tools import UNAVAILABLE, GatepassTools
        from tests.zevbot.flow_support import FlowCase
        from tests.zevbot.gp_texts import head

        broken = kind != "healthy"

        class Case(FlowCase):
            lines: list = []

            def make_service(self):
                return None if broken else super().make_service()

            def make_pilot(self, jobs=None):
                p = zevbot.pilot.Pilot(self.cfg, self.state, self.outbox(self.cfg), self.model, clock=self.clock,
                                      stop_file=self.stop_file, log=self.lines.append, jobs=jobs or self.jobstore(),
                                      messages_db=self.tmp / "no_messages.db", llm=self.llm, gatepass_service=self.svc)
                self.addCleanup(p.close)
                return p

            def runTest(self):
                self.auto_mode = False
                errors = [ln for ln in self.lines if "gate pass is OFF" in ln]
                self.assertEqual(len(errors), 1 if broken else 0, errors)
                self.assertEqual(self.p.flow is None, broken)

                self.say("hello, how are you today?")
                self.settle()                    # the working gate pass batches a text for a few seconds
                self.assertEqual(len(self.model.calls), 1)              # handled as usual
                self.assertIn("Synthetic answer.", self.texts()[-1])

                for word, title in (("/gp", "Gate pass unavailable"), ("تصريح خروج", "تصريح الخروج غير متاح")):
                    n = len(self.texts())
                    self.say(word)
                    got = [head(t) for t in self.texts()[n:]]
                    if broken:
                        self.assertEqual(got, [title])
                    else:
                        self.assertNotIn(title, got)
                self.assertEqual(len(self.model.calls), 1)              # a gate pass request never reaches the model

                if broken:                                              # a pass started before the damage: ONE card per action
                    from zevbot.gatepass.flow import RequestStore
                    from tests.zevbot.helpers import OWNER, SECOND
                    store = RequestStore(self.p.jobs, self.clock)
                    for who in (OWNER, SECOND):
                        store.put(self.p._sender_key(who), "collecting", {})
                    store.mode_put(self.p._sender_key(SECOND), self.clock(), self.clock())     # SECOND is in the mode
                    n, m = len(self.texts()), len(self.texts(SECOND))
                    self.photo(who=OWNER, run=True)
                    self.say("the plate is 12345", who=SECOND)
                    self.assertEqual([head(t) for t in self.texts()[n:]], ["Gate pass unavailable"])
                    self.assertEqual([head(t) for t in self.texts(SECOND)[m:]], ["Gate pass unavailable"])
                    self.assertEqual(len(self.model.calls), 1)
                    calls = len(self.model.calls)                       # a request but no mode: a DC question goes the usual way
                    n = len(self.texts())
                    self.say("is MAT-LAN-0042 approved?", who=OWNER)
                    self.assertNotIn("Gate pass unavailable", [head(t) for t in self.texts()[n:]])
                    self.assertEqual(len(self.model.calls), calls + 1)
                    n = len(self.texts())
                    self.say("yes", who=OWNER)                          # an admin's approval never needs the region pack
                    self.assertNotIn("Gate pass unavailable", [head(t) for t in self.texts()[n:]])
                    out = GatepassTools(requester_key="a" * 32, attachments=[], cfg=self.cfg).call("gatepass_status", {})
                    self.assertIn(UNAVAILABLE, out["content"][0]["text"])
                    self.assertIsNotNone(health.problem())
                if kind == "broken_template":
                    with self.assertRaises(stamp.StampRefused):
                        stamp.template_boxes()

        result = unittest.TextTestRunner(stream=sys.stderr, verbosity=0).run(Case())
        return 0 if result.wasSuccessful() else 1


class BrokenSettingsOnlyStopTheGatePass(unittest.TestCase):
    maxDiff = None

    def _run(self, kind: str):
        r = subprocess.run([sys.executable, "-X", "utf8", "-m", "tests.zevbot.test_gatepass_broken", "--child", kind],
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                           env={**os.environ, "ZEVBOT_DEFAULT_PROFILE": "demo"})
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])

    def test_broken_region_json(self):
        self._run("broken_region_json")

    def test_unknown_region_code(self):
        self._run("unknown_region")

    def test_unusable_pattern_in_the_region_pack(self):
        self._run("bad_region_pattern")

    def test_broken_form_template(self):
        self._run("broken_template")

    def test_healthy_settings_leave_the_gate_pass_on(self):
        self._run("healthy")


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.exit(_child(sys.argv[sys.argv.index("--child") + 1]))
    unittest.main()
