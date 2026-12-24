"""Tests for the gate-review fixes (M2, L1-L5, asymmetric allowlists, bridge scripts)."""
import os
import shutil
import socket
import subprocess
import unittest

from zevbot.bridge import UNKNOWN, BridgeClient, BridgeError, bind_exposure, local_ipv4_addrs
from zevbot.config import REPO, mask_id
from zevbot.outbox import Outbox
from zevbot.pilot import Pilot
from zevbot.responder import PAID_LATCH, History, Responder
from scripts import send_test

from tests.zevbot.helpers import BOT, OWNER, SECOND, ZevbotTestCase, FakeResponder, event, make_whatsapp_db
from tests.zevbot.test_responder_pilot import GOOD_AUTH, FakeRunner, stream_out


class FixCase(ZevbotTestCase):
    def setUp(self):
        super().setUp()
        make_whatsapp_db(self.bridge_data, ["000000000000:7@s.whatsapp.net"])
        self.dry_path = self.tmp / "dry_run.jsonl"

    def outbox(self, cfg, **kw):
        kw.setdefault("bridge", BridgeClient("127.0.0.1", self.stub.port))
        kw.setdefault("exposure_check", lambda: (True, "ok"))
        return Outbox(cfg, self.state, clock=self.clock, stop_file=self.stop_file, dry_run_path=self.dry_path, **kw)

    def send_one(self, ob, key="k1", recipient=OWNER):
        item = ob.enqueue(recipient, "Synthetic reply.", key, self.clock() - 5)
        return ob.flush()[0] if item["status"] == "queued" else item


class TestBindExposure(FixCase):
    def test_reachable_port_is_reported_masked(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        try:
            ok, why = bind_exposure(srv.getsockname()[1], addrs=["127.0.0.1"])
        finally:
            srv.close()
        self.assertFalse(ok)
        self.assertEqual(why, "bridge_port_reachable_on_*.*.*.1")

    def test_closed_port_and_no_addresses_pass(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertTrue(bind_exposure(port, addrs=["127.0.0.1"], timeout=0.3)[0])
        self.assertEqual(bind_exposure(port, addrs=[]), (True, "ok_no_lan_ipv4"))

    def test_local_addresses_exclude_loopback(self):
        for a in local_ipv4_addrs():
            self.assertFalse(a.startswith("127."))

    def test_exposed_bridge_blocks_live_send(self):
        ob = self.outbox(self.live_cfg(), exposure_check=lambda: (False, "bridge_port_reachable_on_*.*.*.5"))
        res = self.send_one(ob)
        self.assertEqual(res["status"], "blocked")
        self.assertIn("bridge_connected:bridge_port_reachable", res["reason"])
        self.assertEqual(self.stub.sends, [])

    def test_exposure_check_error_fails_closed_and_is_cached(self):
        calls = []

        def check():
            calls.append(1)
            return (True, "ok")
        ob = self.outbox(self.live_cfg(rate_limit={"max": 50, "window_s": 60}), exposure_check=check)
        self.send_one(ob, key="a")
        self.send_one(ob, key="b")
        self.assertEqual(len(calls), 1)            # cached
        self.clock.t += 301
        self.send_one(ob, key="c")
        self.assertEqual(len(calls), 2)            # re-checked after linked_recheck_s
        bad = self.outbox(self.live_cfg(), exposure_check=lambda: 1 / 0)
        self.assertIn("exposure_check_error", self.send_one(bad, key="d")["reason"])

    def test_send_test_refuses_when_exposed(self):
        out = []
        rc = send_test.main(["--i-confirm"], cfg=self.live_cfg(), bridge=BridgeClient("127.0.0.1", self.stub.port),
                            state=self.state, stop_file=self.stop_file, out=out.append, clock=self.clock,
                            exposure_check=lambda: (False, "bridge_port_reachable_on_*.*.*.5"))
        text = "\n".join(out)
        self.assertEqual(rc, 1)
        self.assertIn("bind_loopback_only", text)
        self.assertEqual(self.stub.sends, [])
        self.assertNotIn(OWNER, text)


class TestNoRedirect(FixCase):
    def test_send_redirect_not_followed_and_unknown(self):
        self.stub.send_status = 302
        res = BridgeClient("127.0.0.1", self.stub.port).send_text(OWNER, "x")
        self.assertEqual(res.status, UNKNOWN)
        self.assertEqual(len(self.stub.sends), 1)

    def test_health_redirect_is_error(self):
        self.stub.health_redirect = True
        with self.assertRaises(BridgeError):
            BridgeClient("127.0.0.1", self.stub.port).health()
        self.assertEqual(self.stub.health_calls, 1)


class TestIncompleteRead(FixCase):
    def test_truncated_response_is_unknown_not_retried(self):
        self.stub.send_status = "partial"
        logs = []
        ob = self.outbox(self.live_cfg(), log=logs.append)
        res = self.send_one(ob, key="p1")
        self.assertEqual(res["status"], "unknown")
        self.assertEqual(self.state.outbox_get("p1")["status"], "unknown")
        self.assertTrue(any("manual review" in l for l in logs))
        self.assertEqual(ob.flush(), [])
        self.assertEqual(self.send_one(ob, key="p1")["reason"], "duplicate_key")
        self.assertEqual(len(self.stub.sends), 1)


class TestResponderHardening(FixCase):
    def responder(self, runner):
        return Responder(self.cfg(roles={OWNER: "owner"}), history=History(self.tmp / "s"), runner=runner,
                         auth_check=self.auth, claude_path="claude-fake", clock=self.clock,
                         mcp_config=self.tmp / "mcp.json")

    def auth(self, claude, env):
        self.auth_envs.append(env)
        return dict(GOOD_AUTH)

    def setUp(self):
        super().setUp()
        self.auth_envs = []

    def test_claude_config_dir_stripped(self):
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.tmp / "other-login")
        runner = FakeRunner((0, stream_out("ok")))
        self.responder(runner).answer(OWNER, "q")
        self.assertNotIn("CLAUDE_CONFIG_DIR", runner.calls[0]["env"])
        self.assertNotIn("CLAUDE_CONFIG_DIR", self.auth_envs[0])

    def test_paid_latch_refuses_until_restart(self):
        paid = FakeRunner((0, stream_out("x", key_source="ANTHROPIC_API_KEY")))
        self.assertEqual(self.responder(paid).answer(OWNER, "q").status, "paid_auth_detected")
        self.assertTrue(PAID_LATCH.is_set())
        good = FakeRunner((0, stream_out("fine")))
        self.assertEqual(self.responder(good).answer(OWNER, "q").status, "paid_latched")
        self.assertEqual(good.calls, [])

    def test_prompt_on_stdin_not_argv(self):
        runner = FakeRunner((0, stream_out("ok")))
        self.responder(runner).answer(OWNER, "distinctive question text")
        cmd = runner.calls[0]["cmd"]
        self.assertFalse(any("distinctive question text" in c for c in cmd))
        self.assertIn("distinctive question text", runner.calls[0]["stdin"])
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "text")
        self.assertEqual(cmd[1], "-p")


class TestBotNormalisation(FixCase):
    def test_bot_with_device_suffix_never_a_recipient(self):
        cfg = self.live_cfg(bot_account_jid="000000000000:5@s.whatsapp.net",
                            allowed_recipients=[OWNER, BOT, "000000000000:5@s.whatsapp.net"])
        ob = self.outbox(cfg)
        for r in (BOT, "000000000000:5@s.whatsapp.net"):
            self.assertEqual(ob.enqueue(r, "x", "b-" + r, self.clock())["reason"], "recipient_not_allowed")
        self.assertTrue(ob.recipient_ok(OWNER))
        self.assertEqual(self.stub.sends, [])


class TestAsymmetricAllowlists(FixCase):
    def test_sender_allowed_recipient_not_allowed_live(self):
        cfg = self.live_cfg(allowed_senders=[OWNER, SECOND], allowed_recipients=[OWNER])
        fake = FakeResponder("Synthetic answer.")
        ob = self.outbox(cfg)
        p = Pilot(cfg, self.state, ob, fake, clock=self.clock, stop_file=self.stop_file, log=lambda m: None)
        res = p.handle(event(chat=SECOND, mid="asym"))
        self.assertEqual(fake.calls, [(SECOND, "hello")])
        self.assertEqual((res["action"], res["reason"]), ("refused", "recipient_not_allowed"))
        self.assertEqual(self.stub.sends, [])
        self.assertFalse(self.dry_path.exists())


class TestBridgeScripts(unittest.TestCase):
    NATIVE = REPO / "scripts" / "start_bridge.ps1"
    DOCKER = REPO / "scripts" / "start_bridge_docker.ps1"

    def test_parse_only(self):
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            self.skipTest("PowerShell not available")
        for path in (self.NATIVE, self.DOCKER):
            cmd = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                   f"'{path}', [ref]$null, [ref]$e); $e.Count")
            out = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                                 text=True, timeout=60)
            self.assertEqual(out.stdout.strip(), "0", path.name)

    def test_native_refusal_checks_present(self):
        t = self.NATIVE.read_text(encoding="utf-8")
        self.assertIn('if ($Bind -ne "127.0.0.1") { Refuse', t)
        self.assertIn('$env:WA_BRIDGE_BIND = "127.0.0.1"', t)
        self.assertIn('"WHATSAPP_WEBHOOK_URL"', t)
        self.assertIn('$_.LocalAddress -ne "127.0.0.1"', t)       # post-launch listener check
        self.assertIn("config bridge.host must be 127.0.0.1", t)

    def test_docker_publish_is_loopback_only(self):
        t = self.DOCKER.read_text(encoding="utf-8")
        self.assertIn('if ($Publish -ne "127.0.0.1") { Refuse', t)
        self.assertIn('$mapping = "127.0.0.1:${port}:8080"', t)
        self.assertNotIn("0.0.0.0:", t)
        self.assertNotIn("--env-file", t)
        self.assertNotIn("-e WHATSAPP_WEBHOOK", t)
        self.assertIn("--restart no", t)
        self.assertIn('$Name  = "zevbot-bridge"', t)
        self.assertIn("/app/store", t)
        self.assertIn('$_.LocalAddress -ne "127.0.0.1"', t)
