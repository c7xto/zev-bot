"""Guard: the approvals tests never depend on the real clock.

The fixture's T0 is 3 Nov 2026. The seen-message store prunes ids older than SEEN_KEEP_S (14 days) by the Store's
clock; tests that built an Engine with the default (real) clock started failing on 18 Nov 2026 because every id they
had just seen was already "old". Tests drive time with the fixture clock (`at(...)`) and set `engine.clock` when they
need another moment; the Store follows the Engine's current clock.
"""
from __future__ import annotations

import io
import re
import unittest
from pathlib import Path
from unittest import mock

from zevbot.approvals import engine as EN
from zevbot.approvals import store as ST
from tests.fixtures.approvals_synthetic import T0

THIRTY_DAYS = 30 * 24 * 3600


class TestNoRealClock(unittest.TestCase):
    def test_the_replay_tests_pass_with_the_real_clock_30_days_after_T0(self):
        """The two tests that failed on 18 Nov, run with the DEFAULT clocks of Store and Engine faked to T0 + 30 days:
        they pass because they inject their own clock."""
        future = lambda: T0 + THIRTY_DAYS                                         # noqa: E731
        loader = unittest.TestLoader()
        suite = unittest.TestSuite([
            loader.loadTestsFromName("tests.zevbot.test_approvals_safety.TestIdentityAndReplay."
                                     "test_seen_store_survives_restart"),
            loader.loadTestsFromName("tests.zevbot.test_approvals_sim.TestAvaSimGlue.test_glue"),
            loader.loadTestsFromName("tests.zevbot.test_approvals_safety.TestIdentityAndReplay."
                                     "test_duplicate_message_id_ignored")])
        with mock.patch.object(ST.Store.__init__, "__defaults__", (future,)), \
                mock.patch.object(EN.Engine.__init__, "__defaults__", (None, future)):
            result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        self.assertEqual(result.testsRun, 3)
        self.assertTrue(result.wasSuccessful(), [str(t[0]) for t in result.failures + result.errors])

    def test_the_store_follows_the_engines_current_clock(self):
        from tests.fixtures.approvals_synthetic import Env, at
        env = Env()
        self.addCleanup(env.cleanup)
        eng = EN.Engine(env.cfg)                                                   # the default clock
        eng.clock = lambda: at(1)
        self.assertEqual(eng.store.clock(), at(1))                                 # reassigning it drives the store
        eng.clock = lambda: at(5)
        self.assertEqual(eng.store.clock(), at(5))

    def test_no_approvals_test_builds_an_engine_on_the_real_clock(self):
        """A fixed T0 plus a real-clock prune is a time bomb: every Engine(...) in tests passes a clock."""
        bad = []
        for path in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
            if path.name == Path(__file__).name:
                continue                                                           # this file tests the default clock
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if re.search(r"\bEngine\(", code) and "clock" not in code and "class " not in code \
                        and "isinstance" not in code:
                    bad.append(f"{path.name}:{n}")
        self.assertEqual(bad, [], "pass clock=lambda: at(...) (see tests/zevbot/test_approvals_clock.py)")


if __name__ == "__main__":
    unittest.main()
