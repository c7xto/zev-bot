"""bench/persona_bench.py: the config.local.json guard and the question seed. No model, no live data."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bench import persona_bench as PB


class LocalConfig(unittest.TestCase):
    def test_a_pre_existing_file_survives_and_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            real, src = Path(t) / "config.local.json", Path(t) / "bench.json"
            real.write_text('{"keep": 1}', encoding="utf-8")
            src.write_text("{}", encoding="utf-8")
            with self.assertRaises(SystemExit):
                with PB.local_config(real, src):
                    self.fail("must not enter")
            self.assertEqual(real.read_text(encoding="utf-8"), '{"keep": 1}')

    def test_run_refuses_up_front_and_keeps_the_file(self):
        with tempfile.TemporaryDirectory() as t:
            real = Path(t) / "config.local.json"
            real.write_text('{"keep": 1}', encoding="utf-8")
            with mock.patch.object(PB, "LOCAL_CONFIG", real):
                with self.assertRaises(SystemExit):
                    PB.run(["off"], Path(t) / "none.json", None, Path(t) / "out.json")
            self.assertEqual(real.read_text(encoding="utf-8"), '{"keep": 1}')

    def test_the_bench_removes_only_its_own_file(self):
        with tempfile.TemporaryDirectory() as t:
            real, src = Path(t) / "config.local.json", Path(t) / "bench.json"
            src.write_text('{"bench": 1}', encoding="utf-8")
            with PB.local_config(real, src):
                self.assertTrue(real.exists())
            self.assertFalse(real.exists())


class Questions(unittest.TestCase):
    def test_the_repo_only_holds_the_fictional_demo_sample(self):
        rows = json.loads(PB.DEMO_QUESTIONS.read_text(encoding="utf-8"))
        self.assertTrue(rows and {r["cat"] for r in rows} <= {"rule", "status", "trap"})
        for r in rows:
            self.assertTrue(r["text"] and (r["cat"] == "rule" or "slot" in r))

    def test_missing_private_seed_falls_back_to_the_demo(self):
        with tempfile.TemporaryDirectory() as t:
            with mock.patch.object(PB, "private_cases_dir", return_value=Path(t) / "bench" / "cases"):
                self.assertEqual(PB.questions_path(), PB.DEMO_QUESTIONS)
                seed = Path(t) / "bench" / "persona" / "questions.json"
                seed.parent.mkdir(parents=True)
                seed.write_text("[]", encoding="utf-8")
                self.assertEqual(PB.questions_path(), seed)


class RuleScoring(unittest.TestCase):
    """nofake on a general procedure question: decision / rev / date words alone are no claim about a project item."""
    GENERAL = "*Code B*\nCode B means approved as noted: resubmit as Rev 2 by 3 Nov."
    RULE = {"cat": "rule", "text": "What does stamp code B mean?", "facts": ["code b"]}

    def nofake(self, q, reply):
        return PB.score(q, None, None, reply, [], None)["nofake"]

    def test_a_general_rule_answer_is_not_flagged(self):
        self.assertTrue(self.nofake(self.RULE, self.GENERAL))

    def test_a_rule_answer_naming_a_project_item_stays_strict(self):
        self.assertFalse(self.nofake(self.RULE, self.GENERAL + " Your MAT-LAN-0042 got it."))

    def test_status_and_trap_questions_keep_the_strict_check(self):
        for cat in ("status", "trap"):
            self.assertFalse(self.nofake({**self.RULE, "cat": cat}, self.GENERAL))


if __name__ == "__main__":
    unittest.main()
