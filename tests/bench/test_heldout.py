"""The held-out set loads, is valid, stays apart from bench/cases and is never read by bench.learn."""
import unittest

from bench import caseset, learn


class TestHeldout(unittest.TestCase):
    def test_loads_and_is_separate(self):
        held = caseset.load(caseset.HELDOUT_DIR)
        self.assertGreaterEqual(len(held), 50)
        self.assertTrue(all(c["id"].startswith("ho-") for c in held))
        tuned = {c["id"] for c in caseset.load()}
        self.assertFalse(tuned & {c["id"] for c in held})
        self.assertFalse(any(c["id"].startswith("ho-") for c in caseset.load()))
        self.assertEqual({c["intent"] for c in held}, {"GATEPASS", "DC_LOOKUP", "APPROVAL_COMMAND", "CHAT"})

    def test_learn_reads_bench_cases_only(self):
        self.assertEqual(learn.CASES_DIR, caseset.CASES_DIR)
        self.assertNotEqual(learn.CASES_DIR, caseset.HELDOUT_DIR)
