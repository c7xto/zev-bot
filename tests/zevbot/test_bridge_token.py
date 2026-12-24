"""M5: the bridge API needs the token the bridge writes next to its private state; every client here sends it."""
import threading

from zevbot.bridge import BridgeClient, BridgeError, EventStream, FAILED
from zevbot.outbox import Outbox
from zevbot.pilot import build

from tests.zevbot.helpers import BOT, OWNER, ZevbotTestCase, make_whatsapp_db

TOKEN = "0f" * 32


class TestBridgeToken(ZevbotTestCase):
    def setUp(self):
        super().setUp()
        self.stub.token = TOKEN
        self.client = BridgeClient.from_config(self.cfg())
        b = self.cfg()["bridge"]
        self.client_host, self.client_port = b["host"], b["port"]

    def write_token(self, value=TOKEN):
        (self.bridge_data / "store").mkdir(parents=True, exist_ok=True)
        (self.bridge_data / "store" / "bridge_token").write_text(value + "\n", encoding="ascii")

    def stream(self):
        lines = []
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        EventStream(self.client, lambda ev: None, backoff=(0.05,), read_timeout=5,
                    log=lines.append).run(stop, max_connects=1)
        return "\n".join(lines)

    def test_the_token_goes_with_every_request_but_health(self):
        self.write_token()                                       # written after the client was made
        self.assertEqual(self.client.send_text(OWNER, "x").status, "sent")
        self.assertIn("connected", self.stream())
        self.assertIsNone(self.client.qr_png())                  # 404, not 401
        with self.assertRaisesRegex(BridgeError, "download_http_404"):
            self.client.download_media("M1", OWNER, 1000)
        self.client.health()
        BridgeClient(self.client_host, self.client_port).health()      # no data dir (start scripts, watchdog)
        self.assertEqual(self.stub.auth_seen["/api/health"][-1], None)
        self.assertEqual(self.stub.auth_seen["/api/health"][-2], "Bearer " + TOKEN)
        for path in ("/api/send", "/api/events/stream", "/api/qr", "/api/download_bytes"):
            self.assertEqual(set(self.stub.auth_seen[path]), {"Bearer " + TOKEN}, path)

    def test_without_the_token_every_refusal_says_so(self):
        res = self.client.send_text(OWNER, "x")
        self.assertEqual((res.status, res.http_status), (FAILED, 401))   # definitely not sent
        self.assertIn("bridge_token", res.detail)
        with self.assertRaisesRegex(BridgeError, "bridge_token"):
            self.client.qr_png()
        with self.assertRaisesRegex(BridgeError, "bridge_token"):
            self.client.download_media("M1", OWNER, 1000)
        self.assertIn("bridge_token", self.stream())
        with self.assertRaisesRegex(BridgeError, "bridge_token"):     # deleted token file = bridge down
            self.client.health()

    def test_a_wrong_token_is_never_shown(self):
        self.write_token("ab" * 32)
        res = self.client.send_text(OWNER, "x")
        self.assertEqual(res.http_status, 401)
        self.assertNotIn("abab", res.detail + self.stream())

    def test_a_broken_token_file_sends_no_header(self):
        self.write_token("two\r\nwords")
        self.assertEqual(self.client.send_text(OWNER, "x").http_status, 401)
        self.assertEqual(self.stub.auth_seen["/api/send"], [None])

    def test_a_bom_and_a_space_around_the_token_are_ignored(self):
        self.write_token()
        (self.bridge_data / "store" / "bridge_token").write_bytes(b"\xef\xbb\xbf" + TOKEN.encode() + b" \r\n")
        self.assertEqual(self.client.send_text(OWNER, "x").status, "sent")

    def test_a_wrong_token_is_bridge_down_and_the_note_goes_out_later(self):
        outbox = Outbox(self.live_cfg(), self.state, bridge=self.client, log=lambda m: None, clock=self.clock,
                        stop_file=self.stop_file, exposure_check=self.exposure)
        make_whatsapp_db(self.bridge_data, [BOT.replace("@", ":7@")])
        self.write_token("ab" * 32)
        outbox.enqueue(OWNER, "reply", "k1", self.clock())
        res = outbox.flush()[0]
        self.assertEqual(res["status"], "blocked", res)
        self.assertIn("bridge_connected:", res["reason"])
        self.assertEqual(outbox.notify_failures(), [])
        self.assertEqual(len(self.state.unnotified_failures()), 1)     # not marked as told
        self.write_token()
        outbox.notify_failures()
        self.assertEqual(len(self.stub.sends), 1)

    def test_the_pilot_client_reads_the_configured_bridge_data(self):
        client, state, _outbox, pilot = build(self.cfg(), log=lambda m: None, recover=False)
        try:
            self.assertEqual(client.data_dir, self.bridge_data)
        finally:
            state.close()
