"""QA environment: the REAL Pilot handling code with fakes around it (bench/qa, owner QA lane 18 Nov).

Safety, by construction:
  * SEND_ENABLED false + DRY_RUN true: the outbox's DryRunTransport records every would-be POST in memory and in a
    JSONL file inside the temp dir; no bridge transport is ever built (it exists only in live mode).
  * the bridge object is FakeBridge: health() answers, every other call raises (nothing can reach a network).
  * the model is RecordingModel: it records the text that fell to the chat path and answers a fixed line.
  * the Gmail fetcher is FakeFetcher (nothing found, optional delay); no `claude -p` child is ever started.
  * every path in the config points inside the temp dir: the data is a COPY (copied read-only from
    ../zevbot-state by prepare_real(); the committed regression tests use the suite's synthetic fixtures).
  * every sender is a fake id (0000001xxxxx@s.whatsapp.net); nothing prints a phone number.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from zevbot.bridge import parse_event
from zevbot.config import merge
from zevbot.outbox import Outbox
from zevbot.pilot import Pilot
from zevbot.responder import PAID_LATCH, Answer
from zevbot.state import StateStore

TZ = timezone(timedelta(hours=4))
BOT = "000000000000@s.whatsapp.net"
ROLE_PREFIX = {"owner": "00000010", "admin": "00000020", "dc": "00000030", "site": "00000040",
               "approver": "00000050", "viewer": "00000060", "unknown": "00000090"}
MODEL_REPLY = "Model answer (stub)."


def fake_jid(role: str, n: int) -> str:
    return f"{ROLE_PREFIX[role]}{n:04d}@s.whatsapp.net"


def db_ts(epoch: float) -> str:
    """mattn/go-sqlite3 time.Time text, as the bridge stores it."""
    return datetime.fromtimestamp(epoch, TZ).strftime("%Y-%m-%d %H:%M:%S") + ".123456789+04:00"


def go_ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, TZ).isoformat()


class Clock:
    def __init__(self, t: float):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t


class FakeBridge:
    """Answers health; any other attribute is a would-be network call: recorded, then refused loudly."""

    def __init__(self):
        self.refused: list[str] = []

    def health(self):
        return {"connected": True, "logged_in": True, "push_name": "QA"}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def refuse(*a, **k):
            self.refused.append(name)
            raise RuntimeError(f"FakeBridge: {name} refused (QA harness never sends)")
        return refuse


class RecordingModel:
    """The chat path (claude -p) stubbed: records every text that reached it."""

    def __init__(self, reply: str = MODEL_REPLY):
        self.calls: list[tuple[str, str, str | None]] = []
        self.reply = reply

    def sender_key(self, jid: str) -> str:
        import hashlib
        return hashlib.sha256(("qa:" + jid).encode()).hexdigest()[:32]

    def answer(self, sender_jid, text, attachments=None, quoted=None):
        self.calls.append((sender_jid, text, quoted))
        return Answer("ok", self.reply)


class FakeFetcher:
    """Plays TX.claude_mail_fetcher: finds nothing (or what `found` maps (key, rev) to), after `delay_s`."""

    def __init__(self, delay_s: float = 0.0, found: dict | None = None):
        self.delay_s, self.found, self.calls = delay_s, found or {}, []

    def __call__(self, full, key, rev, returned=False, mail_ids=None):
        self.calls.append((key, rev))
        if self.delay_s:
            time.sleep(self.delay_s)
        return self.found.get((key, rev), {})


@dataclass
class Turn:
    text: str
    sender: str
    role: str
    mid: str
    quote_mid: str | None
    texts: list[str] = field(default_factory=list)       # message bodies "sent" (dry run), in order
    files: list[dict] = field(default_factory=list)      # {"name", "caption", "key"}
    keys: list[str] = field(default_factory=list)        # idempotency keys of every send, in order
    model_calls: int = 0
    logs: list[str] = field(default_factory=list)
    intake: dict | None = None
    error: str | None = None
    elapsed_s: float = 0.0
    bot_mids: list[str] = field(default_factory=list)    # message ids the fake bridge gave the bot's sends
    refused: list[dict] = field(default_factory=list)    # outbox refusals (lost messages)

    @property
    def sends(self) -> int:
        return len(self.texts) + len(self.files)

    def route(self) -> str:
        """Where the message went, from the idempotency keys (tx:, file:, sub:, reply: ...) and the model calls."""
        prefixes = [k.split(":", 1)[0] for k in self.keys]
        for p, name in (("tx", "transmittal"), ("file", "file_request"), ("sub", "submittals"),
                        ("dcfix", "dc_correction"), ("closeout", "closeout"), ("ask", "router_ask")):
            if p in prefixes:
                return name
        if self.model_calls:
            return "chat"
        if any(l.startswith("pilot: transmittal") for l in self.logs):
            return "transmittal"
        if self.intake and self.intake.get("action") == "drop":
            return "dropped"
        return "silent"


class QAEnv:
    """One temp workspace + one Pilot. Many fake senders per role, so cases do not share per-sender state."""

    def __init__(self, data_dir: Path, *, senders_per_role: int = 400, server_roots: list[str] | None = None,
                 gmail_fetch: bool = True, od_patience_s: float = 60.0, fetch_delay_s: float = 0.0,
                 file_roots: list[str] | None = None, t0: float | None = None, keep: bool = False):
        PAID_LATCH.clear()
        self.logs: list[str] = []
        self._log_lock = threading.Lock()
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-qa-"))
        self.keep = keep
        self.clock = Clock(t0 or time.time())
        data_dir = Path(data_dir)
        # the data: a private copy per environment (index files are written to by the cache code)
        (self.tmp / "data").mkdir()
        shutil.copyfile(data_dir / "gmail_index.sqlite", self.tmp / "data" / "gmail_index.sqlite")
        ml = data_dir / "MASTER LOGS.xlsx"
        if ml.is_file():
            shutil.copyfile(ml, self.tmp / "data" / "MASTER LOGS.xlsx")
        self.tx_dir = self.tmp / "tx"
        self.src_tx = data_dir / "tx_src"
        # a real copy (the send guard refuses hard links and symlinks by design)
        if self.src_tx.is_dir():
            shutil.copytree(self.src_tx, self.tx_dir)
        else:
            self.tx_dir.mkdir()
        self.roles: dict[str, list[str]] = {r: [fake_jid(r, i) for i in range(senders_per_role)]
                                            for r in ROLE_PREFIX if r != "unknown"}
        self.unknown = [fake_jid("unknown", i) for i in range(senders_per_role)]
        allowed = [j for js in self.roles.values() for j in js]
        roles = {j: r for r, js in self.roles.items() for j in js if r != "viewer"}
        self.owner = self.roles["owner"][0]
        self.server_roots = server_roots if server_roots is not None else []
        self.cfg = merge({
            "bot_account_jid": BOT, "owner_jid": self.owner, "allowed_senders": allowed,
            "allowed_recipients": allowed, "SEND_ENABLED": False, "DRY_RUN": True,
            "bridge": {"host": "127.0.0.1", "port": 9}, "bridge_data_dir": str(self.tmp / "bridge_data"),
            "paths": {"work_dir": str(self.tmp / "work"), "out_dir": str(self.tmp / "files_out"),
                      "gmail_index": str(self.tmp / "data" / "gmail_index.sqlite"),
                      "master_logs": str(self.tmp / "data" / "MASTER LOGS.xlsx"),
                      "dc_discrepancies": str(self.tmp / "dc" / "discrepancies.sqlite"),
                      "brain_dir": str(self.tmp / "brain")},
            "roles": roles, "default_role": "viewer",
            "media": {"enabled": False},
            "jobs": {"ack_after_s": 0, "ack_media_after_s": 0},
            "files": {"enabled": True, "request_roots": list(file_roots or [])},
            "transmittals": {"dir": str(self.tx_dir), "server_roots": self.server_roots, "gmail_fetch": gmail_fetch},
            "send_pacing_s": [0, 0],
            "rate_limit": {"max": 10 ** 7, "window_s": 60, "per_recipient_max": 10 ** 7}, "daily_cap": 10 ** 7,
            "approvals": {"enabled": False, "owners": [self.owner]},
            "digest": {"enabled": False},
        })
        self.state = StateStore(self.tmp / "state" / "state.db", clock=self.clock)
        self.bridge = FakeBridge()
        self.dry_path = self.tmp / "dry_run.jsonl"
        self.outbox = Outbox(self.cfg, self.state, bridge=self.bridge, clock=self.clock,
                             stop_file=self.tmp / "STOP_BOT", dry_run_path=self.dry_path,
                             exposure_check=lambda: (True, "ok"), log=self._log)
        self.refusals: list[dict] = []          # enqueues the outbox refused (a message that never went out)
        self._wrap_outbox()
        self.model = RecordingModel()
        self.msgdb = self.tmp / "bridge_messages.db"
        con = sqlite3.connect(self.msgdb)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, "
                    "reply_to_sender_jid TEXT, PRIMARY KEY (id, chat_jid))")
        con.commit()
        con.close()
        from zevbot.jobs import JobStore
        self.jobs = JobStore(self.tmp / "state" / "inbox.db", self.clock)
        self.pilot = Pilot(self.cfg, self.state, self.outbox, self.model, clock=self.clock,
                           stop_file=self.tmp / "STOP_BOT", log=self._log, jobs=self.jobs, bridge=self.bridge,
                           interceptor=lambda event, role, cfg: None, messages_db=self.msgdb)
        self.fetcher = FakeFetcher(fetch_delay_s)
        self.pilot.tx_fetcher = self.fetcher
        self.pilot.od_patience_s = od_patience_s
        self._n = 0
        self._bot_n = 0
        self._sent_seen = 0
        self._next_sender = {r: 0 for r in ROLE_PREFIX}

    # ---------- senders ----------
    def new_sender(self, role: str) -> str:
        """A fresh sender of this role (no state from any earlier case)."""
        i = self._next_sender[role]
        self._next_sender[role] += 1
        pool = self.unknown if role == "unknown" else self.roles[role]
        if i >= len(pool):
            raise RuntimeError(f"out of fake senders for role {role}")
        return pool[i]

    def _wrap_outbox(self) -> None:
        ob, refusals = self.outbox, self.refusals
        orig_t, orig_f = ob.enqueue, ob.enqueue_file

        def enqueue(recipient, text, key, origin_ts, klass=None, origin=None):
            res = orig_t(recipient, text, key, origin_ts, klass, origin)
            if res.get("status") != "queued":
                refusals.append({"key": key, "reason": res.get("reason"), "len": len(text or ""), "text": text})
            return res

        def enqueue_file(recipient, path, key, origin_ts, klass, origin, caption=""):
            res = orig_f(recipient, path, key, origin_ts, klass, origin, caption)
            if res.get("status") != "queued":
                refusals.append({"key": key, "reason": res.get("reason"), "len": len(caption or ""),
                                 "text": caption, "file": Path(str(path)).name})
            return res
        ob.enqueue, ob.enqueue_file = enqueue, enqueue_file

    def reset_cache(self) -> None:
        """The cache index and queue files back to the pristine copy (a case's lookups mark 'checked' rows and queue
        fetches; the next case must not inherit them). The PDFs themselves are never changed by a run."""
        for f in ("index.sqlite", "fetch_queue.jsonl", "no_mail.jsonl"):
            src, dest = self.src_tx / f, self.tx_dir / f
            if src.is_file():
                shutil.copyfile(src, dest)
            elif dest.exists():
                dest.unlink()

    def _log(self, msg: str) -> None:
        with self._log_lock:
            self.logs.append(str(msg))

    # ---------- the fake bridge's message store (swipe-replies, "yes" to the last message) ----------
    def _row(self, mid, chat, text, from_me, reply_to=None, ts=None) -> None:
        con = sqlite3.connect(self.msgdb)
        con.execute("INSERT OR REPLACE INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, "
                    "media_type, filename, reply_to_message_id) VALUES (?,?,?,?,?,?,?,?,?)",
                    (mid, chat, chat.split("@")[0], text, db_ts(self.clock() if ts is None else ts), int(from_me),
                     "", "", reply_to))
        con.commit()
        con.close()

    def _collect(self, turn: Turn, sender: str) -> None:
        recs = self.outbox.dry.records
        new, self._sent_seen = recs[self._sent_seen:], len(recs)
        for r in new:
            p = r.get("payload") or {}
            key = str(r.get("idempotency_key") or "")
            turn.keys.append(key)
            self._bot_n += 1
            mid = f"BOT{self._bot_n}"
            turn.bot_mids.append(mid)
            if p.get("media_path") or r.get("class"):
                name = Path(str(p.get("media_path") or "")).name
                turn.files.append({"name": name, "caption": p.get("message") or "", "key": key})
                self._row(mid, sender, (p.get("message") or "") + " " + name, True)
            else:
                turn.texts.append(p.get("message") or "")
                self._row(mid, sender, p.get("message") or "", True)

    def say(self, sender: str, role: str, text: str, quote_mid: str | None = None, step: float = 5.0,
            wait_od: float = 10.0) -> Turn:
        self.clock.t += step
        self._n += 1
        mid = f"QA{self._n}"
        turn = Turn(text, sender, role, mid, quote_mid)
        self._row(mid, sender, text, False, reply_to=quote_mid, ts=self.clock.t - 1)
        m0, l0, r0 = len(self.model.calls), len(self.logs), len(self.refusals)
        ev = parse_event({"type": "message", "chat_jid": sender, "message_id": mid, "sender": sender.split("@")[0],
                          "content": text, "timestamp": go_ts(self.clock.t - 1)})
        t0 = time.perf_counter()
        try:
            turn.intake = self.pilot.intake(ev)
            self.pilot.run_ready()
            self.pilot.wait_on_demand(wait_od)
        except Exception as e:                       # a crash is a finding, never the end of the run
            import traceback
            turn.error = f"{type(e).__name__}: {e}\n" + "".join(traceback.format_exc(limit=6))
        turn.elapsed_s = time.perf_counter() - t0
        turn.model_calls = len(self.model.calls) - m0
        with self._log_lock:
            turn.logs = self.logs[l0:]
        turn.refused = self.refusals[r0:]
        self._collect(turn, sender)
        return turn

    def close(self) -> None:
        try:
            self.pilot.wait_on_demand(5)
            self.pilot.close()
        except Exception:
            pass
        for c in (self.jobs, self.state):
            try:
                c.close()
            except Exception:
                pass
        if not self.keep:
            shutil.rmtree(self.tmp, ignore_errors=True)


def prepare_real(state_dir: Path, master_logs: Path, dest: Path) -> Path:
    """Copy (read-only source) the MASTER LOGS index, the workbook and the cover sheet cache into `dest` once."""
    dest = Path(dest)
    if (dest / "READY").is_file():
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(state_dir) / "gmail_index.sqlite", dest / "gmail_index.sqlite")
    if Path(master_logs).is_file():
        shutil.copyfile(master_logs, dest / "MASTER LOGS.xlsx")
    if (dest / "tx_src").exists():
        shutil.rmtree(dest / "tx_src")
    shutil.copytree(Path(state_dir) / "transmittals", dest / "tx_src")
    (dest / "READY").write_text(json.dumps({"copied": time.time()}), encoding="utf-8")
    return dest
