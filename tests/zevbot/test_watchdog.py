"""Watchdog (zevbot.watchdog): restart policy, owner alerts, scanners, outbox wiring.

Fakes only: no process is started or stopped and no real bridge is contacted (the outbox wiring test uses the
loopback stub bridge). Incident 13 Nov 2026: the PC was powered off at 08:44 and back at 09:12; nothing
restarted the bot and nobody was told (see bench/live/LESSONS.md).
"""
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot import watchdog as wd
from zevbot.state import StateStore
from zevbot.watchdog import AlertBook, Decision, Probe, Supervisor

from tests.zevbot.helpers import BOT, OWNER, SECOND, ZevbotTestCase, make_whatsapp_db

MIN = 60.0
T0 = 1_800_000_000.0
UP = dict(bridge_alive=True, pilot_alive=True, health={"connected": True, "logged_in": True})


def probe(**over) -> Probe:
    d = dict(UP)
    d.update(over)
    return Probe(**d)


class FakeSender:
    def __init__(self, results=None, cap_free=True):
        self.results = list(results or [])   # statuses to return, then "sent"
        self.cap = cap_free
        self.sent = []                       # (text, key)

    def cap_free(self, now):
        return self.cap

    def send(self, text, key, now):
        r = self.results.pop(0) if self.results else ("sent", "")
        self.sent.append((text, key, r[0]))
        return r


class Harness:
    """Runs rounds of the real run_round with fakes. Probe and restart outcome are scripted per round."""

    def __init__(self, tmp: Path, **settings):
        self.tmp = tmp
        self.st = wd.new_state()
        self.s = {**wd.DEFAULTS, **settings}
        self.s["cooldown_s"] = {**wd.DEFAULTS["cooldown_s"], **settings.get("cooldown_s", {})}
        self.alert_file = tmp / "logs" / "watchdog_alert.txt"
        self.needs_qr_file = tmp / "state" / "needs_qr"
        self.state_db = tmp / "pilot_state.db"
        self.inbox_db = tmp / "inbox.db"
        self.lines = []
        self.restarts = []
        self.restart_code = 0
        self.sender = FakeSender()
        self.now = T0
        self.power = (0.0, 0.0)                              # (last boot, seconds asleep since then)

    def off(self, minutes):
        """The PC slept for this long before the next round."""
        self.power = (self.power[0], self.power[1] + minutes * 60)

    def log(self, msg):
        self.lines.append(msg)

    def round(self, p: Probe, advance: float = 5 * MIN, dry_run=False) -> Decision:
        self.now += advance

        def restart(kind):
            self.restarts.append(kind)
            return self.restart_code

        return wd.run_round(self.st, self.s, lambda: p, restart, lambda: self.sender, self.log, self.now,
                            self.alert_file, self.state_db, self.inbox_db, daily_cap=250, dry_run=dry_run,
                            needs_qr_file=self.needs_qr_file, power=self.power)

    def alerts(self, kind=None):
        return [t for t, k, st in self.sender.sent if st == "sent" and (kind is None or f":{kind}:" in k)]


class WDCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.h = Harness(self.tmp)

    def tearDown(self):
        self._td.cleanup()


class TestSupervision(WDCase):
    def test_healthy_bot_is_left_alone(self):
        for _ in range(5):
            self.assertEqual(self.h.round(probe()).action, "ok")
        self.assertEqual(self.h.restarts, [])
        self.assertEqual(self.h.sender.sent, [])

    def test_dead_pilot_restarted_then_one_recovered_alert(self):
        self.h.round(probe())
        d = self.h.round(probe(pilot_alive=False))
        self.assertEqual((d.action, d.detail), ("restart", "start"))
        self.assertEqual(self.h.restarts, ["start"])
        for _ in range(4):                                   # back up: exactly one message, ever
            self.h.round(probe())
        self.assertEqual(len(self.h.alerts("recovered")), 1)
        self.assertIn("the bot program stopped", self.h.alerts()[0])
        self.assertEqual(len(self.h.sender.sent), 1)

    def test_dead_bridge_and_pilot_one_restart_call(self):
        d = self.h.round(probe(bridge_alive=False, pilot_alive=False, health=None))
        self.assertEqual(d.action, "restart")
        self.assertEqual(self.h.restarts, ["start"])          # start_all starts bridge first, then pilot

    def test_exponential_backoff_between_restarts(self):
        self.h.restart_code = 4                              # bridge never gets ready
        dead = probe(bridge_alive=False, health=None)
        acts = []
        # rounds every 5 min: attempt at 0, wait 5 -> 5, wait 10 -> 15, wait 20 -> 35
        for _ in range(8):
            acts.append(self.h.round(dead).action)
        self.assertEqual(acts[:8], ["restart", "restart", "wait", "restart", "wait", "wait", "wait", "restart"])
        gaps = [b - a for a, b in zip(self.h.st["restarts"], self.h.st["restarts"][1:])]
        self.assertEqual(gaps, [5 * MIN, 10 * MIN, 20 * MIN])

    def test_never_a_tight_loop_even_with_frequent_rounds(self):
        self.h.restart_code = 4
        dead = probe(pilot_alive=False)
        self.h.round(dead, advance=0)
        for _ in range(100):                                 # a round every 6 s for 10 min
            self.h.round(dead, advance=6)
        self.assertLessEqual(len(self.h.restarts), 2)

    def test_gives_up_after_max_restarts_and_alerts_once(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        acts = [self.h.round(dead, advance=20 * MIN).action for _ in range(10)]
        self.assertEqual(acts.count("restart"), 4)
        self.assertIn("gave_up", acts)
        self.assertEqual(acts[-1], "idle")
        self.assertTrue(self.h.alert_file.exists())
        # the bridge is down, so the gave_up alert cannot go out yet: it waits, it is not repeated
        self.assertEqual(self.h.sender.sent, [])
        self.assertEqual([p["type"] for p in self.h.st["pending"]], ["gave_up"])

    def test_gave_up_alert_goes_out_when_bridge_is_up_but_pilot_keeps_dying(self):
        self.h.restart_code = 5
        dead = probe(pilot_alive=False)                      # bridge healthy: the outbox can still send
        for _ in range(8):
            self.h.round(dead, advance=30 * MIN)
        self.assertEqual(len(self.h.alerts("gave_up")), 1)
        self.assertIn("gave up after 4 tries", self.h.alerts("gave_up")[0])
        self.assertEqual(len(self.h.restarts), 4)

    def test_deleting_alert_file_allows_restarts_again(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        for _ in range(6):
            self.h.round(dead, advance=20 * MIN)
        n = len(self.h.restarts)
        self.assertEqual(self.h.round(dead, advance=60 * MIN).action, "idle")
        self.h.alert_file.unlink()
        self.assertEqual(self.h.round(dead).action, "restart")
        self.assertEqual(len(self.h.restarts), n + 1)

    def test_recovery_after_give_up_sends_one_message_not_two(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        for _ in range(6):
            self.h.round(dead, advance=20 * MIN)
        self.h.round(probe())                                # owner fixed it by hand
        self.h.round(probe())
        self.assertEqual(len(self.h.sender.sent), 1)
        self.assertIn("had given up", self.h.alerts("recovered")[0])
        self.assertEqual(self.h.st["pending"], [])

    def test_crash_loop_across_incidents_still_hits_the_budget(self):
        # pilot dies again 5 min after every restart: incidents close and reopen, the global budget still holds
        self.h.restart_code = 0
        for _ in range(12):
            self.h.round(probe(pilot_alive=False))
            self.h.round(probe())
        self.assertLessEqual(len(self.h.restarts), 4)

    def test_stop_bot_means_do_nothing(self):
        self.h.round(probe(pilot_alive=False))
        d = self.h.round(probe(pilot_alive=False, bridge_alive=False, health=None, stop_bot=True))
        self.assertEqual(d.action, "idle")
        self.assertEqual(self.h.restarts, ["start"])
        self.assertIsNone(self.h.st["incident"])

    def test_logged_out_is_never_restarted(self):
        lo = probe(health={"connected": False, "logged_in": False}, needs_qr=True)   # explicit signal only
        for _ in range(5):
            self.assertEqual(self.h.round(lo).action, "idle")
        self.assertEqual(self.h.restarts, [])
        self.assertEqual([p["type"] for p in self.h.st["pending"]], ["gave_up"])
        self.assertIn("QR", self.h.st["pending"][0]["text"])
        self.assertEqual(self.h.round(probe(bridge_alive=False, health=None, needs_qr=True)).action, "idle")
        self.assertEqual(self.h.restarts, [])

    def test_unhealthy_bridge_gets_grace_then_one_bounce(self):
        hung = probe(health={"connected": False, "logged_in": True})
        acts = [self.h.round(hung).action for _ in range(3)]
        self.assertEqual(acts, ["watch", "watch", "watch"])  # 0, 5, 10 min: whatsmeow reconnects by itself
        d = self.h.round(hung)                               # 15 min
        self.assertEqual((d.action, d.detail), ("restart", "bounce"))
        self.h.round(probe(health=None))                     # unreachable while alive counts as unhealthy too
        self.assertEqual(self.h.restarts, ["bounce"])

    def test_short_unhealthy_blip_is_not_an_outage(self):
        self.h.round(probe(health={"connected": False, "logged_in": True}))
        self.h.round(probe())
        self.assertEqual(self.h.sender.sent, [])
        self.assertIsNone(self.h.st["incident"])

    def test_start_all_busy_or_stop_bot_is_not_counted(self):
        for code in wd.NOT_AN_ATTEMPT:
            self.h.restart_code = code
            self.h.round(probe(pilot_alive=False))
        self.assertEqual(self.h.st["restarts"], [])

    def test_dry_run_restarts_nothing_sends_nothing_writes_nothing(self):
        self.h.restart_code = 4
        for _ in range(6):
            self.h.round(probe(bridge_alive=False, health=None), advance=20 * MIN, dry_run=True)
        self.assertEqual(self.h.restarts, [])
        self.assertEqual(self.h.sender.sent, [])
        self.assertFalse(self.h.alert_file.exists())
        self.assertTrue(any("DRY RUN: would run start_all.ps1" in ln for ln in self.h.lines))


class TestFableRound1(WDCase):
    """Fable review of 91f61db: transient logout, stale grace after sleep, stale lock after power-off."""

    def test_one_round_of_logged_in_false_is_not_a_logout(self):
        # whatsmeow clears logged_in on any stream error until it reconnects
        blip = probe(health={"connected": False, "logged_in": False})
        d = self.h.round(blip)
        self.assertNotEqual(d.action, "idle")
        self.assertEqual(self.h.st["pending"], [])
        self.assertFalse(self.h.alert_file.exists())
        self.h.round(probe())
        self.assertEqual(self.h.st["pending"], [])
        self.assertEqual(self.h.sender.sent, [])

    def test_long_503_is_a_connection_problem_not_a_logout(self):
        # Fable round 2: whatsmeow clears logged_in on a 503 stream error until it reconnects; a reconnect that
        # takes longer than 10 min must still be handled as a wedged connection (grace, bounce, backoff)
        self.h.restart_code = 4
        e503 = probe(health={"connected": False, "logged_in": False})
        acts = [self.h.round(e503).action for _ in range(6)]        # 0..25 min
        self.assertEqual(acts[:3], ["watch", "watch", "watch"])
        self.assertIn("restart", acts)
        self.assertEqual(self.h.restarts[0], "bounce")
        self.assertFalse(any("QR" in p["text"] for p in self.h.st["pending"]))
        for _ in range(12):                                         # keeps failing: backoff, then give up
            self.h.round(e503, advance=20 * MIN)
        self.assertLessEqual(len(self.h.restarts), 4)
        self.assertTrue(self.h.alert_file.exists())
        self.assertIn("auto-restart gave up", self.h.st["pending"][0]["text"])

    def test_wedged_bridge_is_bounced_again_when_rounds_are_far_apart(self):
        # rounds 20 min apart (missed runs) must not reset the grace timer every round
        self.h.restart_code = 4
        hung = probe(health={"connected": False, "logged_in": True})
        for _ in range(8):
            self.h.round(hung, advance=20 * MIN)
        self.assertGreaterEqual(len(self.h.restarts), 2)

    def test_bridge_log_logout_marker_sets_needs_qr(self):
        lo = probe(health={"connected": False, "logged_in": False}, logout_marker=True)
        d = self.h.round(lo)
        self.assertEqual(d.action, "idle")
        self.assertEqual(self.h.restarts, [])
        self.assertTrue(self.h.needs_qr_file.exists())              # start_all / status see it too
        self.assertIn("QR", self.h.st["pending"][0]["text"])

    def test_needs_qr_is_ignored_while_the_bridge_is_healthy(self):
        self.assertEqual(self.h.round(probe(needs_qr=True)).action, "ok")
        self.assertEqual(self.h.st["pending"], [])

    def test_transient_logout_with_dead_pilot_still_restarts_the_pilot(self):
        d = self.h.round(probe(pilot_alive=False, health={"connected": False, "logged_in": False}))
        self.assertEqual((d.action, d.detail), ("restart", "start"))
        self.assertEqual(self.h.restarts, ["start"])

    def test_pilot_restarted_even_while_logged_out(self):
        # bridge process alive but logged out (QR needed): the pilot is restarted on its own; start_all leaves a
        # running bridge alone
        lo = probe(pilot_alive=False, health={"connected": False, "logged_in": False}, needs_qr=True)
        d = self.h.round(lo)
        self.assertEqual((d.action, d.detail), ("restart", "start"))
        self.assertFalse(self.h.alert_file.exists())
        self.assertIn("QR", self.h.st["pending"][0]["text"])

    def test_logged_out_with_dead_bridge_is_never_restarted(self):
        # start_all would clear needs_qr and start the logged-out bridge: never
        lo = probe(bridge_alive=False, pilot_alive=False, health=None, needs_qr=True)
        for _ in range(3):
            self.assertEqual(self.h.round(lo).action, "idle")
        self.assertEqual(self.h.restarts, [])

    def test_unhealthy_since_does_not_survive_a_sleep(self):
        hung = probe(health={"connected": False, "logged_in": True})
        self.h.round(hung)                                   # unhealthy, then the PC sleeps for 2 h
        d = self.h.round(hung, advance=2 * 3600)
        self.assertEqual(d.action, "watch")                  # a fresh grace period, no instant bounce
        self.assertEqual(self.h.restarts, [])

    def test_lock_left_by_a_dead_process_is_taken_over(self):
        p = self.tmp / "state" / "watchdog.lock"
        p.parent.mkdir(parents=True)
        p.write_text("999999")                              # left by a round killed by a power-off
        with wd.Lock(p, pid_alive=lambda pid: False) as lk:
            self.assertTrue(lk.held)

    def test_lock_from_before_the_last_boot_is_taken_over(self):
        p = self.tmp / "state" / "watchdog.lock"
        p.parent.mkdir(parents=True)
        p.write_text("1234")
        with wd.Lock(p, pid_alive=lambda pid: True, boot_time=lambda: p.stat().st_mtime + 60) as lk:
            self.assertTrue(lk.held)                         # the PID was reused after the reboot

    def test_lock_of_a_live_round_is_respected(self):
        p = self.tmp / "state" / "watchdog.lock"
        p.parent.mkdir(parents=True)
        p.write_text("1234")
        with wd.Lock(p, pid_alive=lambda pid: True, boot_time=lambda: 0.0) as lk:
            self.assertFalse(lk.held)
        self.assertTrue(p.exists())                          # never deleted by the round that did not own it

    def test_lock_records_our_pid_and_real_pid_check_works(self):
        import os
        p = self.tmp / "state" / "watchdog.lock"
        with wd.Lock(p) as lk:
            self.assertTrue(lk.held)
            self.assertEqual(p.read_text().strip(), str(os.getpid()))
        self.assertTrue(wd.pid_alive(os.getpid()))
        self.assertFalse(wd.pid_alive(0))


class TestLogoutSignal(WDCase):
    """Fable round 3: the ONLY logout signal is the patched bridge's store/LOGGED_OUT (whatsmeow events.LoggedOut or
    a QR pairing request), reported by probe.ps1 as logged_out. Log text is never read."""

    def probe_with(self, j, log_text=""):
        import json
        from unittest import mock
        logs = self.tmp / "logs"
        logs.mkdir(exist_ok=True)
        (logs / "bridge.log").write_text(log_text, encoding="utf-8")
        base = {"bridge_alive": True, "pilot_alive": True, "stop_bot": False, "needs_qr": False,
                "logged_out": False, "port": 0}
        base.update(j)
        with mock.patch.object(wd, "run_ps", return_value=(0, json.dumps(base))):
            return wd.real_probe(self.tmp)

    def test_marker_file_from_probe_is_the_logout_signal(self):
        p = self.probe_with({"logged_out": True})
        self.assertTrue(p.logout_marker)
        self.assertTrue(p.logged_out)

    def test_startup_not_logged_in_notice_is_not_a_logout(self):
        # main.go:4840 also prints this on a PAIRED bridge when a stream error hits right after start
        p = self.probe_with({}, "Starting WhatsApp client...\n"
                                "Skipping startup backfill: not logged in (scan the QR code to pair)\n"
                                "Device logged out, please scan QR code to log in again\n")
        self.assertFalse(p.logout_marker)
        self.assertFalse(p.logged_out)

    def test_after_that_notice_503s_stay_connection_problems(self):
        self.h.restart_code = 4
        p = probe(health={"connected": False, "logged_in": False})        # no marker
        acts = [self.h.round(p).action for _ in range(5)]
        self.assertNotIn("idle", acts)
        self.assertIn("restart", acts)
        self.assertFalse(self.h.needs_qr_file.exists())

    def test_old_probe_output_without_the_field_is_not_a_logout(self):
        import json
        from unittest import mock
        out = json.dumps({"bridge_alive": True, "pilot_alive": True, "stop_bot": False, "needs_qr": False,
                          "port": 0})
        with mock.patch.object(wd, "run_ps", return_value=(0, out)):
            self.assertFalse(wd.real_probe(self.tmp).logout_marker)


class TestStaleMarker(WDCase):
    """Fable round 4: a LOGGED_OUT marker while whatsmeow's store holds the paired device is stale (a real logout
    deletes the device row) and must never keep the bot down."""

    def setUp(self):
        super().setUp()
        self.marker = self.tmp / "bridge_data" / "store" / "LOGGED_OUT"
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text("events.LoggedOut x\n")
        self.needs = self.tmp / "state" / "needs_qr"
        self.needs.parent.mkdir(parents=True)
        self.needs.write_text("x")

    def test_paired_store_clears_marker_and_needs_qr(self):
        self.assertTrue(wd.clear_stale_marker(self.tmp, self.h.log, lambda d: ("000000000000@s.whatsapp.net", "ok")))
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.needs.exists())
        self.assertFalse(any("000000000000" in ln for ln in self.h.lines))

    def test_unpaired_store_keeps_the_marker(self):
        self.assertFalse(wd.clear_stale_marker(self.tmp, self.h.log, lambda d: (None, "linked_device_rows:0")))
        self.assertTrue(self.marker.exists())
        self.assertTrue(self.needs.exists())

    def test_dry_run_reports_but_keeps_files(self):
        self.assertTrue(wd.clear_stale_marker(self.tmp, self.h.log, lambda d: ("000000000000@s.whatsapp.net", "ok"),
                                              dry_run=True))
        self.assertTrue(self.marker.exists())

    def test_probe_with_stale_marker_and_paired_store_is_not_logged_out(self):
        import json
        from unittest import mock
        out = json.dumps({"bridge_alive": False, "pilot_alive": False, "stop_bot": False, "needs_qr": False,
                          "logged_out": True, "port": 0})
        with mock.patch.object(wd, "run_ps", return_value=(0, out)), \
                mock.patch("zevbot.bridge.read_linked_account", return_value=("000000000000@s.whatsapp.net", "ok")):
            p = wd.real_probe(self.tmp)
        self.assertFalse(p.logout_marker)
        self.assertFalse(self.marker.exists())

    def test_cli_flag_clears_only(self):
        from unittest import mock
        with mock.patch("zevbot.bridge.read_linked_account", return_value=("000000000000@s.whatsapp.net", "ok")), \
                mock.patch("builtins.print"):
            self.assertEqual(wd.main(["--repo", str(self.tmp), "--clear-stale-marker"]), 0)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.tmp / "logs").exists())       # no round ran


class TestTokenRefused(WDCase):
    def test_a_refused_token_is_written_to_the_alert_file_once(self):
        self.h.round(probe(auth_refused=True))
        self.h.round(probe(auth_refused=True))
        text = self.h.alert_file.read_text()
        self.assertEqual(text.count("bridge_token"), 1)
        self.assertEqual(self.h.restarts, [])

    def test_the_probe_tries_the_token(self):
        import json
        from unittest import mock
        out = json.dumps({"bridge_alive": True, "pilot_alive": True, "stop_bot": False, "needs_qr": False,
                          "port": 1})
        ok = {"connected": True, "logged_in": True}
        from zevbot.bridge import BridgeClient, BridgeError

        def health(client):
            if client.data_dir is not None:
                raise BridgeError("health_refused:http_401")
            return ok

        with mock.patch.object(wd, "run_ps", return_value=(0, out)), \
                mock.patch.object(BridgeClient, "health", health):
            p = wd.real_probe(self.tmp, data_dir=self.tmp / "bridge_data")
        self.assertTrue(p.auth_refused)
        self.assertEqual(p.health, ok)


class TestIncident13Nov(WDCase):
    """PC powered off 08:44, logged on 09:12, bot restarted by hand 09:46: the gap itself is an outage."""

    def test_pc_off_gap_then_healthy_sends_one_recovered_alert(self):
        self.h.round(probe())
        self.h.off(88)
        self.h.round(probe(), advance=88 * MIN)              # no round for 88 min, bot fine again afterwards
        self.assertEqual(len(self.h.alerts("recovered")), 1)
        self.assertIn("the PC was off or asleep", self.h.alerts()[0])

    def test_pc_off_gap_then_dead_bot_is_restarted_and_reported_once(self):
        self.h.round(probe())
        self.h.off(30)
        d = self.h.round(probe(bridge_alive=False, pilot_alive=False, health=None), advance=30 * MIN)
        self.assertEqual(d.action, "restart")
        self.h.round(probe())
        self.assertEqual(len(self.h.sender.sent), 1)
        self.assertIn("the PC was off or asleep", self.h.alerts()[0])

    def test_short_sleep_is_not_reported(self):
        self.h.round(probe())
        self.h.round(probe(), advance=12 * MIN)              # Modern Standby naps (5-10 min) seen that morning
        self.assertEqual(self.h.sender.sent, [])

    def test_first_ever_round_reports_nothing(self):
        self.h.round(probe(), advance=0)
        self.assertEqual(self.h.sender.sent, [])


class TestAlertRules(WDCase):
    def test_cooldown_suppresses_a_second_recovered_alert(self):
        for _ in range(2):                                   # two outages 10 min apart
            self.h.round(probe(pilot_alive=False))
            self.h.round(probe())
        self.assertEqual(len(self.h.alerts("recovered")), 1)
        self.assertTrue(any("suppressed (cooldown" in ln for ln in self.h.lines))
        self.h.round(probe(), advance=2 * 3600)
        self.h.round(probe(pilot_alive=False))
        self.h.round(probe())
        self.assertEqual(len(self.h.alerts("recovered")), 2)

    def test_same_incident_raised_twice_is_one_alert(self):
        book = AlertBook(self.h.st, self.h.s, self.h.log)
        self.assertTrue(book.raise_("media_burst", "x", "t", T0))
        self.assertFalse(book.raise_("media_burst", "x", "t", T0 + 1))
        self.assertEqual(len(self.h.st["pending"]), 1)

    def test_alert_waits_while_cap_is_full_then_goes_once(self):
        book = AlertBook(self.h.st, self.h.s, self.h.log)
        book.raise_("recovered", "i1", "back", T0)
        full = FakeSender(cap_free=False)
        for _ in range(3):
            book.deliver(full, T0)
        self.assertEqual(full.sent, [])
        self.assertTrue(any("daily send cap is full" in ln for ln in self.h.lines))
        free = FakeSender()
        book.deliver(free, T0)
        book.deliver(free, T0)
        self.assertEqual(len(free.sent), 1)

    def test_blocked_by_cap_at_send_time_is_retried_with_a_new_key(self):
        book = AlertBook(self.h.st, self.h.s, self.h.log)
        book.raise_("recovered", "i1", "back", T0)
        snd = FakeSender(results=[("blocked", "daily_cap:daily_cap")])
        book.deliver(snd, T0)
        book.deliver(snd, T0 + 300)
        keys = [k for _, k, _ in snd.sent]
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])                # a used idempotency key is never reused
        self.assertEqual(self.h.st["pending"], [])

    def test_uncertain_send_is_never_repeated(self):
        book = AlertBook(self.h.st, self.h.s, self.h.log)
        book.raise_("recovered", "i1", "back", T0)
        snd = FakeSender(results=[("unknown", "timeout")])
        book.deliver(snd, T0)
        book.deliver(snd, T0 + 300)
        self.assertEqual(len(snd.sent), 1)
        self.assertEqual(self.h.st["pending"], [])

    def test_alert_keys_skip_the_failure_note(self):
        book = AlertBook(self.h.st, self.h.s, self.h.log)
        book.raise_("gave_up", "i1", "down", T0)
        snd = FakeSender()
        book.deliver(snd, T0)
        self.assertTrue(snd.sent[0][1].startswith("notice:"))   # notify_failures never notes notice:* keys


def outbox_db(path: Path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE outbox (key TEXT PRIMARY KEY, recipient_masked TEXT, status TEXT, reason TEXT, "
                "created_at REAL, attempted_at REAL, updated_at REAL)")
    con.executemany("INSERT INTO outbox VALUES (?,?,?,?,?,?,?)",
                    [(k, "***", s, r, t, None, t) for k, s, r, t in rows])
    con.commit()
    con.close()


def inbox_db(path: Path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE attachments (id INTEGER PRIMARY KEY, ts REAL, status TEXT, reason TEXT)")
    con.executemany("INSERT INTO attachments (ts, status, reason) VALUES (?,?,?)", rows)
    con.commit()
    con.close()


class TestScanners(WDCase):
    def test_daily_cap_hit_alerts_once_after_the_cap_frees(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60),
                                    ("b", "blocked", "daily_cap:daily_cap", T0 + 120),
                                    ("notice:watchdog:x:1", "blocked", "daily_cap", T0 + 130)])
        self.h.sender.cap = False
        for _ in range(3):
            self.h.round(probe())
        self.assertEqual(self.h.sender.sent, [])             # logged locally while full
        self.assertTrue(any("daily send cap hit (2 blocked)" in ln for ln in self.h.lines))
        self.h.sender.cap = True
        for _ in range(3):
            self.h.round(probe())
        self.assertEqual(len(self.h.alerts("daily_cap")), 1)
        self.assertIn("daily send cap (250 messages in 24 h)", self.h.alerts()[0])

    def test_old_cap_blocks_on_first_run_are_ignored(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 - 3 * 86400)])
        self.h.round(probe())
        self.assertEqual(self.h.st["pending"], [])

    def test_other_blocks_are_not_a_cap_alert(self):
        outbox_db(self.h.state_db, [("a", "blocked", "kill_switch", T0 + 60), ("b", "sent", "", T0 + 60)])
        self.h.round(probe())
        self.assertEqual(self.h.sender.sent, [])

    def test_media_download_burst_alerts_once(self):
        t = T0 + 5 * MIN
        inbox_db(self.h.inbox_db, [(t - 100, "rejected", "download_http_500"),
                                   (t - 50, "rejected", "download_unreachable:URLError"),
                                   (t - 10, "rejected", "write_failed:OSError"),
                                   (t - 5, "rejected", "too_large"),          # a policy refusal, not a failure
                                   (t - 4, "saved", "")])
        for _ in range(3):
            self.h.round(probe())
        self.assertEqual(len(self.h.alerts("media_burst")), 1)
        self.assertIn("could not download 3", self.h.alerts()[0])

    def test_media_failures_are_counted_per_hour(self):
        # I2: three failures spread over 50 minutes are one hour's count above the threshold: one alert
        t = T0 + 5 * MIN
        inbox_db(self.h.inbox_db, [(t - 50 * MIN, "rejected", "download_http_500"),
                                   (t - 25 * MIN, "rejected", "download_http_500"),
                                   (t - 1 * MIN, "rejected", "download_http_500")])
        for _ in range(3):
            self.h.round(probe())
        self.assertEqual(len(self.h.alerts("media_burst")), 1)
        self.assertIn("in the last hour", self.h.alerts()[0])

    def test_media_failures_older_than_an_hour_do_not_count(self):
        t = T0 + 5 * MIN
        inbox_db(self.h.inbox_db, [(t - 70 * MIN, "rejected", "download_http_500"),
                                   (t - 65 * MIN, "rejected", "download_http_500"),
                                   (t - 1 * MIN, "rejected", "download_http_500")])
        self.h.round(probe())
        self.assertEqual(self.h.sender.sent, [])

    def test_pilot_cap_notice_means_no_second_cap_alert(self):
        # I17: the pilot already told the owner (one slot kept inside the cap): the watchdog stays quiet
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60)])
        con = sqlite3.connect(self.h.state_db)
        con.execute("CREATE TABLE cursor (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        con.execute("INSERT INTO cursor VALUES ('cap_notice_at', ?)", (repr(T0 + 61.0),))
        con.commit()
        con.close()
        for _ in range(3):
            self.h.round(probe())
        self.assertEqual(self.h.alerts("daily_cap"), [])
        self.assertTrue(any("the pilot already told the owner" in ln for ln in self.h.lines))

    def test_two_failures_or_policy_refusals_are_not_a_burst(self):
        t = T0 + 5 * MIN
        inbox_db(self.h.inbox_db, [(t - 100, "rejected", "download_http_500"),
                                   (t - 50, "rejected", "download_http_500"),
                                   (t - 20, "rejected", "media_type_not_allowed"),
                                   (t - 10, "rejected", "too_large")])
        self.h.round(probe())
        self.assertEqual(self.h.sender.sent, [])


class TestStateStoreRecover(unittest.TestCase):
    def test_watchdog_never_touches_the_pilots_held_or_in_flight_sends(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "s.db"
            s = StateStore(db)
            s.outbox_insert("held", "***", "queued")
            s.outbox_update("held", "deferred", "paced")
            s.outbox_insert("flying", "***", "queued")
            s.outbox_update("flying", "sending", "")
            w = StateStore(db, recover=False)
            self.assertEqual(w.outbox_get("held")["status"], "deferred")
            self.assertEqual(w.outbox_get("flying")["status"], "sending")
            w.close()
            s.close()


class TestOutboxWiring(ZevbotTestCase):
    """The alert goes through the real Outbox: owner only, every gate, a key the failure note skips."""

    def setUp(self):
        super().setUp()
        make_whatsapp_db(self.bridge_data, ["000000000000:7@s.whatsapp.net"])
        self.lines = []

    def sender(self, cfg, **kw):
        snd = wd.OutboxSender(cfg, wd.DEFAULTS, self.lines.append, state_db=self.tmp / "state.db",
                              sleep=lambda s: None, clock=self.clock, stop_file=self.stop_file,
                              exposure_check=lambda: (True, "ok"), **kw)
        self.addCleanup(snd.close)
        return snd

    def test_live_alert_reaches_only_the_owner_once(self):
        snd = self.sender(self.live_cfg())
        status, _ = snd.send("zevbot is back.", "notice:watchdog:recovered:i1:1", self.clock())
        self.assertEqual(status, "sent")
        self.assertEqual([s["body"]["recipient"] for s in self.stub.sends], [OWNER])
        status, reason = snd.send("zevbot is back.", "notice:watchdog:recovered:i1:1", self.clock())
        self.assertEqual((status, reason), ("refused", "duplicate_key"))
        self.assertEqual(len(self.stub.sends), 1)

    def test_daily_cap_is_obeyed(self):
        snd = self.sender(self.live_cfg(daily_cap=1))
        snd.send("first", "notice:watchdog:a:i1:1", self.clock())
        self.assertFalse(snd.cap_free(self.clock()))
        status, reason = snd.send("second", "notice:watchdog:b:i1:1", self.clock())
        self.assertEqual(status, "blocked")
        self.assertIn("daily_cap", reason)
        self.assertEqual(len(self.stub.sends), 1)

    def test_kill_switch_is_obeyed(self):
        self.stop_file.write_text("")
        status, _ = self.sender(self.live_cfg()).send("x", "notice:watchdog:a:i1:1", self.clock())
        self.assertNotIn(status, ("sent", "dry_run"))
        self.assertEqual(self.stub.sends, [])

    def test_no_owner_configured_sends_nothing(self):
        status, reason = self.sender(self.live_cfg(owner_jid="")).send("x", "notice:watchdog:a:i1:1", self.clock())
        self.assertEqual((status, reason), ("refused", "no_owner"))
        self.assertEqual(self.stub.sends, [])

    def test_alert_held_too_long_is_settled_without_a_failure_note(self):
        snd = self.sender(self.live_cfg(rate_limit={"max": 1, "window_s": 3600}))
        snd.send("first", "notice:watchdog:a:i1:1", self.clock())
        status, _ = snd.send("second", "notice:watchdog:b:i1:1", self.clock())
        self.assertEqual(status, "deferred")
        row = snd.state.outbox_get("notice:watchdog:b:i1:1")
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(snd.state.unnotified_failures(), [])

    def test_no_phone_number_in_logs(self):
        snd = self.sender(self.live_cfg())
        snd.send("zevbot is back.", "notice:watchdog:recovered:i1:1", self.clock())
        joined = "\n".join(self.lines)
        for jid in (OWNER, SECOND, BOT):
            self.assertNotIn(jid.split("@")[0], joined)

    def test_log_masking_helper(self):
        out = wd.mask_text("to 971501234567@s.whatsapp.net tel +971 50 123 4567 id inc-13Nov-101108")
        self.assertNotRegex(out, r"\d{7,}")
        self.assertNotIn("123 4567", out)
        self.assertIn("inc-13Nov-101108", out)


class TestMainRobustness(WDCase):
    def test_start_all_timeout_counts_as_failed_attempt(self):
        import subprocess
        from unittest import mock
        with mock.patch.object(wd, "run_ps", side_effect=subprocess.TimeoutExpired("ps", 600)):
            self.assertEqual(wd.real_restart(self.tmp, "start", self.h.log), 124)
            self.assertEqual(wd.real_restart(self.tmp, "bounce", self.h.log), 124)

    def test_state_is_saved_even_when_the_round_fails_after_a_restart(self):
        import json
        from unittest import mock
        (self.tmp / "config.local.json").write_text(json.dumps({"bridge": {"host": "127.0.0.1", "port": 18080}}))

        def boom(st, *a, **k):
            st["restarts"].append(123.0)                     # a restart happened, then something broke
            raise RuntimeError("later step failed")

        with mock.patch.object(wd, "run_round", side_effect=boom), mock.patch("builtins.print"):
            rc = wd.main(["--repo", str(self.tmp)])
        self.assertEqual(rc, 1)
        self.assertEqual(wd.load_state(self.tmp / "state" / "watchdog.json")["restarts"], [123.0])
        self.assertIn("round failed", (self.tmp / "state" / "watchdog_heartbeat.txt").read_text())
        self.assertIn("round failed: RuntimeError", (self.tmp / "logs" / "watchdog.log").read_text())

    def test_dry_run_main_writes_nothing(self):
        import json
        from unittest import mock
        (self.tmp / "config.local.json").write_text(json.dumps({"bridge": {"host": "127.0.0.1", "port": 18080}}))
        with mock.patch.object(wd, "real_probe", return_value=probe(pilot_alive=False)), \
                mock.patch.object(wd, "real_restart", side_effect=AssertionError("must not restart")), \
                mock.patch("builtins.print"):
            self.assertEqual(wd.main(["--repo", str(self.tmp), "--dry-run"]), 0)
        self.assertFalse((self.tmp / "state").exists())
        self.assertFalse((self.tmp / "logs").exists())


class TestLockAndState(WDCase):
    def test_second_round_is_skipped_while_one_runs(self):
        p = self.tmp / "state" / "watchdog.lock"
        with wd.Lock(p) as a:
            with wd.Lock(p) as b:
                self.assertTrue(a.held)
                self.assertFalse(b.held)
        self.assertFalse(p.exists())

    def test_state_round_trip_and_corrupt_file(self):
        f = self.tmp / "state" / "watchdog.json"
        st = wd.new_state()
        st["restarts"] = [1.0]
        wd.save_state(f, st)
        self.assertEqual(wd.load_state(f)["restarts"], [1.0])
        f.write_text("{not json")
        self.assertEqual(wd.load_state(f)["restarts"], [])

    def test_settings_override_from_config(self):
        s = wd.settings({"watchdog": {"max_restarts": 2, "cooldown_s": {"recovered": 5}, "unknown": 1}})
        self.assertEqual(s["max_restarts"], 2)
        self.assertEqual(s["cooldown_s"]["recovered"], 5)
        self.assertEqual(s["cooldown_s"]["gave_up"], wd.DEFAULTS["cooldown_s"]["gave_up"])
        self.assertNotIn("unknown", s)

    def test_alert_texts_carry_no_digits_runs_that_look_like_numbers(self):
        self.h.round(probe())
        self.h.round(probe(pilot_alive=False))
        self.h.round(probe())
        for t in self.h.alerts():
            self.assertIsNone(re.search(r"\d{5,}", t))




class TestRebootRecheck(WDCase):
    """L2 fix 1: after a reboot the owner got an old 'daily cap' alert next to 'recovered'. The first round after
    downtime re-checks a waiting condition alert and drops it when the condition cleared while the watchdog was down."""

    def test_daily_cap_that_freed_while_the_pc_was_off_is_never_sent(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60)])
        self.h.sender.cap = False
        self.h.round(probe())                                # cap full: queued, logged locally
        self.assertEqual([p["type"] for p in self.h.st["pending"]], ["daily_cap"])
        self.h.sender.cap = True                             # the cap frees while the PC is off (8 h)
        self.h.round(probe(health=None), advance=8 * 60 * MIN)   # first round back: bridge not up yet, no outbox
        self.assertIn("daily_cap", [p["type"] for p in self.h.st["pending"]])   # re-check waits for a real cap state
        self.h.round(probe())
        self.assertEqual(self.h.alerts("daily_cap"), [])
        self.assertTrue(any("cleared while the watchdog was down" in ln for ln in self.h.lines))

    def test_the_bug_round_itself_sends_recovered_only(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60)])
        self.h.sender.cap = False
        self.h.round(probe())
        self.h.sender.cap = True
        self.h.off(8 * 60)
        self.h.round(probe(), advance=8 * 60 * MIN)          # first round after the reboot: cap free, bot healthy
        self.assertEqual(self.h.alerts("daily_cap"), [])
        self.assertEqual(len(self.h.alerts("recovered")), 1)

    def test_cap_still_full_after_the_reboot_is_kept_and_sent_once_it_frees(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60)])
        self.h.sender.cap = False
        self.h.round(probe())
        self.h.round(probe(), advance=3 * 60 * MIN)          # back, cap still full: the condition is true
        self.assertIn("daily_cap", [p["type"] for p in self.h.st["pending"]])
        self.h.sender.cap = True                             # frees while the watchdog runs: told once
        self.h.round(probe())
        self.h.round(probe())
        self.assertEqual(len(self.h.alerts("daily_cap")), 1)

    def test_media_burst_that_left_the_window_while_down_is_dropped(self):
        t = T0 + 5 * MIN
        inbox_db(self.h.inbox_db, [(t - 3 * MIN, "rejected", "download_http_500"),
                                   (t - 2 * MIN, "rejected", "download_http_500"),
                                   (t - 1 * MIN, "rejected", "download_http_500")])
        self.h.round(probe(health=None))                     # burst seen, bridge unreachable: waits
        self.assertEqual([p["type"] for p in self.h.st["pending"]], ["media_burst"])
        self.h.round(probe(), advance=2 * 60 * MIN)          # 2 h later the hour window holds none of them
        self.assertEqual(self.h.alerts("media_burst"), [])

    def test_recheck_survives_a_round_whose_outbox_failed(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60)])
        self.h.sender.cap = False
        self.h.round(probe())
        self.h.sender.cap = True
        good = self.h.sender
        self.h.sender = None                                 # sender_fn returns None -> no working outbox

        def broken():
            raise OSError("db locked")
        self.h.round = (lambda orig: (lambda p, advance=5 * MIN, dry_run=False: wd.run_round(
            self.h.st, self.h.s, lambda: p, lambda k: 0, broken, self.h.log, self.h.now + advance,
            self.h.alert_file, self.h.state_db, self.h.inbox_db, daily_cap=250)))(self.h.round)
        self.h.round(probe(), advance=8 * 60 * MIN)
        self.assertTrue(self.h.st.get("recheck"))            # still owed: no real cap state yet
        del self.h.round
        self.h.sender = good
        self.h.now += 8 * 60 * MIN
        self.h.round(probe())
        self.assertEqual(self.h.alerts("daily_cap"), [])

    def test_alert_raised_after_the_comeback_is_not_rechecked(self):
        # back from downtime, the bridge stays down a few rounds; meanwhile the cap fills and frees: still told once
        self.h.round(probe())
        self.h.round(probe(health=None), advance=8 * 60 * MIN)          # comeback round, no outbox
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", self.h.now + 60)])
        self.h.round(probe(health=None))                                 # raised now, while running
        self.assertIn("daily_cap", [p["type"] for p in self.h.st["pending"]])
        self.h.round(probe())                                            # first round with an outbox, cap free
        self.assertEqual(len(self.h.alerts("daily_cap")), 1)

    def test_no_downtime_keeps_the_normal_send_once_the_cap_frees(self):
        outbox_db(self.h.state_db, [("a", "blocked", "daily_cap:daily_cap", T0 + 60)])
        self.h.sender.cap = False
        for _ in range(3):
            self.h.round(probe())
        self.h.sender.cap = True
        self.h.round(probe())
        self.assertEqual(len(self.h.alerts("daily_cap")), 1)


class TestStuckAlertRows(TestOutboxWiring):
    """L2 fix 2: a watchdog crash mid-send left its alert row 'sending' (and its pending alert unsaved). On the next
    run: 'sending' -> 'unknown', never resent; already 'sent' -> delivered, never twice; a leftover that never went
    out gets a fresh key and is sent once."""

    KEY = "notice:watchdog:gave_up:inc-1:1"

    def book(self):
        st = wd.new_state()
        st["pending"].append({"type": "gave_up", "incident": "inc-1", "text": "zevbot gave up.", "created": 0.0,
                              "tries": 0})
        return st, wd.AlertBook(st, wd.DEFAULTS, self.lines.append)

    def leftover(self, status, age=600.0):
        self.state.outbox_insert(self.KEY, "***", "queued")
        if status != "queued":
            self.state.outbox_update(self.KEY, status, "", attempted=status in ("sending", "sent"))
        self.state.con.execute("UPDATE outbox SET updated_at=? WHERE key=?", (self.clock() - age, self.KEY))

    def test_row_left_sending_becomes_unknown_and_is_never_resent(self):
        self.leftover("sending")
        snd = self.sender(self.live_cfg())
        self.assertEqual(snd.settle_stuck(self.clock())["unknown"], 1)
        self.assertEqual(self.state.outbox_get(self.KEY)["status"], "unknown")
        st, book = self.book()
        self.assertEqual(book.deliver(snd, self.clock()), [])
        self.assertEqual(st["pending"], [])
        self.assertEqual(self.stub.sends, [])

    def test_row_already_sent_counts_as_delivered(self):
        self.leftover("sent")
        snd = self.sender(self.live_cfg())
        st, book = self.book()
        self.assertEqual(book.deliver(snd, self.clock()), ["gave_up"])
        self.assertEqual(self.stub.sends, [])
        self.assertIn("last_sent", st["alerts"]["gave_up"])

    def test_leftover_that_never_went_out_is_sent_once_with_a_fresh_key(self):
        self.leftover("queued")
        snd = self.sender(self.live_cfg())
        self.assertEqual(snd.settle_stuck(self.clock())["blocked"], 1)
        st, book = self.book()
        self.assertEqual(book.deliver(snd, self.clock()), ["gave_up"])
        self.assertEqual([s["body"]["recipient"] for s in self.stub.sends], [OWNER])
        self.assertEqual(self.state.outbox_get("notice:watchdog:gave_up:inc-1:2")["status"], "sent")

    def test_a_young_row_is_left_alone(self):
        self.leftover("sending", age=5.0)
        snd = self.sender(self.live_cfg())
        self.assertEqual(snd.settle_stuck(self.clock()), {"unknown": 0, "blocked": 0})
        self.assertEqual(self.state.outbox_get(self.KEY)["status"], "sending")

    def test_run_round_settles_before_delivering(self):
        self.leftover("sending")
        h = Harness(self.tmp)
        h.state_db = self.tmp / "state.db"
        h.sender = self.sender(self.live_cfg())
        h.st["pending"].append({"type": "gave_up", "incident": "inc-1", "text": "x", "created": 0.0, "tries": 0})
        h.now = self.clock()
        h.round(probe(), advance=0)
        self.assertEqual(self.state.outbox_get(self.KEY)["status"], "unknown")
        self.assertEqual(self.stub.sends, [])
        self.assertEqual(h.st["pending"], [])

    def test_young_sending_row_skipped_by_settle_is_still_never_resent(self):
        self.leftover("sending", age=5.0)
        snd = self.sender(self.live_cfg())
        st, book = self.book()
        self.assertEqual(book.deliver(snd, self.clock()), [])
        self.assertEqual((st["pending"], self.stub.sends), ([], []))

    def test_the_alert_behind_a_stuck_one_still_goes_out_in_the_same_round(self):
        self.leftover("sending")
        snd = self.sender(self.live_cfg())
        st, book = self.book()
        st["pending"].append({"type": "recovered", "incident": "inc-1", "text": "zevbot is back.", "created": 0.0,
                              "tries": 0})
        self.assertEqual(book.deliver(snd, self.clock()), ["recovered"])
        self.assertEqual([s["body"]["message"] for s in self.stub.sends], ["zevbot is back."])

    def test_several_leftovers_that_never_went_out_walk_to_a_fresh_key(self):
        for i, status in ((1, "blocked"), (2, "failed")):
            key = f"notice:watchdog:gave_up:inc-1:{i}"
            self.state.outbox_insert(key, "***", "queued")
            self.state.outbox_update(key, status, "x")
        snd = self.sender(self.live_cfg())
        st, book = self.book()
        self.assertEqual(book.deliver(snd, self.clock()), ["gave_up"])
        self.assertEqual(self.state.outbox_get("notice:watchdog:gave_up:inc-1:3")["status"], "sent")
        self.assertEqual(len(self.stub.sends), 1)

class NetworkOutage(WDCase):
    """24-25 Nov: the office internet dropped, 4 restarts were spent on a dead network, the watchdog gave up and
    stayed idle all night. With the network down it waits; the give-up budget counts only failures with it up."""

    DOWN = dict(bridge_alive=False, health=None, net_up=False)

    def outage(self, rounds=30):
        self.h.restart_code = 4
        return [self.h.round(probe(**self.DOWN), advance=5 * MIN).action for _ in range(rounds)]

    def test_outage_never_restarts_never_gives_up(self):
        acts = self.outage(150)                              # 12 hours
        self.assertEqual(set(acts), {"net_wait"})
        self.assertEqual(self.h.restarts, [])
        self.assertFalse(self.h.alert_file.exists())
        self.assertEqual(self.h.st["restarts"], [])
        self.assertEqual(self.h.st["pending"], [])

    def test_outage_log_is_rate_limited(self):
        self.outage(30)
        n = len([m for m in self.h.lines if "network down, waiting" in m])
        self.assertTrue(1 <= n <= 6, n)                      # 150 min of rounds, one line per 30 min

    def test_recovery_one_restart_one_alert(self):
        self.outage(40)
        self.h.restart_code = 0
        self.assertEqual(self.h.round(probe(bridge_alive=False, health=None)).action, "restart")
        self.assertEqual(self.h.round(probe()).action, "ok")
        self.h.round(probe())
        self.assertEqual(self.h.restarts, ["start"])
        self.assertEqual(len(self.h.sender.sent), 1)
        self.assertEqual(len(self.h.alerts("recovered")), 1)
        self.assertIn("internet was down", self.h.alerts("recovered")[0])

    def test_real_failures_with_network_up_still_give_up_after_4(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None, net_up=True)
        acts = [self.h.round(dead, advance=20 * MIN).action for _ in range(10)]
        self.assertEqual(acts.count("restart"), 4)
        self.assertIn("gave_up", acts)
        self.assertTrue(self.h.alert_file.exists())

    def test_failures_before_the_outage_do_not_count_after_it(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        self.h.round(dead)
        self.h.round(dead, advance=20 * MIN)                 # 2 failed attempts, network up
        self.outage(20)
        acts = [self.h.round(dead, advance=20 * MIN).action for _ in range(10)]
        self.assertEqual(self.h.restarts.__len__(), 2 + 4)   # a fresh budget of 4 once the network is back
        self.assertIn("gave_up", acts)

    def test_old_network_give_up_clears_itself_and_restarts(self):
        # the 24 Nov state: gave up (no giveup_net_up marker), file on disk; the outage is seen, then it ends
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        for _ in range(6):
            self.h.round(dead, advance=20 * MIN)
        self.assertTrue(self.h.alert_file.exists())
        del self.h.st["incident"]["giveup_net_up"]           # written by an older watchdog
        self.assertEqual(self.h.round(probe(**self.DOWN)).action, "net_wait")
        self.assertTrue(self.h.alert_file.exists())          # still down: nothing cleared
        self.h.restart_code = 0
        self.assertEqual(self.h.round(dead).action, "restart")
        self.assertFalse(self.h.alert_file.exists())
        self.h.round(probe())
        self.h.round(probe())
        self.assertEqual(len(self.h.alerts("recovered")), 1)
        self.assertEqual(len(self.h.alerts("gave_up")), 0)

    def test_network_give_up_file_cleared_when_bot_heals_by_itself(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        for _ in range(6):
            self.h.round(dead, advance=20 * MIN)
        del self.h.st["incident"]["giveup_net_up"]
        self.h.round(probe(**self.DOWN))
        self.h.round(probe())                                # bridge reconnected by itself
        self.assertFalse(self.h.alert_file.exists())

    def test_real_give_up_still_needs_a_human(self):
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        for _ in range(6):
            self.h.round(dead, advance=20 * MIN)
        self.h.round(probe(**self.DOWN))                     # an outage later does not excuse the real give-up
        self.assertEqual(self.h.round(dead).action, "idle")
        self.assertTrue(self.h.alert_file.exists())
        self.assertEqual(self.h.restarts.__len__(), 4)

    def test_short_blip_with_live_bridge_opens_no_incident_and_no_card(self):
        unhealthy = probe(health={"connected": False, "logged_in": False}, net_up=False)
        self.assertEqual(self.h.round(unhealthy, advance=5 * MIN).action, "net_wait")
        self.assertEqual(self.h.round(unhealthy, advance=5 * MIN).action, "net_wait")
        self.assertIsNone(self.h.st["incident"])
        self.h.round(probe())                                # reconnected by itself
        self.h.round(probe())
        self.assertEqual(self.h.sender.sent, [])
        self.assertEqual(self.h.st["pending"], [])
        self.assertEqual(self.h.restarts, [])

    def test_blip_that_outlasts_the_grace_becomes_an_incident(self):
        unhealthy = probe(health={"connected": False, "logged_in": False}, net_up=False)
        for _ in range(5):                                   # 25 min > 15 min grace
            self.h.round(unhealthy, advance=5 * MIN)
        self.assertEqual(self.h.st["incident"]["cause"], "net")
        self.assertEqual(self.h.restarts, [])

    def test_open_incident_keeps_its_first_cause(self):
        self.h.restart_code = 0
        self.h.round(probe(pilot_alive=False))               # incident "pilot", restarted
        self.h.round(probe(pilot_alive=False, net_up=False), advance=1 * MIN)
        self.assertEqual(self.h.st["incident"]["cause"], "pilot")
        self.assertTrue(self.h.st["incident"]["net"])

    def test_old_give_up_file_from_before_the_incident_is_not_cleared(self):
        import os
        self.h.restart_code = 4
        dead = probe(bridge_alive=False, health=None)
        for _ in range(6):
            self.h.round(dead, advance=20 * MIN)
        inc = self.h.st["incident"]
        del inc["giveup_net_up"], inc["gave_up_at"]
        os.utime(self.h.alert_file, (inc["start"] - 3600, inc["start"] - 3600))   # a stale file, older than the incident
        self.h.round(probe(**self.DOWN))
        self.h.round(probe())
        self.assertTrue(self.h.alert_file.exists())

    def test_watchdog_starts_start_all_without_its_own_network_wait(self):
        import unittest.mock as m
        with m.patch.object(wd, "run_ps", return_value=(0, "ok")) as r:
            wd.real_restart(self.tmp, "start", lambda s: None)
        args = r.call_args[0][1]
        self.assertEqual(args[args.index("-NetWaitMinutes") + 1], "0")

    def test_network_up_returns_false_when_dns_hangs(self):
        import time
        t0 = time.monotonic()
        self.assertFalse(wd.network_up(timeout=0.3, resolve=lambda h, p: time.sleep(3), connect=lambda a, t: None))
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_network_up_connects_to_the_first_address_with_the_time_left(self):
        seen = []
        wd.network_up(timeout=4, resolve=lambda h, p: [("first",), ("second",)],
                      connect=lambda a, t: seen.append((a, t)))
        self.assertEqual(seen[0][0], ("first",))
        self.assertLessEqual(seen[0][1], 4)

    def test_network_up_needs_dns_and_connect(self):
        ok = lambda h, p: [("x",)]
        self.assertTrue(wd.network_up(resolve=ok, connect=lambda a, t: None))
        self.assertFalse(wd.network_up(resolve=lambda h, p: (_ for _ in ()).throw(OSError("dns")),
                                       connect=lambda a, t: None))

        def refuse(a, t):
            raise OSError("unreachable")
        self.assertFalse(wd.network_up(resolve=ok, connect=refuse))



if __name__ == "__main__":
    unittest.main()
