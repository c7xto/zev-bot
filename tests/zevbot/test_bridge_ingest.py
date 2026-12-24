"""Bridge client contract, SSE reconnect + durable dedupe, and the inbound filter."""
import threading

from zevbot.bridge import (BridgeClient, EventStream, NonLoopbackHost, parse_event, parse_ts,
                          read_linked_account, require_loopback)
from zevbot.ingest import Ingest
from zevbot.pilot import build
from zevbot.state import StateStore

from tests.zevbot.helpers import (BOT, OWNER, SECOND, STRANGER, T0, ZevbotTestCase, event, make_cfg,
                                 make_whatsapp_db, raw_event)


class TestLoopbackOnly(ZevbotTestCase):
    def test_non_loopback_hosts_refused(self):
        for host in ("0.0.0.0", "192.168.1.10", "10.0.0.5", "example.org", "localhost", "", None, "::"):
            with self.assertRaises(NonLoopbackHost, msg=host):
                BridgeClient(host, 8080)

    def test_loopback_literals_accepted(self):
        self.assertEqual(require_loopback("127.0.0.1"), "127.0.0.1")
        self.assertEqual(BridgeClient("::1", 8080).base, "http://[::1]:8080")

    def test_pilot_build_refuses_non_loopback_config(self):
        cfg = make_cfg(8080)
        cfg["bridge"]["host"] = "0.0.0.0"
        with self.assertRaises(NonLoopbackHost):
            build(cfg, log=lambda m: None)


class TestContract(ZevbotTestCase):
    def test_health_and_qr(self):
        c = BridgeClient("127.0.0.1", self.stub.port)
        self.assertEqual(c.health(), {"connected": True, "logged_in": True})
        self.assertIsNone(c.qr_png())  # logged in -> 404
        self.stub.logged_in = False
        self.assertTrue(c.qr_png().startswith(b"\x89PNG"))

    def test_event_parsing(self):
        ev = parse_event({"type": "message", "chat_jid": OWNER, "message_id": "A", "sender": "000000000001",
                          "content": "hi", "timestamp": "2027-01-15T12:00:00.123456789+04:00"})
        self.assertFalse(ev["is_from_me"])       # omitempty: absent means false
        self.assertEqual(ev["timestamp"].microsecond, 123456)
        self.assertIsNone(parse_ts("0001-01-01T00:00:00Z"))
        self.assertIsNone(parse_ts("garbage"))
        self.assertTrue(parse_event({"is_from_me": "yes"})["is_from_me"])

    def test_linked_account_reader(self):
        make_whatsapp_db(self.bridge_data, ["000000000000:12@s.whatsapp.net"])
        self.assertEqual(read_linked_account(self.bridge_data), (BOT, "ok"))
        self.assertEqual(read_linked_account(self.tmp / "nowhere")[1], "linked_db_missing")


class TestStream(ZevbotTestCase):
    def run_stream(self, state, batches, fail_first=0, connects=2):
        self.stub.stream_batches = [list(b) for b in batches]
        self.stub.stream_fail_first = fail_first
        ingest = Ingest(self.cfg(), state, self.clock)
        decisions = []
        stream = EventStream(BridgeClient("127.0.0.1", self.stub.port), lambda ev: decisions.append(ingest.decide(ev)),
                             backoff=(0.01, 0.02), read_timeout=5)
        stream.run(threading.Event(), max_connects=connects)
        return decisions, stream

    def test_reconnect_dedupe_and_cursor_resume(self):
        e1 = raw_event(mid="A", ts=T0 - 30)
        e2 = raw_event(mid="B", ts=T0 - 20)
        e3 = raw_event(chat=SECOND, mid="C", ts=T0 - 10)
        decisions, stream = self.run_stream(self.state, [[e1, e2], [e2, e3]], fail_first=1)
        self.assertEqual(self.stub.stream_requests, 3)  # 503, then two streams
        self.assertEqual([d.reason for d in decisions], ["ok", "ok", "duplicate", "ok"])
        self.assertAlmostEqual(self.state.get_cursor(), T0 - 10)

        # restart: fresh process state from the same SQLite file
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        self.assertAlmostEqual(self.state.get_cursor(), T0 - 10)
        decisions, _ = self.run_stream(self.state, [[e1, e3]], connects=1)
        self.assertEqual([d.reason for d in decisions], ["duplicate", "duplicate"])


class TestIngest(ZevbotTestCase):
    def decide(self, **kw):
        return Ingest(self.cfg(), self.state, self.clock).decide(event(**kw))

    def test_accepts_allowlisted_text_dm(self):
        d = self.decide()
        self.assertEqual((d.action, d.sender_jid, d.text), ("accept", OWNER, "hello"))

    def test_drops(self):
        cases = {
            "from_me": dict(from_me=True, mid="f"),
            "group": dict(chat="120363000000000000@g.us", sender="000000000001", mid="g"),
            "status": dict(chat="status@broadcast", sender="000000000001", mid="s"),
            "broadcast": dict(chat="1700000000@broadcast", sender="000000000001", mid="b"),
            "newsletter": dict(chat="120363000000000001@newsletter", sender="", mid="n"),
            "unresolved_lid": dict(chat="12345678901234@lid", sender="12345678901234", mid="l"),
            "identity_mismatch": dict(chat=OWNER, sender="000000000002", mid="i"),
            "self_chat": dict(chat=BOT, mid="self"),
            "non_message": dict(type_="receipt", mid="r"),
            "stale": dict(chat="000000000002@s.whatsapp.net", sender="000000000002", mid="old", ts=T0 - 601),
            "future_timestamp": dict(mid="fut", ts=T0 + 3600),
            "empty_text": dict(mid="e", content="  "),
        }
        for reason, kw in cases.items():
            self.assertEqual(self.decide(**kw).reason, reason, reason)

    def test_unauthorised_sender_silent_drop(self):
        d = self.decide(chat=STRANGER, mid="x")
        self.assertEqual((d.action, d.reason), ("drop", "sender_not_allowed"))
        self.assertNotIn(STRANGER, d.log_line())

    def test_media_gets_note_only(self):
        d = self.decide(mid="img", media="image", content="caption")
        self.assertEqual((d.action, d.text), ("note", ""))

    def test_duplicate_and_history_flag(self):
        self.assertEqual(self.decide(mid="dup").reason, "ok")
        self.assertEqual(self.decide(mid="dup").reason, "duplicate")
        ev = event(mid="h")
        ev["history"] = True
        self.assertEqual(Ingest(self.cfg(), self.state, self.clock).decide(ev).reason, "history_sync")

    def test_missing_timestamp_fails_closed(self):
        ev = event(mid="nots")
        ev["timestamp"] = None
        self.assertEqual(Ingest(self.cfg(), self.state, self.clock).decide(ev).reason, "no_timestamp")
