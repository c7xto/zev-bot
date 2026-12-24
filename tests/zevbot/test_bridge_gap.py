"""M3: the event stream is no longer cut every 5 minutes, so catch-up ends and the 600 s stale rule applies. A message
delayed by a gap the stream cannot see (bridge off WhatsApp, PC asleep) is still handled; any other stale one is told
to the owner."""
import socket
import threading

from zevbot.bridge import BridgeClient, EventStream
from zevbot.ingest import Ingest
from zevbot.outbox import Outbox
from zevbot.pilot import Pilot

from tests.zevbot.helpers import (OWNER, SECOND, STRANGER, T0, ZevbotTestCase, FakeResponder, event,
                                 make_whatsapp_db, BOT)

ADMIN = "000000000004@s.whatsapp.net"
APPROVER = "000000000005@s.whatsapp.net"
CM = "000000000006@s.whatsapp.net"


class TestGap(ZevbotTestCase):
    def setUp(self):
        super().setUp()
        make_whatsapp_db(self.bridge_data, [BOT.replace("@", ":12@")])
        cfg = self.live_cfg()
        outbox = Outbox(cfg, self.state, bridge=BridgeClient("127.0.0.1", self.stub.port), clock=self.clock,
                        exposure_check=self.exposure, stop_file=self.stop_file)
        self.pilot = Pilot(cfg, self.state, outbox, FakeResponder(), log=lambda m: None, clock=self.clock,
                           bridge=BridgeClient("127.0.0.1", self.stub.port), stop_file=self.stop_file)
        self.pilot.start()
        self.run_for(20 * 60)                        # catch-up over

    def run_for(self, seconds):
        """The housekeeping turns of a running pilot."""
        for _ in range(int(seconds // 30)):
            self.clock.t += 30
            self.pilot.watch_gap()
            self.pilot.jobs.heartbeat()

    def skipped_cards(self):
        self.clock.t += 31                           # the card waits a moment so that one card names every chat
        self.pilot.jobs.heartbeat()
        self.pilot.pump()
        return [s["body"] for s in self.stub.sends if "Old message" in s["body"]["message"]]

    def intake(self, **kw):
        return self.pilot.intake(event(**kw))

    def test_bridge_off_whatsapp_counts_as_downtime(self):
        self.stub.connected = False
        sent_at = self.clock.t + 60
        self.run_for(30 * 60)
        self.stub.connected = True                    # the queued message arrives before the next health check
        self.assertEqual(self.intake(mid="a", ts=sent_at)["action"], "queued")
        self.run_for(20 * 60)                        # ... and also long after it
        self.assertEqual(self.intake(mid="b", ts=sent_at + 5)["action"], "queued")
        self.assertEqual(self.skipped_cards(), [])

    def test_a_sleeping_pc_counts_as_downtime(self):
        sent_at = self.clock.t + 600
        self.clock.t += 2 * 3600                      # asleep: no housekeeping turn, the message is read first
        self.assertEqual(self.intake(mid="a", ts=sent_at)["action"], "queued")

    def test_a_stale_message_is_told_to_the_owner(self):
        res = self.intake(chat=SECOND, mid="a", ts=self.clock.t - 700)
        self.assertEqual(res, {"action": "drop", "reason": "stale"})
        cards = self.skipped_cards()
        self.assertEqual([c["recipient"] for c in cards], [OWNER])
        self.assertIn("***0002", cards[0]["message"])
        self.assertNotIn("hello", cards[0]["message"])

    def test_one_card_in_ten_minutes_names_every_chat(self):
        third = "000000000003@s.whatsapp.net"
        self.pilot.ingest.allowed |= {third}
        self.intake(chat=SECOND, mid="a", ts=self.clock.t - 700)
        self.intake(chat=third, mid="b", ts=self.clock.t - 700)
        cards = self.skipped_cards()
        self.assertEqual(len(cards), 1)
        self.assertIn("***0002", cards[0]["message"])
        self.assertIn("***0003", cards[0]["message"])
        self.intake(chat=SECOND, mid="c", ts=self.clock.t - 700)
        self.assertEqual(len(self.skipped_cards()), 1)              # inside the ten minutes: held, not lost
        self.run_for(660)
        self.assertEqual(len(self.skipped_cards()), 2)

    def test_the_owners_own_late_message_is_still_read(self):
        self.assertEqual(self.intake(mid="o", ts=self.clock.t - 700, content="RE sign 1016")["action"], "queued")
        self.assertEqual(self.skipped_cards(), [])

    def test_a_late_order_acts_once(self):
        ts = self.clock.t - 700
        self.assertEqual(self.intake(mid="o", ts=ts, content="RE sign 1016")["action"], "queued")
        self.assertEqual(self.intake(mid="o", ts=ts, content="RE sign 1016")["action"], "drop")

    def test_a_clock_far_ahead_is_said_on_the_card(self):
        self.clock.t += 900
        self.pilot.jobs.heartbeat()                  # the heartbeat runs on the same wrong clock: no gap
        self.intake(chat=SECOND, mid="k", ts=self.clock.t - 900)
        self.assertIn("date and time on the PC", self.skipped_cards()[0]["message"])

    def test_the_gap_watch_never_beats_the_heart(self):
        self.pilot.jobs.heartbeat()
        beat = self.pilot.jobs.last_alive()
        for _ in range(80):                          # housekeeping hangs, the gap thread goes on
            self.clock.t += 30
            self.pilot.watch_gap()
        self.assertEqual(self.clock.t - self.pilot.jobs.last_alive(), 2400)
        self.assertEqual(self.pilot.jobs.last_alive(), beat)

    def test_no_card_for_strangers_or_fresh_messages(self):
        self.intake(chat=STRANGER, mid="s", ts=self.clock.t - 700)
        self.assertEqual(self.intake(mid="n", ts=self.clock.t - 30)["action"], "queued")
        self.assertEqual(self.skipped_cards(), [])


class TestDeadStream(ZevbotTestCase):
    def test_a_silent_connection_is_dropped_by_the_read_timeout(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        self.addCleanup(srv.close)
        held = []

        def serve():
            conn, _ = srv.accept()
            held.append(conn)                          # headers, then nothing: no ping ever
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")

        threading.Thread(target=serve, daemon=True).start()
        lines = []
        stream = EventStream(BridgeClient("127.0.0.1", srv.getsockname()[1]), lambda ev: None, backoff=(0.01,),
                             read_timeout=0.3, log=lines.append)
        stream.run(threading.Event(), max_connects=1)
        self.assertEqual(stream.connects, 1)
        for c in held:
            c.close()


class TestLateOrders(ZevbotTestCase):
    def decide(self, chat, mid, age):
        roles = {OWNER: "owner", SECOND: "site", ADMIN: "admin", APPROVER: "approver"}
        cfg = self.cfg(roles=roles, allowed_senders=list(roles) + [CM], approvals={"cm_jid": CM})
        return Ingest(cfg, self.state, self.clock).decide(event(chat=chat, mid=mid, ts=T0 - age, content="OK"))

    def test_owner_admin_and_approver_are_read_however_late_within_the_limit(self):
        for i, chat in enumerate((OWNER, ADMIN, APPROVER, CM)):
            d = self.decide(chat, f"m{i}", 700)
            self.assertIn(d.action, ("accept", "approver"), chat)
            self.assertTrue(d.while_down, chat)              # every guard for a late message still applies
        self.assertEqual(self.decide(SECOND, "s", 700).reason, "stale")
        self.assertEqual(self.decide(OWNER, "old", 15 * 86400).reason, "stale")   # past the limit: the card
        self.assertEqual(self.decide(APPROVER, "old2", 15 * 86400).action, "drop")
