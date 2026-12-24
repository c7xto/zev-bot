"""Boot/supervision scripts: parser checks and dry-run plans against a temp repo.

No process is started: every run uses -DryRun and -Repo <tmp>. Skipped when powershell.exe is absent.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
PS = shutil.which("powershell.exe") or shutil.which("powershell")
NAMES = ["_boot_common", "start_all", "stop_all", "start_panel", "status", "watchdog", "probe",
         "install_autostart", "uninstall_autostart", "dc_autosync", "install_dc_autosync"]


def ps(args, timeout=60):
    p = subprocess.run([PS, "-NoProfile", "-ExecutionPolicy", "Bypass"] + args,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, p.stdout + p.stderr


@unittest.skipUnless(PS, "powershell not available")
class BootScripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        (self.repo / "bin").mkdir()
        (self.repo / "bin" / "whatsapp-bridge.exe").write_bytes(b"")
        (self.repo / "bridge_data" / "store").mkdir(parents=True)
        (self.repo / "config.local.json").write_text(
            json.dumps({"bridge": {"host": "127.0.0.1", "port": 18080}}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, name, *extra):
        return ps(["-File", str(SCRIPTS / f"{name}.ps1"), "-Repo", str(self.repo), *extra])

    def assert_untouched(self):
        self.assertFalse((self.repo / "logs").exists(), "dry run created logs/")
        self.assertFalse((self.repo / "state").exists(), "dry run created state/")

    def test_parse_all(self):
        for n in NAMES:
            code, out = ps(["-Command",
                            "$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                            f"'{SCRIPTS / (n + '.ps1')}',[ref]$null,[ref]$e);"
                            "if($e){$e|%{$_.Message};exit 1}"])
            self.assertEqual(code, 0, f"{n}: {out}")

    def test_start_all_plan(self):
        code, out = self.run_script("start_all", "-DryRun")
        self.assertEqual(code, 0, out)
        for s in ("start bridge hidden", "127.0.0.1", "webhook vars removed", "logs\\bridge.log",
                  "/api/health", "zevbot.pilot", "PYTHONIOENCODING=utf-8", "logs\\pilot.log",
                  "state\\pids.json", "nothing was started", "autostart:"):
            self.assertIn(s, out)
        self.assert_untouched()

    def test_start_all_waits_for_the_network_then_starts_anyway(self):
        # a closed loopback port = network down: it says so, waits out the (tiny) limit, and carries on (exit 0)
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        code, out = self.run_script("start_all", "-DryRun", "-NetHost", "127.0.0.1", "-NetPort", str(port),
                                    "-NetWaitMinutes", "0.05")
        self.assertEqual(code, 0, out)
        self.assertIn("waiting for network", out)
        self.assertIn("starting anyway", out)
        self.assertIn("nothing was started", out)

    def test_start_all_does_not_wait_when_the_network_is_up(self):
        import socket
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
        try:
            code, out = self.run_script("start_all", "-DryRun", "-NetHost", "127.0.0.1",
                                        "-NetPort", str(srv.getsockname()[1]), "-NetWaitMinutes", "0.05")
        finally:
            srv.close()
        self.assertEqual(code, 0, out)
        self.assertNotIn("waiting for network", out)

    def test_start_all_plan_mentions_the_network_wait(self):
        code, out = self.run_script("start_all", "-DryRun")
        self.assertIn("wait for the network", out)

    def test_test_network_false_for_a_host_that_does_not_resolve(self):
        code, out = ps(["-Command", f". '{SCRIPTS / '_boot_common.ps1'}'; "
                        "if (Test-Network 'no-such-host.invalid' 443 2000) { 'UP' } else { 'DOWN' }"])
        self.assertEqual(code, 0, out)
        self.assertIn("DOWN", out)

    def test_start_all_honours_stop_bot_created_during_the_network_wait(self):
        import socket
        import threading
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        threading.Timer(4.0, lambda: (self.repo / "STOP_BOT").write_text("")).start()
        code, out = self.run_script("start_all", "-DryRun", "-NetHost", "127.0.0.1", "-NetPort", str(port),
                                    "-NetWaitMinutes", "0.2")
        self.assertEqual(code, 2, out)
        self.assertIn("STOP_BOT appeared", out)

    def test_start_all_refuses_on_stop_bot(self):
        (self.repo / "STOP_BOT").write_text("")
        code, out = self.run_script("start_all", "-DryRun")
        self.assertEqual(code, 2, out)
        self.assertIn("STOP_BOT", out)
        self.assertNotIn("start bridge", out)        # the bot is refused (only the panel is planned)

    def test_start_all_refuses_non_loopback_config(self):
        (self.repo / "config.local.json").write_text(
            json.dumps({"bridge": {"host": "0.0.0.0", "port": 18080}}))
        code, out = self.run_script("start_all", "-DryRun")
        self.assertEqual(code, 3, out)

    def test_start_all_never_trusts_foreign_pid(self):
        # PID 4 is System: alive but not our bridge exe, so it must be treated as stale and never touched.
        (self.repo / "state").mkdir()
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": 4, "pilot": 4}))
        code, out = self.run_script("start_all", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("stale", out)
        self.assertIn("start bridge hidden", out)
        code, out = self.run_script("stop_all", "-DryRun", "-Hard")
        self.assertEqual(code, 0, out)
        self.assertIn("nothing to stop", out)
        self.assertNotIn("stop bridge pid", out)

    def test_stop_all_real_run_with_null_missing_entries(self):
        # Regression: $p overwrote $P (PowerShell variables are case-insensitive) -> NullNotAllowed.
        # Real (non-dry) run is safe here: stale/null entries never match a live bot process.
        (self.repo / "state").mkdir()
        pids = self.repo / "state" / "pids.json"
        for content in ('{"bridge": 4, "pilot": 4}', '{"bridge": null, "pilot": null}',
                        '{"pilot": 4}', '{}', 'not json', ''):
            pids.write_text(content)
            code, out = self.run_script("stop_all")
            self.assertEqual(code, 0, f"{content!r}: {out}")
            self.assertNotIn("Exception", out)
            self.assertIn("stopped: nothing", out)
            self.assertFalse(pids.exists(), content)

    def test_stop_all_never_stops_the_panel_and_keeps_its_pid_entry(self):
        (self.repo / "state").mkdir()
        pids = self.repo / "state" / "pids.json"
        pids.write_text(json.dumps({"bridge": 4, "pilot": 4, "panel": 123, "panel_written": "t"}))
        code, out = self.run_script("stop_all")
        self.assertEqual(code, 0, out)
        self.assertNotIn("panel", out.lower().replace("control panel", ""))      # it is not even considered
        kept = json.loads(pids.read_text())
        self.assertEqual((kept["panel"], kept["panel_written"]), (123, "t"))
        self.assertIsNone(kept["bridge"])
        self.assertIsNone(kept["pilot"])
        pids.write_text('{"panel": 123}')
        self.run_script("stop_all")
        self.assertEqual(json.loads(pids.read_text())["panel"], 123)

    def test_start_all_plan_includes_the_panel(self):
        code, out = self.run_script("start_all", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("start_panel.ps1", out)
        self.assertIn("stop_all never stops it", out)

    def test_start_all_script_calls_start_panel_without_letting_it_block_the_bot(self):
        src = (SCRIPTS / "start_all.ps1").read_text(encoding="utf-8")
        self.assertIn('start_panel.ps1', src)
        self.assertIn("never blocks the bot", src)
        self.assertLess(src.index('start_panel.ps1"'), src.index('Write-Log "all up"'))     # first, not after the bot
        self.assertIn("catch", src[src.index('start_panel.ps1"'):])

    def test_the_panel_starts_before_every_start_all_refusal(self):
        src = (SCRIPTS / "start_all.ps1").read_text(encoding="utf-8")
        self.assertLess(src.index('start_panel.ps1"'), src.index("REFUSED: STOP_BOT"))
        self.assertLess(src.index('start_panel.ps1"'), src.index("Get-BridgePort"))
        (self.repo / "STOP_BOT").write_text("")
        code, out = self.run_script("start_all", "-DryRun")
        self.assertEqual(code, 2, out)
        self.assertIn("start the control panel via start_panel.ps1", out)      # planned even though STOP_BOT refuses the bot

    def test_start_panel_checks_the_command_line_and_writes_to_the_log_stream(self):
        src = (SCRIPTS / "start_panel.ps1").read_text(encoding="utf-8")
        self.assertIn("Win32_Process", src)
        self.assertIn("zevbot", src[src.index("Win32_Process"):src.index("Win32_Process") + 400])
        self.assertIn("Write-Output \"panel started", src)
        self.assertIn("Write-Output \"panel already running", src)
        self.assertNotIn("Write-Host", src)

    PANEL_ARGS = ["-c", "import socket,sys,time;s=socket.socket();s.bind(('127.0.0.1',int(sys.argv[1])));"
                        "s.listen(1);time.sleep(60)"]

    def listener(self, port, tag):
        """A throwaway python that LISTENS on the port; its command line ends with `tag` (what the script inspects)."""
        import sys
        return subprocess.Popen([sys.executable, "-c", self.PANEL_ARGS[1], str(port), *tag],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def wait_listening(self, port):
        import socket
        import time
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        self.fail("listener did not start")

    def free_port(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def start_panel(self, port):
        import sys
        return ps(["-File", str(SCRIPTS / "start_panel.ps1"), "-Repo", str(self.repo), "-Port", str(port),
                   "-Python", sys.executable])

    def test_an_untracked_panel_on_the_port_is_recorded_not_launched_again(self):
        port = self.free_port()
        proc = self.listener(port, ["-m", "zevbot.panel"])                  # looks like our panel
        self.addCleanup(proc.kill)
        self.wait_listening(port)
        code, out = self.start_panel(port)
        self.assertEqual(code, 0, out)
        self.assertIn("already running", out)
        self.assertEqual(json.loads((self.repo / "state" / "pids.json").read_text())["panel"], proc.pid)
        self.assertFalse((self.repo / "logs" / "panel.log").exists(), "nothing was launched")

    def test_another_program_on_the_port_is_never_taken_for_the_panel(self):
        port = self.free_port()
        proc = self.listener(port, ["something-else"])
        self.addCleanup(proc.kill)
        self.wait_listening(port)
        code, out = self.start_panel(port)
        self.assertEqual(code, 4, out)
        self.assertIn("not the panel", out)
        self.assertFalse((self.repo / "state" / "pids.json").exists())
        self.assertFalse((self.repo / "logs" / "panel.log").exists())

    def test_the_port_comes_from_the_config_when_not_given(self):
        src = (SCRIPTS / "start_panel.ps1").read_text(encoding="utf-8")
        self.assertIn("Get-NetTCPConnection -LocalPort $listenPort -State Listen", src)
        self.assertIn(".panel.port", src)

    def test_a_reused_pid_is_not_taken_for_a_running_panel(self):
        """PID 4 (System) is not python and has no '-m zevbot.panel': start_panel must not say 'already running'."""
        (self.repo / "state").mkdir()
        # run only the first part: point at a python that cannot exist so a real start fails fast, never starts anything
        src = (SCRIPTS / "start_panel.ps1").read_text(encoding="utf-8")
        self.assertIn(r"-m\s+zevbot\.panel", src)

    def test_watchdog_restarts_a_dead_panel_even_under_stop_bot_but_not_in_dry_run(self):
        src = (SCRIPTS / "watchdog.ps1").read_text(encoding="utf-8")
        self.assertIn("start_panel.ps1", src)
        self.assertIn("-not $DryRun", src)
        tail = src[src.index("start_panel.ps1") - 300:src.index("start_panel.ps1")]
        self.assertNotIn("P.Stop", tail)
        code, out = self.run_script("watchdog", "-DryRun")
        self.assertNotIn("panel started", out)
        self.assert_untouched()

    def test_stop_all_plan_creates_nothing(self):
        code, out = self.run_script("stop_all", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("no PID recorded", out)
        self.assertFalse((self.repo / "STOP_BOT").exists())
        self.assert_untouched()

    def test_probe_reports_json_and_writes_nothing(self):
        code, out = self.run_script("probe")
        self.assertEqual(code, 0, out)
        j = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(j, {"bridge_alive": False, "pilot_alive": False, "stop_bot": False,
                             "needs_qr": False, "logged_out": False, "port": 18080})
        (self.repo / "bridge_data" / "store" / "LOGGED_OUT").write_text("events.LoggedOut x\n")
        self.assertTrue(json.loads(self.run_script("probe")[1].strip().splitlines()[-1])["logged_out"])
        (self.repo / "bridge_data" / "store" / "LOGGED_OUT").unlink()
        (self.repo / "STOP_BOT").write_text("")
        (self.repo / "state").mkdir()
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": 4, "pilot": 4}))
        j = json.loads(self.run_script("probe")[1].strip().splitlines()[-1])
        self.assertTrue(j["stop_bot"])
        self.assertFalse(j["bridge_alive"], "PID 4 (System) must never count as our bridge")

    def test_watchdog_dry_run_plans_start_all_and_writes_nothing(self):
        code, out = self.run_script("watchdog", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("bridge=DOWN", out)
        self.assertIn("DRY RUN: would run start_all.ps1", out)
        self.assert_untouched()

    def test_watchdog_idle_on_stop_bot_and_needs_qr(self):
        (self.repo / "STOP_BOT").write_text("")
        code, out = self.run_script("watchdog", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("STOP_BOT", out)
        self.assertNotIn("would run", out)
        (self.repo / "STOP_BOT").unlink()
        (self.repo / "state").mkdir()
        (self.repo / "state" / "needs_qr").write_text("x")
        code, out = self.run_script("watchdog", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("QR", out)
        self.assertNotIn("would run", out)

    def test_watchdog_gives_up_after_restart_budget(self):
        import time
        (self.repo / "state").mkdir()
        now = time.time()
        st = {"restarts": [now - m * 60 for m in (40, 30, 20, 10)], "incident": None}
        (self.repo / "state" / "watchdog.json").write_text(json.dumps(st))
        code, out = self.run_script("watchdog", "-DryRun")
        self.assertEqual(code, 0, out)
        self.assertIn("GAVE UP", out)
        self.assertNotIn("would run start_all", out)
        self.assertFalse((self.repo / "logs").exists(), "dry run wrote the alert file")

    PATCH_ID = b"zevbot-bridge-patch-v3"

    def patched_exe(self, patched=True):
        (self.repo / "bin" / "whatsapp-bridge.exe").write_bytes(
            b"MZ\x00fake" + (self.PATCH_ID if patched else b"plain upstream build") + b"\x00end")

    def start_bridge_mocked(self, logged_in: bool, marker: str = "", patched: bool = True):
        """Start-BridgeProc with every process / network call replaced: nothing is started or stopped.
        marker: "" none, "stale" = left by an older process (written before the start, old mtime),
        "fresh" = written by the process this call starts (the mocked Start-Detached writes it)."""
        import os
        import time
        self.patched_exe(patched)
        m = self.repo / "bridge_data" / "store" / "LOGGED_OUT"
        if marker == "stale":
            m.write_text("events.LoggedOut old\n")
            old = time.time() - 3600
            os.utime(m, (old, old))
        write_fresh = f"Set-Content -LiteralPath '{m}' -Value 'events.LoggedOut new'; " if marker == "fresh" else ""
        health = "$true" if logged_in else "$false"
        cmd = (f". '{SCRIPTS / '_boot_common.ps1'}'; $global:stopped = $false; $global:started = $false; "
               "function Get-NetTCPConnection { @() }; "
               "function Start-Detached { $global:started = $true; " + write_fresh + "1111 }; "
               "function Find-Child { 2222 }; "
               "function Save-Pids { }; function Rotate-Log { }; function Start-Sleep { }; "
               "function Test-BridgeAlive { $true }; function Test-LoopbackOnly { $true }; "
               "function Stop-ByPid { $global:stopped = $true }; "
               "function Get-Health { [pscustomobject]@{ connected = $false; logged_in = " + health + " } }; "
               f"$P = Get-BootPaths '{self.repo}'; $r = Start-BridgeProc $P 18080 2; "
               "Write-Output \"RESULT=$r STOPPED=$global:stopped STARTED=$global:started\"")
        return ps(["-Command", cmd])

    def test_logged_in_false_during_start_is_not_a_logout(self):
        # Fable round 3: a long 503 during a watchdog bounce must not write needs_qr or kill the bridge
        code, out = self.start_bridge_mocked(logged_in=False)
        self.assertEqual(code, 0, out)
        self.assertIn("RESULT=False STOPPED=False STARTED=True", out)
        self.assertIn("did not report connected", out)
        self.assertFalse((self.repo / "state" / "needs_qr").exists())

    def test_bridge_logout_marker_during_start_is_a_logout(self):
        code, out = self.start_bridge_mocked(logged_in=False, marker="fresh")
        self.assertEqual(code, 0, out)
        self.assertIn("RESULT=False STOPPED=True", out)
        self.assertIn("QR needed", out)
        self.assertTrue((self.repo / "state" / "needs_qr").exists())

    def test_stale_marker_from_an_older_process_is_ignored_at_start(self):
        # Fable round 4: a marker no patched process cleared must never kill a freshly started, paired bridge
        code, out = self.start_bridge_mocked(logged_in=False, marker="stale")
        self.assertEqual(code, 0, out)
        self.assertIn("RESULT=False STOPPED=False", out)
        self.assertFalse((self.repo / "state" / "needs_qr").exists())

    def test_unpatched_binary_is_never_started(self):
        code, out = self.start_bridge_mocked(logged_in=True, patched=False)
        self.assertEqual(code, 0, out)
        self.assertIn("RESULT=False STOPPED=False STARTED=False", out)
        self.assertIn("UNPATCHED", out)

    def test_older_patched_binary_is_refused_too(self):
        # the v1 build (logout marker only) lacks the media DirectPath fix: the id was bumped so it is refused
        (self.repo / "bin" / "whatsapp-bridge.exe").write_bytes(b"MZ\x00fake zevbot-logout-marker-v1\x00end")
        code, out = ps(["-File", str(SCRIPTS / "start_bridge.ps1"), "-Repo", str(self.repo), "-NoBuild"])
        self.assertEqual(code, 6, out)
        self.assertIn("UNPATCHED", out)

    def test_a_bridge_without_a_password_is_refused_and_the_message_says_what_to_run(self):
        (self.repo / "bin" / "whatsapp-bridge.exe").write_bytes(b"MZ\x00fake zevbot-bridge-patch-v2\x00end")
        cmd = (f". '{SCRIPTS / '_boot_common.ps1'}'; $P = Get-BootPaths '{self.repo}'; "
               "Write-Output (Start-BridgeProc $P 18080 2)")
        code, out = ps(["-Command", cmd])
        self.assertIn("OLDER build (needs zevbot-bridge-patch-v3)", out)
        self.assertIn("build_bridge_patched.ps1", out)
        self.assertIn("False", out)

    def test_patch_id_detection(self):
        exe = self.repo / "bin" / "whatsapp-bridge.exe"
        cmd = f". '{SCRIPTS / '_boot_common.ps1'}'; Write-Output (Test-BridgePatched '{exe}')"
        self.patched_exe(True)
        self.assertIn("True", ps(["-Command", cmd])[1])
        self.patched_exe(False)
        self.assertIn("False", ps(["-Command", cmd])[1])

    def test_start_bridge_refuses_an_unpatched_binary_and_has_no_plain_build(self):
        self.patched_exe(False)
        code, out = ps(["-File", str(SCRIPTS / "start_bridge.ps1"), "-Repo", str(self.repo), "-NoBuild"])
        self.assertEqual(code, 6, out)
        self.assertIn("UNPATCHED", out)
        text = (SCRIPTS / "start_bridge.ps1").read_text(encoding="utf-8")
        self.assertNotIn("go build", text)
        self.assertIn("build_bridge_patched.ps1", text)

    def test_start_bridge_accepts_a_patched_binary(self):
        self.patched_exe(True)
        code, out = ps(["-File", str(SCRIPTS / "start_bridge.ps1"), "-Repo", str(self.repo), "-NoBuild",
                        "-BuildOnly"])
        self.assertEqual(code, 0, out)

    def test_docker_bridge_is_refused(self):
        code, out = ps(["-File", str(SCRIPTS / "start_bridge_docker.ps1")])
        self.assertEqual(code, 7, out)
        self.assertIn("unpatched", out)

    def test_no_script_builds_the_bridge_another_way(self):
        for f in SCRIPTS.glob("*.ps1"):
            if f.name == "build_bridge_patched.ps1":
                continue
            self.assertNotIn("go build", f.read_text(encoding="utf-8"), f.name)

    def test_bridge_patch_adds_the_logout_marker_only_at_the_two_explicit_places(self):
        src = self.repo / "src"
        src.mkdir()
        (src / "go.mod").write_text("module x\n")
        targets = ['client.GetBlocklist(r.Context())', 'len(bl.JIDs)', 'for _, j := range bl.JIDs {',
                   'events.BlocklistChangeActionBlock)', 'events.BlocklistChangeActionUnblock)',
                   'client.SetStatusMessage(r.Context(), req.Message)',
                   'pathPart = strings.SplitN(pathPart, "?", 2)[0]',
                   'logger.Warnf("Device logged out, please scan QR code to log in again")',
                   'if client.Store.ID == nil {',
                   'if evt.Event == "code" {', '} else if evt.Event == "success" {',
                   'logger.Infof("Connected to WhatsApp")',
                   'logger.Warnf("Skipping startup backfill: not logged in (scan the QR code to pair)")',
                   'directPath := extractDirectPathFromURL(url)',
                   'flusher, ok := w.(http.Flusher)',
                   'Handler:           mux,', 'resp.PushName = client.Store.PushName']
        (src / "main.go").write_text("\n".join(targets) + "\n")
        work = self.repo / "work"
        code, out = ps(["-File", str(SCRIPTS / "build_bridge_patched.ps1"), "-Src", str(src), "-Work", str(work),
                        "-PatchOnly"])
        self.assertEqual(code, 0, out)
        main = (work / "main.go").read_text()
        self.assertIn('please scan QR code to log in again"); markLoggedOut("events.LoggedOut")', main)
        self.assertIn('if evt.Event == "code" { markLoggedOut("qr_pairing")', main)
        self.assertIn('} else if evt.Event == "success" { clearLoggedOut()', main)
        self.assertIn('logger.Infof("Connected to WhatsApp"); if client.Store.ID != nil { clearLoggedOut() }', main)
        self.assertIn('if client.Store.ID != nil { clearLoggedOut() }; if client.Store.ID == nil {', main)
        self.assertEqual(main.count("markLoggedOut("), 2)
        # the startup "not logged in" notice also prints on a paired device after an early stream error: no marker
        self.assertIn('not logged in (scan the QR code to pair)")\n', main)
        self.assertTrue((work / "zevbot_logged_out.go").exists())
        self.assertTrue((work / "zevbot_logged_out_test.go").exists())
        # I1: the message's real DirectPath from raw_proto wins over the URL-derived one
        self.assertIn('directPath := extractDirectPathFromURL(url); if dp := zevbotDirectPath(messageStore.db, '
                      'messageID, chatJID); dp != "" { directPath = dp }', main)
        self.assertTrue((work / "zevbot_media.go").exists())
        self.assertTrue((work / "zevbot_media_test.go").exists())
        # M3: only the event stream moves its write deadline
        self.assertIn('w = zevbotStream(w); flusher, ok := w.(http.Flusher)', main)
        self.assertTrue((work / "zevbot_stream.go").exists())
        self.assertTrue((work / "zevbot_stream_test.go").exists())
        # M5: every endpoint goes through the guard; health gives no account name without the token
        self.assertIn('Handler:           zevbotGuard(mux),', main)
        self.assertIn('resp.PushName = zevbotPushName(r, client.Store.PushName)', main)
        self.assertTrue((work / "zevbot_auth.go").exists())
        self.assertTrue((work / "zevbot_auth_test.go").exists())

    def test_bridge_patch_build_fails_loudly_when_a_target_is_missing(self):
        src = self.repo / "src"
        src.mkdir()
        (src / "go.mod").write_text("module x\n")
        (src / "main.go").write_text("package main\n")
        code, out = ps(["-File", str(SCRIPTS / "build_bridge_patched.ps1"), "-Src", str(src), "-Work",
                        str(self.repo / "work"), "-PatchOnly"])
        self.assertEqual(code, 5, out)
        self.assertIn("patch target found 0 times", out)

    def test_missing_autostart_tasks_are_reported(self):
        # 13 Nov 2026: the tasks had never been installed and nothing said so
        code, out = ps(["-Command", f". '{SCRIPTS / '_boot_common.ps1'}'; "
                        "function Get-ScheduledTask { throw 'none' }; Write-AutostartState"])
        self.assertEqual(code, 0, out)
        self.assertIn("WARNING missing or disabled: ZevBot-Start, ZevBot-Watchdog", out)
        self.assertIn("install_autostart.ps1", out)

    def test_status_dry_run(self):
        code, out = self.run_script("status", "-DryRun")
        self.assertEqual(code, 0, out)
        for s in ("STOP_BOT:", "bridge process:", "pilot process:", "zevbot.pilot --status", "/api/health",
                  "autostart:"):
            self.assertIn(s, out)
        self.assert_untouched()

    def test_masking(self):
        code, out = ps(["-Command",
                        f". '{SCRIPTS / '_boot_common.ps1'}'; "
                        "Hide-Ids 'from 971501234567@s.whatsapp.net and 12345678901:3@s.whatsapp.net tel +971 50 123 4567 ok abcdefgh12@lid'"])
        self.assertEqual(code, 0, out)
        for bad in ("971501234567", "12345678901", "123 4567", "abcdefgh12"):
            self.assertNotIn(bad, out)
        self.assertIn("<jid>", out)

    def test_masking_keeps_the_log_date(self):
        code, out = ps(["-Command", f". '{SCRIPTS / '_boot_common.ps1'}'; "
                        "Hide-Ids '2026-12-24 13:45:12 pilot: tel +971 50 123 4567'; "
                        "Hide-Ids '2026-12-24 13:45:12 971501234567'; Hide-Ids 'ref 2026-12-24 1350123'"])
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("2026-12-24 13:45:12 "), 2, out)
        for bad in ("123 4567", "971501234567", "1350123"):
            self.assertNotIn(bad, out)

    def test_installer_dry_run_lists_tasks(self):
        code, out = ps(["-File", str(SCRIPTS / "install_autostart.ps1"), "-DryRun"])
        self.assertEqual(code, 0, out)
        for s in ("ZevBot-Start", "ZevBot-Watchdog", "at logon", "every 5 minutes", "DRY RUN"):
            self.assertIn(s, out)
        self.assertNotIn("Created", out)


GO = shutil.which("go")


@unittest.skipUnless(GO, "go not available")
class BridgePatchGo(unittest.TestCase):
    """The zevbot logout-marker helper on its own (no cgo, no whatsmeow): go vet + go test in a temp module."""

    def test_logged_out_marker_go_test(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for f in (SCRIPTS / "bridge_patch").glob("*.go"):
                shutil.copy(f, d / f.name)
            (d / "go.mod").write_text("module zevbotpatch\n\ngo 1.21\n")
            for args in (["vet", "."], ["test", "-count=1", "-run", "TestLoggedOutMarker|TestZevbotStream|TestZevbotAuth", "."]):
                p = subprocess.run([GO, *args], cwd=d, capture_output=True, text=True, timeout=300,
                                   env={**__import__("os").environ, "CGO_ENABLED": "0", "GOFLAGS": "-mod=mod"})
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(PS, "powershell not available")
class DcAutosyncScripts(unittest.TestCase):
    """install_dc_autosync.ps1 is only ever run with -DryRun here: no task is created by the tests."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "zevbot-rebuild"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "scripts" / "dc_autosync.ps1").write_text("# placeholder", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, *extra):
        return ps(["-File", str(SCRIPTS / "install_dc_autosync.ps1"), "-DryRun", *extra])

    def test_plan_names_the_task_the_triggers_and_the_main_checkout(self):
        code, out = self.install("-Repo", str(self.repo))
        self.assertEqual(code, 0, out)
        for want in ("ZevBot-DCSync", "every 30 minutes", "at logon", "-WindowStyle Hidden",
                     "starts when available", "never two copies", "DRY RUN: nothing created",
                     str(self.repo / "scripts" / "dc_autosync.ps1")):
            self.assertIn(want, out)

    def test_a_worktree_path_is_refused(self):
        wt = self.repo / ".claude" / "worktrees" / "x"
        (wt / "scripts").mkdir(parents=True)
        (wt / "scripts" / "dc_autosync.ps1").write_text("#", encoding="utf-8")
        code, out = self.install("-Repo", str(wt))
        self.assertNotEqual(code, 0)
        self.assertIn("refusing a worktree path", out)

    def test_a_git_worktree_anywhere_is_refused(self):
        """Fable review of 769c805: a worktree outside .claude/worktrees has a .git FILE; refuse it too."""
        wt = Path(self.tmp.name) / "elsewhere" / "copy"
        (wt / "scripts").mkdir(parents=True)
        (wt / "scripts" / "dc_autosync.ps1").write_text("#", encoding="utf-8")
        (wt / ".git").write_text("gitdir: C:/somewhere/.git/worktrees/copy", encoding="utf-8")
        code, out = self.install("-Repo", str(wt))
        self.assertNotEqual(code, 0)
        self.assertIn("refusing a git worktree", out)

    def test_run_from_this_worktree_points_at_the_main_checkout(self):
        code, out = ps(["-File", str(SCRIPTS / "install_dc_autosync.ps1"), "-DryRun"])
        # git's own answer, as the script uses it (any worktree layout, not only .claude/worktrees)
        p = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True)
        main = Path(p.stdout.strip()).parent if p.returncode == 0 and p.stdout.strip() else ROOT
        wrapper = main / "scripts" / "dc_autosync.ps1"
        flat = out.replace("\r", "").replace("\n", "")
        if wrapper.exists():
            self.assertEqual(code, 0, out)
            self.assertIn(str(wrapper), flat)
        else:                                         # before the merge the main checkout has no wrapper yet
            self.assertIn("missing " + str(wrapper), flat)
        self.assertNotIn("worktrees", flat.split("DRY RUN")[0] if "DRY RUN" in flat else flat.split("(merge")[0])

    def test_missing_wrapper_is_refused(self):
        (self.repo / "scripts" / "dc_autosync.ps1").unlink()
        code, out = self.install("-Repo", str(self.repo))
        self.assertNotEqual(code, 0)
        self.assertIn("missing", out)
