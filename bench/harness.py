"""A real Pilot wired to the loopback stub bridges from tests/zevbot (no network beyond 127.0.0.1, fake ids,
fake clock, fake responder). Shared by bench.stress and the messages-per-event check in bench.run.

Nothing here touches the real bridge, the real state folders or the model: every path is a temp dir.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
from pathlib import Path

from zevbot.bridge import BridgeClient
from zevbot.config import merge
from zevbot.jobs import JobStore
from zevbot.outbox import Outbox
from zevbot.pilot import Pilot
from zevbot.responder import Answer
from zevbot.state import StateStore
from tests.zevbot.helpers import BOT, T0, Clock, StubBridge, event, make_whatsapp_db
from tests.zevbot.test_media_support import JPG, MediaBridgeStub


def fake_jid(i: int) -> str:
    return f"0000000{i:05d}@s.whatsapp.net"   # 12 digits, never a real number


class EchoResponder:
    """Thread-safe fake responder: reply names a hash of (sender, text) so every send can be traced back."""

    def __init__(self, delay_s: float = 0.0, fail_every: int = 0):
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        self.delay_s, self.fail_every = delay_s, fail_every

    @staticmethod
    def tag(sender: str, text: str) -> str:
        return hashlib.sha256(f"{sender}|{text}".encode()).hexdigest()[:10]

    def answer(self, sender_jid, text, attachments=None):
        import time
        if self.delay_s:
            time.sleep(self.delay_s)
        with self._lock:
            self.calls.append((sender_jid, text))
            n = len(self.calls)
        if self.fail_every and n % self.fail_every == 0:
            return Answer("timeout", None)
        return Answer("ok", f"re:{self.tag(sender_jid, text)}")

    def sender_key(self, sender_jid):
        return ""


class Harness:
    """kind='media': MediaBridgeStub (downloads + send). kind='basic': helpers.StubBridge (send failure modes)."""

    def __init__(self, n_senders: int = 2, live: bool = False, kind: str = "media", cfg_over: dict | None = None,
                 clock: Clock | None = None):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-bench-"))
        self.clock = clock or Clock(T0)
        self.kind = kind
        self.stub = MediaBridgeStub() if kind == "media" else StubBridge()
        self.bridge_data = self.tmp / "bridge_data"
        make_whatsapp_db(self.bridge_data, ["000000000000:7@s.whatsapp.net"])
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        self.senders = [fake_jid(i + 1) for i in range(n_senders)]
        self.stop_file = self.tmp / "STOP_BOT"
        self.dry_path = self.tmp / "dry_run.jsonl"
        base = {"bot_account_jid": BOT, "owner_jid": self.senders[0], "allowed_senders": list(self.senders),
                "allowed_recipients": list(self.senders), "SEND_ENABLED": live, "DRY_RUN": not live,
                "bridge": {"host": "127.0.0.1", "port": self.stub.port}, "bridge_data_dir": str(self.bridge_data),
                "paths": {"work_dir": str(self.tmp / "work"), "out_dir": str(self.tmp / "out")},
                "media": {"enabled": True, "album_window_s": 60},
                "jobs": {"ack_after_s": 0},
                "rate_limit": {"max": 10000, "window_s": 60, "per_recipient_max": 10000}, "daily_cap": 100000,
                "send_pacing_s": [0, 0],
                "roles": {s: "owner" for s in self.senders}}
        for k, v in (cfg_over or {}).items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                base[k] = {**base[k], **v}
            else:
                base[k] = v
        self.cfg = merge(base)
        self.stores: list[JobStore] = []
        self.outboxes: list[Outbox] = []

    # ------------------------------------------------------------ wiring
    def outbox(self) -> Outbox:
        ob = Outbox(self.cfg, self.state, bridge=BridgeClient("127.0.0.1", self.stub.port), clock=self.clock,
                    stop_file=self.stop_file, dry_run_path=self.dry_path, exposure_check=lambda: (True, "ok"))
        self.outboxes.append(ob)
        return ob

    def jobstore(self, name: str = "inbox.db") -> JobStore:
        s = JobStore(self.tmp / name, self.clock)
        self.stores.append(s)
        return s

    def pilot(self, responder, jobs: JobStore | None = None, interceptor=None) -> Pilot:
        noop = interceptor or (lambda event, role, cfg: None)
        return Pilot(self.cfg, self.state, self.outbox(), responder, clock=self.clock, stop_file=self.stop_file,
                     log=lambda m: None, jobs=jobs or self.jobstore(), interceptor=noop,
                     messages_db=self.tmp / "no_messages.db")

    # ------------------------------------------------------------ events
    def text(self, sender: str, mid: str, content: str, age_s: float = 5.0) -> dict:
        return event(chat=sender, mid=mid, content=content, ts=self.clock.t - age_s)

    def photo(self, sender: str, mid: str, caption: str = "", age_s: float = 5.0) -> dict:
        if self.kind == "media":
            self.stub.add(mid, sender, JPG, "image/jpeg", "image", f"{mid}.jpg")
        return event(chat=sender, mid=mid, content=caption, media="image", ts=self.clock.t - age_s)

    # ------------------------------------------------------------ observations
    def network_sends(self) -> list[dict]:
        return list(self.stub.sends)

    def dry(self) -> list[dict]:
        if not self.dry_path.exists():
            return []
        return [json.loads(x) for x in self.dry_path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def outbox_rows(self) -> list[dict]:
        rows = self.state.con.execute("SELECT key, status, reason FROM outbox").fetchall()
        return [dict(zip(("key", "status", "reason"), r)) for r in rows]

    def close(self) -> None:
        for s in self.stores:
            try:
                s.close()
            except Exception:
                pass
        try:
            self.state.close()
        except Exception:
            pass
        self.stub.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


def run_workers(pilot: Pilot, n: int = 4, rounds: int = 50) -> None:
    """Drain ready jobs with n concurrent workers (like the pilot's worker pool)."""
    def work():
        for _ in range(rounds):
            if not pilot.run_ready():
                return
    ts = [threading.Thread(target=work, daemon=True) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(120)
