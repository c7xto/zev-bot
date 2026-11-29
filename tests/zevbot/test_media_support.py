"""Shared offline support for the media / jobs / files tests (no tests in this module).

MediaBridgeStub imitates the verified bridge contract on 127.0.0.1 only: GET /api/health,
POST /api/download_bytes (raw bytes + Content-Type / X-Media-Type / X-Filename, 413 / 500 errors) and
POST /api/send (records the JSON body, including media_path). Synthetic ids, bytes and text only.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from zevbot.bridge import BridgeClient
from zevbot.config import merge
from zevbot.jobs import JobStore
from zevbot.outbox import Outbox
from zevbot.pilot import Pilot
from tests.zevbot.helpers import BOT, OWNER, SECOND, ZevbotTestCase, make_whatsapp_db

JPG = b"\xff\xd8\xff\xe0" + b"synthetic-jpeg" * 8
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-png" * 8
PDF = b"%PDF-1.4\n% synthetic\n"
OGG = b"OggS" + b"\x00" * 40
GROUP = "120363000000000001@g.us"
OTHER_GROUP = "120363000000000002@g.us"


class MediaBridgeStub:
    def __init__(self):
        self.connected = True
        self.logged_in = True
        self.media: dict[tuple[str, str], dict] = {}
        self.downloads: list[dict] = []
        self.sends: list[dict] = []
        self.send_status = 200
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

            def do_GET(self):
                if self.path.split("?", 1)[0] == "/api/health":
                    return self._json(200, {"connected": stub.connected, "logged_in": stub.logged_in})
                self.send_error(404)

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                if path == "/api/download_bytes":
                    stub.downloads.append(body)
                    m = stub.media.get((body.get("message_id"), body.get("chat_jid")))
                    if m is None:
                        return self._json(500, {"success": False, "message": "failed to find message"})
                    if m.get("status") == 413:
                        return self.send_error(413, "too large")
                    data = m["data"]
                    self.send_response(200)
                    self.send_header("Content-Type", m["ctype"])
                    self.send_header("Content-Length", str(m.get("length", len(data))))
                    self.send_header("X-Media-Type", m["mtype"])
                    self.send_header("X-Filename", m["filename"])
                    self.end_headers()
                    self.wfile.write(data[: m.get("length", len(data))])
                    return
                if path == "/api/send":
                    stub.sends.append({"body": body, "query": self.path.split("?", 1)[1] if "?" in self.path else ""})
                    if stub.send_status == 200:
                        return self._json(200, {"success": True, "message": "Message sent"})
                    if stub.send_status == 500:
                        return self._json(500, {"success": False, "message": "Error sending message: deadline"})
                    return self.send_error(stub.send_status, "rejected")
                self.send_error(404)

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass

        self.httpd = QuietServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def add(self, mid, chat, data, ctype, mtype, filename, **extra):
        self.media[(mid, chat)] = {"data": data, "ctype": ctype, "mtype": mtype, "filename": filename, **extra}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeInterceptor:
    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def __call__(self, event, role, cfg):
        self.calls.append((dict(event), role))
        return self.result


class MediaCase(ZevbotTestCase):
    def setUp(self):
        super().setUp()
        self.mstub = MediaBridgeStub()
        self.addCleanup(self.mstub.close)
        self.work = self.tmp / "work"
        self.out = self.tmp / "outdir"
        self.dry_path = self.tmp / "dry_run.jsonl"
        make_whatsapp_db(self.bridge_data, ["000000000000:7@s.whatsapp.net"])
        self.stores: list[JobStore] = []

    def tearDown(self):
        for s in self.stores:
            s.close()
        super().tearDown()

    def mcfg(self, live=False, media=None, jobs=None, files=None, **over) -> dict:
        base = {"bot_account_jid": BOT, "owner_jid": OWNER, "allowed_senders": [OWNER, SECOND],
                "allowed_recipients": [OWNER, SECOND], "SEND_ENABLED": live, "DRY_RUN": not live,
                "bridge": {"host": "127.0.0.1", "port": self.mstub.port}, "bridge_data_dir": str(self.bridge_data),
                "paths": {"work_dir": str(self.work), "out_dir": str(self.out)},
                "media": {"enabled": True, "album_window_s": 60, "capture_group": GROUP, **(media or {})},
                "jobs": {"ack_after_s": 0, "ack_media_after_s": 0, **(jobs or {})},
                "files": files or {}, "send_pacing_s": [0, 0]}
        # production configs give every allowed sender an explicit role (an unroled sender is a silent
        # viewer); tests that pass roles= override per sender
        roles = {OWNER: "owner", SECOND: "site", **(over.pop("roles", None) or {})}
        base.update(over, roles=roles)
        return merge(base)

    def outbox(self, cfg) -> Outbox:
        return Outbox(cfg, self.state, bridge=BridgeClient("127.0.0.1", self.mstub.port), clock=self.clock,
                      stop_file=self.stop_file, dry_run_path=self.dry_path, exposure_check=lambda: (True, "ok"))

    def jobstore(self, name="inbox.db") -> JobStore:
        s = JobStore(self.tmp / name, self.clock)
        self.stores.append(s)
        return s

    def pilot(self, cfg, responder, interceptor=None, jobs=None, messages_db=None, outbox=None):
        ob = outbox or self.outbox(cfg)
        p = Pilot(cfg, self.state, ob, responder, clock=self.clock, stop_file=self.stop_file, log=lambda m: None,
                  jobs=jobs or self.jobstore(), interceptor=interceptor or FakeInterceptor(),
                  messages_db=messages_db or (self.tmp / "no_messages.db"))
        return p, ob

    def dry(self) -> list[dict]:
        if not self.dry_path.exists():
            return []
        return [json.loads(line) for line in self.dry_path.read_text(encoding="utf-8").splitlines()]

    def dry_texts(self) -> list[str]:
        return [d["payload"]["message"] for d in self.dry()]

    def files_outside_work(self) -> list[Path]:
        out = []
        for p in self.tmp.rglob("*"):
            if p.is_file() and self.work not in p.parents and p.suffix in (".jpg", ".png", ".pdf", ".ogg", ".webp"):
                if self.out not in p.parents:
                    out.append(p)
        return out


def make_messages_db(path: Path, rows: list[tuple]) -> Path:
    """Bridge messages table exactly as created in main.go (store/messages.db)."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP)")
    con.execute("CREATE TABLE IF NOT EXISTS messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, "
                "timestamp TIMESTAMP, is_from_me BOOLEAN, media_type TEXT, filename TEXT, url TEXT, media_key BLOB, "
                "file_sha256 BLOB, file_enc_sha256 BLOB, file_length INTEGER, PRIMARY KEY (id, chat_jid), "
                "FOREIGN KEY (chat_jid) REFERENCES chats(jid))")
    con.executemany("INSERT OR REPLACE INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, "
                    "media_type, filename) VALUES (?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path
