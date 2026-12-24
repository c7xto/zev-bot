"""Outbox gates, each tested on its own, against the loopback stub bridge."""
import json
import os

from zevbot.bridge import BridgeClient
from zevbot.config import REPO, load_config, mask_id
from zevbot.outbox import Outbox

from tests.zevbot.helpers import BOT, OWNER, STRANGER, ZevbotTestCase, make_whatsapp_db


class OutboxCase(ZevbotTestCase):
    def setUp(self):
        super().setUp()
        make_whatsapp_db(self.bridge_data, ["000000000000:7@s.whatsapp.net"])
        self.dry_path = self.tmp / "dry_run.jsonl"

    def client(self, **kw):
        return BridgeClient("127.0.0.1", self.stub.port, **kw)

    def outbox(self, cfg, **kw):
        kw.setdefault("bridge", self.client())
        kw.setdefault("exposure_check", lambda: (True, "ok"))
        return Outbox(cfg, self.state, clock=self.clock, stop_file=self.stop_file,
                      dry_run_path=self.dry_path, **kw)

    def send_one(self, ob, key="k1", recipient=OWNER, text="Synthetic reply.", age=5):
        item = ob.enqueue(recipient, text, key, self.clock() - age)
        if item["status"] != "queued":
            return item
        return ob.flush()[0]

    def dry_records(self):
        if not self.dry_path.exists():
            return []
        return [json.loads(l) for l in self.dry_path.read_text(encoding="utf-8").splitlines() if l.strip()]


class TestLiveBaseline(OutboxCase):
    def test_all_gates_pass_sends_exact_payload_once(self):
        res = self.send_one(self.outbox(self.live_cfg()))
        self.assertEqual(res["status"], "sent")
        self.assertEqual(len(self.stub.sends), 1)
        self.assertEqual(self.stub.sends[0]["body"], {"recipient": OWNER, "message": "Synthetic reply."})
        self.assertEqual(self.state.outbox_get("k1")["status"], "sent")


class TestDefaults(OutboxCase):
    def test_example_config_is_send_disabled_dry_run(self):
        cfg = load_config(REPO / "config.example.json")
        self.assertIs(cfg["SEND_ENABLED"], False)
        self.assertIs(cfg["DRY_RUN"], True)
        self.assertFalse(Outbox(cfg, self.state, dry_run_path=self.dry_path).live)

    def test_default_mode_writes_dry_run_record_and_never_calls_send(self):
        res = self.send_one(self.outbox(self.cfg()))
        self.assertEqual(res["status"], "dry_run")
        self.assertEqual(self.stub.sends, [])
        self.assertEqual(self.stub.health_calls, 0)  # dry run never touches the bridge
        rec = self.dry_records()[-1]
        self.assertEqual(rec["endpoint"], "POST /api/send")
        self.assertEqual(rec["payload"], {"recipient": mask_id(OWNER), "message": "Synthetic reply."})
        self.assertNotIn(OWNER, self.dry_path.read_text(encoding="utf-8"))
        self.assertEqual(rec["idempotency_key"], "k1")


class TestFlagGates(OutboxCase):
    def test_send_enabled_must_be_exactly_true(self):
        for value in ("true", 1, "1", None):
            ob = self.outbox(self.cfg(SEND_ENABLED=value, DRY_RUN=False))
            self.assertFalse(ob.live, value)
            self.assertEqual(self.send_one(ob, key=f"se-{value!r}")["status"], "dry_run")
        self.assertEqual(self.stub.sends, [])

    def test_dry_run_must_be_exactly_false(self):
        for value in ("false", 0, None, True):
            ob = self.outbox(self.cfg(SEND_ENABLED=True, DRY_RUN=value))
            self.assertFalse(ob.live, value)
            self.assertEqual(self.send_one(ob, key=f"dr-{value!r}")["status"], "dry_run")
        self.assertEqual(self.stub.sends, [])

    def test_flags_are_snapshotted(self):
        cfg = self.cfg()
        ob = self.outbox(cfg)
        cfg["SEND_ENABLED"], cfg["DRY_RUN"] = True, False  # later mutation has no effect
        self.assertFalse(ob.live)
        self.assertEqual(self.send_one(ob)["status"], "dry_run")
        self.assertEqual(self.stub.sends, [])


class TestKillSwitch(OutboxCase):
    def test_stop_file_blocks_at_enqueue(self):
        self.stop_file.write_text("stop")
        item = self.send_one(self.outbox(self.live_cfg()))
        self.assertEqual((item["status"], item["reason"]), ("refused", "kill_switch"))
        self.assertEqual(self.stub.sends, [])

    def test_env_blocks_at_enqueue(self):
        os.environ["ZEVBOT_KILL"] = "1"
        item = self.send_one(self.outbox(self.live_cfg()))
        self.assertEqual(item["reason"], "kill_switch")
        self.assertEqual(self.stub.sends, [])

    def test_checked_again_just_before_send(self):
        ob = self.outbox(self.live_cfg())
        self.assertEqual(ob.enqueue(OWNER, "x", "k1", self.clock() - 1)["status"], "queued")
        self.stop_file.write_text("stop")
        res = ob.flush()[0]
        self.assertEqual((res["status"], res["reason"]), ("blocked", "kill_switch"))
        self.assertEqual(self.stub.sends, [])


class TestRecipientGate(OutboxCase):
    def test_only_exact_allowed_dm_jids(self):
        ob = self.outbox(self.live_cfg())
        for i, r in enumerate([STRANGER, "120363000000000000@g.us", "status@broadcast", BOT,
                               "000000000001:3@s.whatsapp.net", "000000000001", "+000000000001", None]):
            item = ob.enqueue(r, "x", f"r{i}", self.clock())
            self.assertEqual((item["status"], item["reason"]), ("refused", "recipient_not_allowed"), r)
        self.assertEqual(self.stub.sends, [])


class TestBridgeGates(OutboxCase):
    def test_bridge_not_connected_blocks(self):
        self.stub.connected = False
        res = self.send_one(self.outbox(self.live_cfg()))
        self.assertEqual(res["status"], "blocked")
        self.assertIn("bridge_connected", res["reason"])
        self.assertEqual(self.stub.sends, [])

    def test_bridge_not_logged_in_blocks(self):
        self.stub.logged_in = False
        res = self.send_one(self.outbox(self.live_cfg()))
        self.assertIn("bridge_not_logged_in", res["reason"])
        self.assertEqual(self.stub.sends, [])

    def test_bridge_unreachable_blocks(self):
        ob = self.outbox(self.live_cfg())
        self.stub.close()
        res = self.send_one(ob)
        self.assertEqual(res["status"], "blocked")
        self.assertIn("health_unreachable", res["reason"])
        self.stub = type(self.stub)()  # fresh stub for tearDown

    def test_wrong_linked_account_blocks(self):
        make_whatsapp_db(self.bridge_data, ["000000000077:2@s.whatsapp.net"])
        res = self.send_one(self.outbox(self.live_cfg()))
        self.assertEqual(res["status"], "blocked")
        self.assertIn("linked_account_mismatch", res["reason"])
        self.assertEqual(self.stub.sends, [])

    def test_linked_account_undeterminable_fails_closed(self):
        cases = [("missing", None), ("two_rows", ["000000000000:7@s.whatsapp.net", "000000000000:8@s.whatsapp.net"]),
                 ("lid_only", ["1234:7@lid"])]
        for i, (name, rows) in enumerate(cases):
            data = self.tmp / f"bd-{name}"
            if rows is not None:
                make_whatsapp_db(data, rows)
            res = self.send_one(self.outbox(self.live_cfg(bridge_data_dir=str(data))), key=f"l{i}")
            self.assertEqual(res["status"], "blocked", name)
            self.assertIn("linked_account", res["reason"], name)
        res = self.send_one(self.outbox(self.live_cfg(), linked_reader=lambda: 1 / 0), key="lerr")
        self.assertIn("linked_read_error", res["reason"])
        self.assertEqual(self.stub.sends, [])

    def test_linked_account_rechecked_every_300s(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 50, "window_s": 60}))
        self.assertEqual(self.send_one(ob, key="a")["status"], "sent")
        make_whatsapp_db(self.bridge_data, ["000000000077:2@s.whatsapp.net"])
        self.clock.t += 299
        self.assertEqual(self.send_one(ob, key="b")["status"], "sent")  # cached verdict still valid
        self.clock.t += 2
        res = self.send_one(ob, key="c")
        self.assertIn("linked_account_mismatch", res["reason"])
        self.assertEqual(len(self.stub.sends), 2)


class TestLimits(OutboxCase):
    def test_rate_limit_defers_then_sends_in_order(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 2, "window_s": 60}))
        self.assertEqual([self.send_one(ob, key=f"k{i}", text=f"r{i}")["status"] for i in range(3)],
                         ["sent", "sent", "deferred"])
        self.assertEqual(self.state.outbox_get("k2")["status"], "deferred")
        self.assertEqual(ob.pump(), [])                     # window still full: nothing goes out
        self.assertEqual(len(self.stub.sends), 2)
        self.clock.t += 61
        self.assertEqual(self.send_one(ob, key="k9", text="r9")["status"], "sent")   # the held one went first
        self.assertEqual([x["body"]["message"] for x in self.stub.sends], ["r0", "r1", "r2", "r9"])
        self.assertEqual(self.state.outbox_get("k2")["status"], "sent")

    def test_daily_cap(self):
        ob = self.outbox(self.live_cfg(daily_cap=2, rate_limit={"max": 100, "window_s": 1},
                                       cap_notice={"enabled": False}))   # the notice: test_no_lost_replies
        out = []
        for i in range(3):
            self.clock.t += 5
            out.append(self.send_one(ob, key=f"d{i}"))
        self.assertEqual([o["status"] for o in out], ["sent", "sent", "blocked"])
        self.assertIn("daily_cap", out[2]["reason"])

    def test_expired_at_enqueue_and_at_send(self):
        ob = self.outbox(self.live_cfg())
        self.assertEqual(self.send_one(ob, key="old", age=601)["reason"], "expired")
        self.assertEqual(ob.enqueue(OWNER, "x", "late", self.clock() - 590)["status"], "queued")
        self.clock.t += 20
        res = ob.flush()[0]
        self.assertEqual(res["status"], "expired")
        self.assertEqual(self.stub.sends, [])

    def test_text_length_cap_and_empty(self):
        ob = self.outbox(self.live_cfg(max_reply_chars=10))
        self.assertEqual(self.send_one(ob, key="long", text="x" * 11)["reason"], "too_long")
        self.assertEqual(self.send_one(ob, key="empty", text="   ")["reason"], "empty")
        self.assertEqual(self.stub.sends, [])

    def test_idempotency_key(self):
        ob = self.outbox(self.live_cfg())
        self.assertEqual(self.send_one(ob, key="same")["status"], "sent")
        self.assertEqual(self.send_one(ob, key="same")["reason"], "duplicate_key")
        restarted = self.outbox(self.live_cfg())
        self.assertEqual(self.send_one(restarted, key="same")["reason"], "duplicate_key")
        self.assertEqual(len(self.stub.sends), 1)


class TestUncertainDelivery(OutboxCase):
    def test_5xx_is_unknown_and_never_retried(self):
        self.stub.send_status = 500
        ob = self.outbox(self.live_cfg())
        res = self.send_one(ob, key="u1")
        self.assertEqual(res["status"], "unknown")
        self.assertEqual(ob.flush(), [])                       # nothing left queued
        self.assertEqual(self.send_one(ob, key="u1")["reason"], "duplicate_key")
        self.assertEqual(len(self.stub.sends), 1)
        self.assertEqual([r["key"] for r in self.state.by_status("unknown")], ["u1"])

    def test_timeout_is_unknown_and_never_retried(self):
        self.stub.hang_s = 1.0
        ob = self.outbox(self.live_cfg(), bridge=self.client(send_timeout=0.3))
        res = self.send_one(ob, key="t1")
        self.assertEqual(res["status"], "unknown")
        self.assertEqual(ob.flush(), [])
        self.assertEqual(len(self.stub.sends), 1)

    def test_definite_reject_is_failed_not_retried(self):
        for code in (429, 503, 400):
            self.stub.send_status = code
            res = self.send_one(self.outbox(self.live_cfg(rate_limit={"max": 50, "window_s": 60})), key=f"f{code}")
            self.assertEqual(res["status"], "failed", code)
        self.assertEqual(len(self.stub.sends), 3)

    def test_crash_mid_send_becomes_unknown_on_restart(self):
        self.state.outbox_insert("crash", mask_id(OWNER), "sending")
        from zevbot.state import StateStore
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        self.assertEqual(self.state.outbox_get("crash")["status"], "unknown")
