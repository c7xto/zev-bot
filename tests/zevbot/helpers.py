"""Offline test helpers: a loopback stub imitating the verified bridge contract, fake ids, fake clock.

Fake ids only (000000000000@s.whatsapp.net style). No real bridge, no Claude, no network beyond
127.0.0.1, and loopback calls go through a no-proxy opener.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from zevbot.bridge import parse_event
from zevbot.config import merge
from zevbot.responder import PAID_LATCH, Answer
from zevbot.state import StateStore

# loopback test calls must never go through a system or environment proxy
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

BOT = "000000000000@s.whatsapp.net"
OWNER = "000000000001@s.whatsapp.net"
SECOND = "000000000002@s.whatsapp.net"
STRANGER = "000000000099@s.whatsapp.net"
T0 = 1_800_000_000.0
TZ = timezone(timedelta(hours=4))


class Clock:
    def __init__(self, t: float = T0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def go_ts(epoch: float) -> str:
    """Format like Go's time.Time JSON (RFC 3339 with offset)."""
    return datetime.fromtimestamp(epoch, TZ).isoformat()


def raw_event(chat=OWNER, sender=None, mid="M1", content="hello", from_me=False, media="", ts=T0 - 5,
              type_="message") -> dict:
    d = {"type": type_, "chat_jid": chat, "message_id": mid,
         "sender": sender if sender is not None else chat.split("@", 1)[0],
         "content": content, "timestamp": go_ts(ts)}
    if from_me:
        d["is_from_me"] = True       # omitempty in Go: absent when false
    if media:
        d["media_type"] = media
    return d


def event(**kw) -> dict:
    return parse_event(raw_event(**kw))


def make_cfg(port: int = 9, **over) -> dict:
    base = {"bot_account_jid": BOT, "owner_jid": OWNER, "allowed_senders": [OWNER, SECOND],
            "allowed_recipients": [OWNER, SECOND], "SEND_ENABLED": False, "DRY_RUN": True,
            "bridge": {"host": "127.0.0.1", "port": port},
            # production configs give every allowed sender an explicit role (unroled = silent viewer)
            "roles": {OWNER: "owner", SECOND: "site"},
            "send_pacing_s": [0, 0]}          # pacing has its own tests (test_send_pacing.py)
    base.update(over)
    return merge(base)


def make_whatsapp_db(bridge_data: Path, jids: list[str]) -> Path:
    """Minimal whatsmeow store: whatsmeow_device(jid ...) as in the pinned sqlstore schema."""
    store = Path(bridge_data) / "store"
    store.mkdir(parents=True, exist_ok=True)
    db = store / "whatsapp.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS whatsmeow_device (jid TEXT PRIMARY KEY, lid TEXT, "
                "push_name TEXT NOT NULL DEFAULT '')")
    con.execute("DELETE FROM whatsmeow_device")
    con.executemany("INSERT INTO whatsmeow_device (jid) VALUES (?)", [(j,) for j in jids])
    con.commit()
    con.close()
    return db


class FakeResponder:
    def __init__(self, reply="Synthetic answer.", status="ok"):
        self.calls = []
        self.reply, self.status = reply, status

    def answer(self, sender_jid, text):
        self.calls.append((sender_jid, text))
        return Answer(self.status, self.reply if self.status == "ok" else None)


class StubBridge:
    """Loopback imitation of the pinned bridge: /api/health, /api/send, /api/events/stream, /api/qr."""

    def __init__(self):
        self.connected = True
        self.logged_in = True
        self.send_status = 200
        self.hang_s = 0.0
        self.sends: list[dict] = []
        self.stream_batches: list[list[dict]] = []
        self.stream_fail_first = 0
        self.stream_requests = 0
        self.health_calls = 0
        self.health_redirect = False
        self.token = ""                              # set: every path but health needs it, like zevbot_auth.go
        self.auth_seen: dict[str, list] = {}
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _refused(self, path):
                auth = self.headers.get("Authorization")
                stub.auth_seen.setdefault(path, []).append(auth)
                if not stub.token or (path == "/api/health" and auth is None) or auth == "Bearer " + stub.token:
                    return False
                self.send_error(401, "unauthorized")
                return True

            def _redirect(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.2:1/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if self._refused(path):
                    return
                if path == "/api/health":
                    stub.health_calls += 1
                    if stub.health_redirect:
                        return self._redirect()
                    body = {"connected": stub.connected, "logged_in": stub.logged_in}
                    if stub.logged_in:
                        body["push_name"] = "Fake Bot"
                    return self._json(200, body)
                if path == "/api/qr":
                    if stub.logged_in:
                        return self.send_error(404, "already logged in - no QR active")
                    data = b"\x89PNG\r\n\x1a\nfake"
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    return self.wfile.write(data)
                if path == "/api/events/stream":
                    stub.stream_requests += 1
                    if stub.stream_fail_first > 0:
                        stub.stream_fail_first -= 1
                        return self.send_error(503, "unavailable")
                    batch = stub.stream_batches.pop(0) if stub.stream_batches else []
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    self.wfile.write(b": ping - 2027-01-15T12:00:00+04:00\n\n")
                    for ev in batch:
                        self.wfile.write(f"event: {ev.get('type', 'message')}\ndata: {json.dumps(ev)}\n\n".encode())
                        self.wfile.flush()
                    return  # connection closes: the client must reconnect
                self.send_error(404)

            def do_POST(self):
                if self._refused(self.path.split("?", 1)[0]):
                    self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    return
                if self.path.split("?", 1)[0] != "/api/send":
                    return self.send_error(404)
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                stub.sends.append({"body": body, "query": self.path.split("?", 1)[1] if "?" in self.path else ""})
                if stub.hang_s:
                    time.sleep(stub.hang_s)
                if stub.send_status == 200:
                    return self._json(200, {"success": True, "message": "Message sent"})
                if stub.send_status == 302:
                    return self._redirect()
                if stub.send_status == "partial":  # headers promise 100 bytes, socket closes after 10
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b'{"success"')
                    self.wfile.flush()
                    self.close_connection = True
                    return
                if stub.send_status == 500:
                    return self._json(500, {"success": False, "message": "Error sending message: deadline"})
                self.send_error(stub.send_status, "rejected")

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # a client that timed out on purpose (uncertain-delivery test) aborts the socket

        self.httpd = QuietServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                       daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ZevbotTestCase(unittest.TestCase):
    """Temp dir, stub bridge, no kill switch from the environment, fixed clock."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-test-"))
        self.stub = StubBridge()
        self.clock = Clock()
        self.stop_file = self.tmp / "STOP_BOT"
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ZEVBOT_KILL", None)
        os.environ.pop("ZEVBOT_KILL", None)
        PAID_LATCH.clear()
        self.addCleanup(PAID_LATCH.clear)
        self.exposure = lambda: (True, "ok")
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        self.bridge_data = self.tmp / "bridge_data"

    def tearDown(self):
        self.state.close()
        self.stub.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, **over) -> dict:
        over.setdefault("bridge_data_dir", str(self.bridge_data))
        return make_cfg(self.stub.port, **over)

    def live_cfg(self, **over) -> dict:
        return self.cfg(SEND_ENABLED=True, DRY_RUN=False, **over)
