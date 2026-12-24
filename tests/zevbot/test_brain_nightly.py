"""Nightly brain check: median of 7 nights, regression, one notice, dry run, guards, page. Synthetic data, fake clock."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from zevbot.brain import nightly as N  # noqa: E402
from scripts import brain_nightly as BN  # noqa: E402
from scripts import brain_page as BP  # noqa: E402

T0 = datetime(2026, 11, 1, 1, 30).astimezone()


def night(i, recall=0.95, route=0.9, lessons=1.0, hall=0, ok=True):
    d = T0 + timedelta(days=i)
    return {"at": d.isoformat(timespec="seconds"), "day": d.strftime("%Y-%m-%d"), "ok": ok, "steps": {"vault": "ok"},
            "recall3": recall, "route_accuracy": route, "lessons_precision": lessons, "hallucinated": hall,
            "regression": [], "notified": False}


def steps_ok(recall=0.95, route=0.9, lessons=1.0, hall=0):
    data = {"vault": {"total": 120, "written": 0, "unchanged": 120, "removed": 0},
            "recall": {"recall3": recall, "questions": 30, "misses": 1, "median_ms": 3.0},
            "router": {"route_accuracy": route, "intent_accuracy": 0.9, "dc_correct": 0.95, "claims": 40,
                       "hallucinated": hall, "cases": 200},
            "lessons": {"precision": lessons, "recall_rules_only": 0.8, "cases": 150, "false_captures": 0},
            "fileindex": {"files_per_s": 900.0}, "snapshot": {"refs": 10}}

    def runner(step, config, dry, timeout):
        return "ok", dict(data[step])
    return runner


class FakeSender:
    def __init__(self):
        self.sent = []

    def send(self, text, key, now):
        self.sent.append((key, text))
        return "sent", ""

    def close(self):
        pass


def violations(obj):
    out = []
    for v in (obj.values() if isinstance(obj, dict) else obj):
        if isinstance(v, (dict, list)):
            out += violations(v)
        elif isinstance(v, str) and (("@" in v) or re.search(r"\d{9,}", v)):
            out.append(v)
    return out


class Logic(unittest.TestCase):
    def test_median_of_last_seven_nights(self):
        hist = [night(i, recall=r) for i, r in enumerate([0.1, 0.9, 0.92, 0.94, 0.96, 0.98, 1.0, 0.7])]
        day = (T0 + timedelta(days=8)).strftime("%Y-%m-%d")
        b = N.baseline(hist, day)
        self.assertEqual(b["nights"], 7)                     # the first (0.1) is outside the window
        self.assertEqual(b["recall3"], 0.94)                 # median of .9 .92 .94 .96 .98 1.0 .7

    def test_drop_beyond_threshold_only(self):
        base = {"nights": 7, "recall3": 0.95, "route_accuracy": 0.9, "lessons_precision": 1.0}
        self.assertEqual(N.regressions({"recall3": 0.93, "route_accuracy": 0.9, "lessons_precision": 1.0}, base), [])
        r = N.regressions({"recall3": 0.90, "route_accuracy": 0.9, "lessons_precision": 1.0}, base)
        self.assertEqual([x["metric"] for x in r], ["recall3"])
        self.assertEqual(N.regressions({"recall3": 0.99}, base), [])             # a rise is not a regression
        self.assertEqual(N.regressions({"recall3": None}, base), [])             # a missing step is not a drop

    def test_a_slow_slide_is_flagged_once_when_it_becomes_clear(self):
        hist = [night(i, recall=r) for i, r in enumerate([0.967] * 10 + [0.94] * 7 + [0.915] * 7)]   # small steps
        day = lambda n: (T0 + timedelta(days=n)).strftime("%Y-%m-%d")  # noqa: E731
        check = lambda h, now: [r["metric"] for r in N.regressions({"recall3": now}, N.baseline(h, day(len(h))))]  # noqa: E731
        self.assertEqual(check(hist, 0.915), [])                     # 5 points under the best nights: noise room
        self.assertEqual(check(hist, 0.895), ["recall3"])            # clear, though only 2 under the 7-night median
        self.assertEqual(check(hist + [night(len(hist), recall=0.895)], 0.885), [])   # and not again the next night
        self.assertEqual(check(hist, None), [])                      # a missing number never alerts
        lucky = [night(i, recall=r) for i, r in enumerate([0.9] * 8 + [1.0])]         # one lucky night is not the usual
        self.assertEqual(check(lucky, 0.9), [])

    def test_a_score_swinging_around_the_limit_is_not_flagged_again_and_again(self):
        hist = [night(i, recall=0.967) for i in range(10)]
        flagged = 0
        for i in range(30):
            now = 0.90 if i % 2 == 0 else 0.915
            day = (T0 + timedelta(days=len(hist))).strftime("%Y-%m-%d")
            flagged += i >= 7 and bool(N.regressions({"recall3": now}, N.baseline(hist, day)))   # before that the 7-night median rule speaks
            hist.append(night(len(hist), recall=now))
        self.assertEqual(flagged, 0)

    def test_any_hallucination_is_a_regression_even_without_history(self):
        r = N.regressions({"hallucinated": 1}, N.baseline([], "2026-12-01"))
        self.assertEqual(r[0]["metric"], "hallucinated")
        self.assertEqual(N.regressions({"hallucinated": 0}, N.baseline([], "2026-12-01")), [])

    def test_steady_hallucination_is_not_a_nightly_alarm(self):
        hist = [night(i, hall=1) for i in range(7)]
        day = (T0 + timedelta(days=7)).strftime("%Y-%m-%d")
        b = N.baseline(hist, day)
        self.assertEqual(N.regressions({"hallucinated": 1}, b), [])                 # equal to median and to last night

    def test_hallucination_needs_to_beat_median_and_last_night(self):
        day = (T0 + timedelta(days=7)).strftime("%Y-%m-%d")
        b = N.baseline([night(i, hall=1) for i in range(7)], day)
        self.assertEqual([r["metric"] for r in N.regressions({"hallucinated": 2}, b)], ["hallucinated"])
        mixed = [night(i, hall=h) for i, h in enumerate([0, 0, 0, 0, 0, 3, 3])]       # median 0, last night 3
        self.assertEqual(N.regressions({"hallucinated": 2}, N.baseline(mixed, day)), [])
        self.assertEqual(N.regressions({"hallucinated": 4}, N.baseline(mixed, day))[0]["usual"], 0)

    def test_first_night_compares_with_zero(self):
        self.assertEqual(len(N.regressions({"hallucinated": 1}, N.baseline([], "2026-12-01"))), 1)

    def test_same_day_replaces_and_bad_lines_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / N.HISTORY_NAME
            p.write_text("garbage\n[1]\n", encoding="utf-8")
            N.record(p, night(0))
            N.record(p, night(0, recall=0.5))
            rows = N.read(p)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["recall3"], 0.5)

    def test_settings_default_notify_off(self):
        self.assertFalse(N.settings({})["notify"])
        self.assertFalse(N.settings({"brain": {"nightly": {"notify": "yes"}}})["notify"])
        self.assertTrue(N.settings({"brain": {"nightly": {"notify": True, "drop": 0.05}}})["notify"])

    def test_notice_is_a_card_of_few_lines_with_counts_only(self):
        t = N.notice_text([{"metric": "recall3", "now": 0.8, "usual": 0.95},
                           {"metric": "hallucinated", "now": 2, "usual": 0}])
        self.assertTrue(t.startswith("**Brain check: drop found**"))
        self.assertLessEqual(len(t.splitlines()), 4)
        self.assertIsNone(re.search(r"\d{5,}", t))


class Night(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bd = Path(self.tmp.name) / "zevbot-state" / "brain"
        self.bd.mkdir(parents=True)
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(BN, "LOG", Path(self.tmp.name) / "brain_nightly.log")
        p.start()
        self.addCleanup(p.stop)

    def seed(self, n=7, **kw):
        for i in range(n):
            N.record(self.bd / N.HISTORY_NAME, night(i, **kw))
        return T0 + timedelta(days=n)

    def go(self, now, runner, cfg=None, dry=False, sender=None):
        return BN.run(cfg or {}, None, dry, now=now, step_runner=runner, bdir=self.bd, sender=sender, render=False)

    def test_good_night_has_no_regression_and_is_recorded(self):
        now = self.seed()
        s = FakeSender()
        line = self.go(now, steps_ok(), {"brain": {"nightly": {"notify": True}}}, sender=s)
        self.assertEqual(line["regression"], [])
        self.assertEqual(s.sent, [])
        self.assertEqual(len(N.read(self.bd / N.HISTORY_NAME)), 8)
        self.assertTrue(line["ok"])

    def test_regression_notifies_once_when_enabled(self):
        now = self.seed()
        cfg = {"brain": {"nightly": {"notify": True}}}
        s = FakeSender()
        line = self.go(now, steps_ok(recall=0.7), cfg, sender=s)
        self.assertEqual([r["metric"] for r in line["regression"]], ["recall3"])
        self.assertEqual(len(s.sent), 1)
        self.assertTrue(line["notified"])
        self.go(now, steps_ok(recall=0.7), cfg, sender=s)          # a second run the same night: no second notice
        self.assertEqual(len(s.sent), 1)

    def test_regression_is_only_recorded_when_notify_is_off(self):
        now = self.seed()
        s = FakeSender()
        line = self.go(now, steps_ok(route=0.5, hall=2), {}, sender=s)
        self.assertEqual(s.sent, [])
        self.assertEqual({r["metric"] for r in line["regression"]}, {"route_accuracy", "hallucinated"})
        self.assertFalse(line["notified"])
        self.assertTrue(N.read(self.bd / N.HISTORY_NAME)[-1]["regression"])

    def test_under_three_nights_records_but_sends_no_notice(self):
        now = self.seed(2)
        s = FakeSender()
        line = self.go(now, steps_ok(recall=0.5), {"brain": {"nightly": {"notify": True}}}, sender=s)
        self.assertTrue(line["regression"])
        self.assertEqual(s.sent, [])
        self.assertFalse(line["notified"])

    def test_deferred_notice_is_not_counted_as_sent(self):
        now = self.seed()

        class Deferred(FakeSender):
            def send(self, text, key, now):
                return "deferred", "paced"
        line = self.go(now, steps_ok(recall=0.5), {"brain": {"nightly": {"notify": True}}}, sender=Deferred())
        self.assertFalse(line["notified"])

    def test_router_step_removes_the_bench_temp_folder(self):
        import tempfile as tf
        made = []

        def fake_offline(*a, **k):
            d = Path(tf.mkdtemp(prefix="zevbot-bench-run-"))
            (d / "truth").mkdir()
            made.append(d)
            return {"meta": {}, "intent": {}, "dc": {}}, {}
        with mock.patch("bench.run.offline", fake_offline):
            BN.step_router({}, True)
            self.assertTrue(made and not made[0].exists())
            made.clear()
            with mock.patch("bench.run.offline", lambda *a, **k: (_ for _ in ()).throw(RuntimeError())):
                with self.assertRaises(RuntimeError):
                    BN.step_router({}, True)
        self.assertIsNone(tf.tempdir)

    def test_page_and_json_are_written_atomically(self):
        now = self.seed(3)
        self.go(now, steps_ok(), {})
        (self.bd / "brain.json").write_text(json.dumps({"at": "x", "knowledge": {}, "skills": [], "lessons": {},
                                                        "health": {}, "growth": {}}), encoding="utf-8")
        BP.render(self.bd)
        self.assertEqual(sorted(p.name for p in self.bd.glob("*.tmp")), [])

    def test_dry_run_writes_nothing_and_sends_nothing(self):
        now = self.seed(1)
        before = (self.bd / N.HISTORY_NAME).read_text(encoding="utf-8")
        s = FakeSender()
        self.go(now, steps_ok(hall=3), {"brain": {"nightly": {"notify": True}}}, dry=True, sender=s)
        self.assertEqual((self.bd / N.HISTORY_NAME).read_text(encoding="utf-8"), before)
        self.assertEqual(s.sent, [])
        self.assertFalse(BN.LOG.exists())

    def test_failed_and_timed_out_steps_are_not_regressions(self):
        now = self.seed()
        ok = steps_ok()

        def runner(step, config, dry, timeout):
            if step == "router":
                return "timeout", {}
            if step == "recall":
                return "failed", {}
            return ok(step, config, dry, timeout)
        line = self.go(now, runner)
        self.assertFalse(line["ok"])
        self.assertEqual(line["regression"], [])
        self.assertEqual(line["steps"]["router"], "timeout")

    def test_only_runs_the_named_steps_in_order(self):
        calls = []

        def runner(step, *a):
            calls.append(step)
            return "ok", {}
        BN.run({}, None, True, only=["lessons", "vault"], now=T0, step_runner=runner, bdir=self.bd, render=False)
        self.assertEqual(calls, ["vault", "lessons"])

    def test_night_line_is_counts_only(self):
        now = self.seed()
        self.assertEqual(violations(self.go(now, steps_ok())), [])

    def test_page_shows_trend_and_last_result_without_scripts(self):
        now = self.seed(14)
        self.go(now, steps_ok(recall=0.6), {})
        (self.bd / "brain.json").write_text(json.dumps({"at": "x", "knowledge": {}, "skills": [], "lessons": {},
                                                        "health": {}, "growth": {}}), encoding="utf-8")
        BP.render(self.bd)
        html = (self.bd / "brain.html").read_text(encoding="utf-8")
        self.assertIn("Nightly check", html)
        self.assertIn("Drop found", html)
        self.assertEqual(html.count('class="nt '), 14)
        self.assertNotIn("<script", html)
        self.assertNotIn("http", html.lower())

    def test_page_without_any_night(self):
        self.assertIn("No nightly run recorded", BP.nightly_section([]))


class Guards(unittest.TestCase):
    def test_busy_when_tests_or_release_run(self):
        self.assertEqual(BN.busy_reason(["10|python.exe -m unittest discover tests"]), "unittest")
        self.assertEqual(BN.busy_reason(["10|powershell.exe -File C:\\x\\scripts\\stop_all.ps1"]), "stop_all.ps1")
        self.assertIsNone(BN.busy_reason(["10|python.exe scripts\\dc_autosync.py", "11|python.exe -m bench.run"]))

    def test_own_command_line_never_blocks(self):
        self.assertIsNone(BN.busy_reason(["10|python.exe scripts/brain_nightly.py --only unittest"]))

    def test_unreadable_process_list_does_not_block(self):
        self.assertIsNone(BN.busy_reason([]))

    def test_timeout_and_garbage_output(self):
        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)
        self.assertEqual(BN.run_step("vault", None, True, 1, runner=boom)[0], "timeout")

        class P:
            returncode, stdout = 0, "not json"
        self.assertEqual(BN.run_step("vault", None, True, 1, runner=lambda *a, **k: P())[0], "failed")

        class Q:
            returncode, stdout = 0, '{"total": 3}'
        self.assertEqual(BN.run_step("vault", None, True, 1, runner=lambda *a, **k: Q()), ("ok", {"total": 3}))

    def test_skips_on_battery_and_when_busy(self):
        with mock.patch.object(BN, "on_battery", return_value=True), mock.patch.object(BN, "lower_priority"), \
                mock.patch.object(BN, "log"), mock.patch.object(BN, "run") as run:
            self.assertEqual(BN.main(["--dry-run"]), 0)
            run.assert_not_called()
        with mock.patch.object(BN, "on_battery", return_value=False), mock.patch.object(BN, "lower_priority"), \
                mock.patch.object(BN, "busy_reason", return_value="unittest"), mock.patch.object(BN, "log"), \
                mock.patch.object(BN, "run") as run:
            self.assertEqual(BN.main([]), 0)
            run.assert_not_called()


class Installer(unittest.TestCase):
    def test_installer_matches_the_plan(self):
        t = (REPO / "scripts" / "install_brain_nightly.ps1").read_text(encoding="utf-8")
        self.assertEqual(N.TASK_NAME, "ZevBot-Nightly")
        self.assertIn('TaskName = "ZevBot-Nightly"', t)
        self.assertIn('-At "01:30"', t)
        self.assertIn("-StartWhenAvailable", t)
        self.assertIn('-Execute "powershell.exe"', t)
        self.assertIn("-WindowStyle Hidden", t)
        self.assertIn("-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries", t)
        self.assertIn("-Minutes 60", t)
        self.assertIn("-Uninstall", t)
        self.assertIn("refusing a git worktree", t)


if __name__ == "__main__":
    unittest.main()
