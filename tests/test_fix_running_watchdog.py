"""M29 / M30: time limits, unknown is never down, PC off only when it was, frozen bot by heartbeat. Fakes and temp
folders; the only processes started are this test's own children."""
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zevbot import watchdog as W

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
PS = shutil.which("powershell.exe")
NOW = 2_000_000.0
UP = {"connected": True, "logged_in": True}


class Rounds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.st, self.s, self.restarts = W.new_state(), W.settings({}), []

    def round(self, now, probe, power=(0.0, 0.0), **kw):
        d = W.run_round(self.st, self.s, lambda: probe, lambda k: self.restarts.append(k) or 0, lambda: None,
                        lambda m: None, now, self.dir / "alert.txt", self.dir / "s.db", self.dir / "i.db", 100,
                        power=power, **kw)
        return d.action, d.detail

    def ok(self, beat=None):
        return W.Probe(True, True, UP, beat=beat)


class Unknown(Rounds):
    def test_slow_probe_restarts_nothing_and_leaves_no_pc_off(self):
        self.round(NOW, self.ok())
        for i in range(1, 20):                                   # 95 min of probes that do not answer
            self.assertEqual(self.round(NOW + i * 300, W.Probe(None, None, None))[0], "unknown")
        self.assertEqual(self.round(NOW + 6000, self.ok())[0], "ok")
        self.assertEqual((self.restarts, self.st["incident"], self.st["pending"]), ([], None, []))

    def test_probe_timeout_is_unknown(self):
        slow = mock.Mock(side_effect=subprocess.TimeoutExpired("probe", 90))
        with mock.patch.object(W, "run_ps", slow):
            p = W.real_probe(self.dir)
        self.assertEqual((p.bridge_alive, p.pilot_alive), (None, None))

    def test_unknown_pilot_is_not_restarted_but_a_dead_bridge_is(self):
        self.assertEqual(self.round(NOW, W.Probe(True, None, UP))[0], "unknown")
        self.assertEqual(self.round(NOW + 300, W.Probe(False, None, None))[0], "restart")


class PcOff(Rounds):
    def test_blocked_rounds_with_the_pc_on_are_not_pc_off(self):
        self.round(NOW, self.ok(), power=(NOW - 9000, 100.0))
        self.round(NOW + 4380, self.ok(), power=(NOW - 9000, 100.0))     # 73 min with no round (23 Dec)
        self.assertEqual((self.st["incident"], self.st["pending"]), (None, []))

    def test_sleep_or_boot_in_the_gap_is_pc_off(self):
        for power in ((NOW - 9000, 100.0 + 4000), (NOW + 4000, 5.0)):
            self.st = W.new_state()
            self.round(NOW, self.ok(), power=(NOW - 9000, 100.0))
            self.round(NOW + 4380, self.ok(), power=power)
            self.assertEqual([p["type"] for p in self.st["pending"]], ["recovered"], power)


class Frozen(Rounds):
    def test_silent_heartbeat_restarts_after_a_long_silence_only(self):
        acts = [self.round(NOW + i * 300, self.ok(beat=NOW)) for i in range(5)]
        self.assertEqual({a for a, _ in acts[:4]}, {"ok"})          # up to 15 min of silence: left alone
        self.assertEqual(acts[4], ("restart", "frozen"))
        self.assertEqual(self.restarts, ["frozen"])

    def test_fresh_heartbeat_is_never_frozen(self):
        for i in range(20):                                         # a long job: the heartbeat thread keeps beating
            self.assertEqual(self.round(NOW + i * 300, self.ok(beat=NOW + i * 300 - 20))[0], "ok")

    def test_old_heartbeat_right_after_wake_is_left_alone(self):
        self.round(NOW, self.ok(beat=NOW), power=(NOW - 9000, 0.0))
        for i in range(4):                                          # slept 2 h: the silence starts at the wake
            a = self.round(NOW + 7200 + i * 300, self.ok(beat=NOW), power=(NOW - 9000, 7000.0))
            self.assertEqual(a[0], "ok", i)

    def test_no_heartbeat_judgement_while_the_bridge_is_down(self):
        down = W.Probe(True, True, {"connected": False, "logged_in": True}, beat=NOW - 9000)
        self.assertEqual(self.round(NOW, down)[0], "watch")
        self.assertEqual(self.round(NOW + 300, self.ok(beat=NOW - 9000))[0], "ok")

    def test_beat_is_read_from_the_inbox_db(self):
        c = sqlite3.connect(self.dir / "i.db")
        c.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT INTO meta VALUES ('last_alive', ?)", (repr(NOW - 5000),))
        c.commit()
        c.close()
        self.assertEqual(W.read_beat(self.dir / "i.db"), NOW - 5000)

    def test_frozen_stops_hard_then_starts(self):
        calls = []
        with mock.patch.object(W, "run_ps", lambda s, a, t: calls.append((s.name, a, t)) or (0, "")):
            W.real_restart(self.dir, "frozen", lambda m: None)
        self.assertEqual([c[0] for c in calls], ["stop_all.ps1", "start_all.ps1"])
        self.assertIn("-Hard", calls[0][1])


class NeverKillAWorkingBot(Rounds):
    """Review item 1: the silence count starts again whenever the heartbeat moved or was not watched."""

    def test_start_after_a_long_stop_bot(self):
        self.round(NOW, self.ok(beat=NOW - 10))
        for i in range(1, 25):                                       # 2 h switched off on purpose
            self.round(NOW + i * 300, W.Probe(False, False, None, stop_bot=True))
        # started again: alive and connected, the first beat not written yet
        self.assertEqual(self.round(NOW + 25 * 300, self.ok(beat=NOW - 10))[0], "ok")
        self.assertEqual(self.restarts, [])

    def test_clock_jump(self):
        self.round(NOW, self.ok(beat=NOW - 10))
        self.assertEqual(self.round(NOW + 1500, self.ok(beat=NOW + 270))[0], "ok")   # the clock stepped 20 min

    def test_standby_windows_does_not_count(self):
        self.round(NOW, self.ok(beat=NOW - 10))
        self.assertEqual(self.round(NOW + 1500, self.ok(beat=NOW - 10))[0], "ok")
        self.assertEqual(self.restarts, [])

    def test_bridge_back_after_a_long_outage(self):
        self.round(NOW, self.ok(beat=NOW - 10))
        down = W.Probe(True, True, {"connected": False, "logged_in": True}, beat=NOW - 10, net_up=False)
        for i in range(1, 8):
            self.round(NOW + i * 300, down)
        self.assertEqual(self.round(NOW + 2400, self.ok(beat=NOW - 10))[0], "ok")


class Limits(Rounds):
    def test_a_round_fits_well_inside_the_task_limit(self):
        src = (SCRIPTS / "install_autostart.ps1").read_text(encoding="utf-8")
        line = next(ln for ln in src.splitlines() if ln.startswith("$s2"))
        limit = 60 * int(re.search(r"-Minutes (\d+)", line).group(1))
        self.assertLessEqual(limit, 600)
        self.assertLess(sum(W.STEP_LIMITS_S.values()), limit - 30)

    @unittest.skipUnless(PS, "powershell not available")
    def test_run_ps_times_out_although_a_child_of_the_script_lives_on(self):
        script = self.dir / "slow.ps1"
        script.write_text("$p = Start-Process -FilePath '%s' -ArgumentList '-c','\"import time;time.sleep(25)\"' "
                          "-WindowStyle Hidden -RedirectStandardError '%s' -PassThru\nStart-Sleep 25\n"
                          % (sys.executable, self.dir / "e.txt"))
        t = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            W.run_ps(script, [], 8)
        self.assertLess(time.monotonic() - t, 20)

    @unittest.skipUnless(PS, "powershell not available")
    def test_hung_panel_step_is_cut_off(self):
        scripts = self.dir / "scripts"
        scripts.mkdir()
        for n in ("watchdog.ps1", "_boot_common.ps1"):
            shutil.copy(SCRIPTS / n, scripts / n)
        (scripts / "start_panel.ps1").write_text("param([string]$Python = '')\nStart-Sleep 60\n")
        fake = self.dir / "py.cmd"
        fake.write_text("@exit /b 0\n")
        t = time.monotonic()
        p = subprocess.run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(scripts / "watchdog.ps1"),
                            "-Python", str(fake), "-PanelLimitSec", "3"], capture_output=True, timeout=50)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertLess(time.monotonic() - t, 30)


@unittest.skipUnless(PS, "powershell not available")
class ProcessQuery(unittest.TestCase):
    """M30: Test-PilotAlive against this test's own child python, with the process query faked to fail."""

    def state_of(self, override=""):
        child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)", "-m", "zevbot.pilot"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        cmd = (f". '{SCRIPTS / '_boot_common.ps1'}'; {override}"
               f"$r = Test-PilotAlive $null {child.pid}; if ($null -eq $r) {{ 'R=unknown' }} else {{ \"R=$r\" }}")
        p = subprocess.run([PS, "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=60)
        return p.stdout.strip()

    def test_failed_query_is_unknown_not_dead(self):
        self.assertEqual(self.state_of("function Get-CimInstance { throw 'busy' }; "), "R=unknown")
        self.assertEqual(self.state_of("function Get-Process { throw 'busy' }; "), "R=unknown")

    def test_a_gone_process_is_dead(self):
        cmd = f". '{SCRIPTS / '_boot_common.ps1'}'; \"R=$(Test-PilotAlive $null 999999)\""
        p = subprocess.run([PS, "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.stdout.strip(), "R=False")
        self.assertEqual(self.state_of(), "R=True")

    def test_start_all_never_starts_a_copy_on_unknown(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        (repo / "config.local.json").write_text(json.dumps({"bridge": {"host": "127.0.0.1", "port": 18080}}))
        scripts = repo / "scripts"
        scripts.mkdir()
        shutil.copy(SCRIPTS / "start_all.ps1", scripts / "start_all.ps1")
        common = (SCRIPTS / "_boot_common.ps1").read_text(encoding="utf-8")
        (scripts / "_boot_common.ps1").write_text(
            common + "\nfunction Test-BridgeAlive { $true }\nfunction Test-PilotAlive { $null }\n", encoding="utf-8")
        p = subprocess.run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(scripts / "start_all.ps1"),
                            "-DryRun", "-Repo", str(repo)], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)
        self.assertNotIn("start pilot", p.stdout)


class BackupStep(Rounds):
    def test_off_by_default_daily_when_on_and_one_alert_after_three_days(self):
        runs, status = [], self.dir / "b.json"
        self.round(NOW, self.ok())
        self.assertNotIn("backup", self.st)

        def at(hours):
            self.round(NOW + hours * 3600, self.ok(), backup_fn=lambda: runs.append(hours), backup_status=status)
            return [p["type"] for p in self.st["pending"]].count("backup_stale")

        self.assertEqual(at(0), 0)
        self.assertEqual(at(1), 0)
        self.assertEqual(at(25), 0)
        self.assertEqual(runs, [0, 1, 25])
        self.assertEqual(at(73), 1)
        self.assertEqual(at(98), 1)
        status.write_text(json.dumps({"last_ok": NOW + 99 * 3600, "error": ""}))
        self.assertEqual(at(100), 0)                     # a good run drops the waiting alert

    def test_a_failed_backup_is_tried_again_after_an_hour(self):
        runs, status = [], self.dir / "b.json"

        def at(minutes, ok):
            now = NOW + minutes * 60
            self.round(now, self.ok(), backup_status=status, backup_fn=lambda: (
                runs.append(minutes), status.write_text(json.dumps(
                    {"last_try": now, "error": "", "last_ok": now} if ok else
                    {"last_try": now, "error": "drive missing"}))))

        for minutes, ok in ((0, False), (30, False), (65, True), (130, True), (1500, True), (1510, True)):
            at(minutes, ok)
        self.assertEqual(runs, [0, 65, 1510])


if __name__ == "__main__":
    unittest.main()
