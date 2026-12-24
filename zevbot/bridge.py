"""Client for the pinned upstream whatsapp-bridge REST API.

Every shape here was read from third_party/whatsapp-mcp-server/whatsapp-bridge/main.go (see
docs/PILOT.md, "Verified contract"):
  GET  /api/health         -> {"connected": bool, "logged_in": bool, "push_name"?: str}
  GET  /api/events/stream  -> SSE, "event: message\\ndata: <bridgeEvent JSON>\\n\\n", ": ping" every 15 s,
                              no event ids, no replay of missed events
  POST /api/send           -> body {"recipient", "message"} (+ optional "media_path": a file path the
                              BRIDGE process opens; the extension picks image/audio/video/document and a
                              document is shown to the recipient as filepath.Base(media_path); "message"
                              becomes the caption); 200 {"success": true, "message"};
                              500 {"success": false, "message"}; plain-text 400 (bad body, media file not
                              accessible) /405/413 (media over 64 MiB)/429/503; no idempotency field
  POST /api/download_bytes -> body {"message_id", "chat_jid"}; 200 = raw bytes with Content-Type,
                              Content-Length, X-Media-Type (image|audio|video|document), X-Filename;
                              500 JSON {"success": false, "message"}; 413 text over 20 MiB; 400/405 text
  GET  /api/qr             -> image/png, or 404 (already logged in / no pairing window)
Bridge message store (read-only here): store/messages.db, table messages(id, chat_jid, sender, content,
timestamp, is_from_me, media_type, filename, ...; PRIMARY KEY (id, chat_jid)); rows are written with
INSERT OR REPLACE before the SSE event is emitted (and the event bus drops events when full).
Every request but health carries "Authorization: Bearer <token>" (bridge_data/store/bridge_token, written by the
patched bridge; an older bridge writes none and ignores the header). This client refuses any host that is not a
literal loopback IP and never uses a proxy.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import sqlite3
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from zevbot.config import normalize_account_jid, resolve_repo_path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the bridge never sends one, so a 3xx means something else answered."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Loopback calls must never go through a system or environment proxy, and never follow redirects.
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

SENT, FAILED, UNKNOWN, DRY_RUN = "sent", "failed", "unknown", "dry_run"
INLINE_DOWNLOAD_CAP = 20 << 20   # main.go maxInlineBytes for /api/download_bytes
BRIDGE_MEDIA_CAP = 64 << 20      # main.go maxMediaBytes for /api/send media_path
MAX_DELIVERY_TIMEOUT_S = 300     # main.go accepts delivery_timeout_seconds 1..300
TOKEN_FILE = ("store", "bridge_token")   # under bridge_data: written by the patched bridge (zevbot_auth.go)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")
AUTH_REFUSED = (401, 403)
AUTH_HINT = "bridge token missing or wrong (bridge_data/store/bridge_token)"


def http_reason(code: int) -> str:
    return f"http_{code}" + (f": {AUTH_HINT}" if code in AUTH_REFUSED else "")


# Status codes the bridge returns BEFORE it calls WhatsApp (main.go /api/send): definitely not sent.
DEFINITE_REJECT = {400, 401, 403, 404, 405, 413, 429, 503}


class BridgeError(Exception):
    pass


class NonLoopbackHost(ValueError):
    pass


def require_loopback(host) -> str:
    """Return the literal loopback IP or raise. Host names (even 'localhost') are refused."""
    try:
        ip = ipaddress.ip_address(str(host or "").strip().strip("[]"))
    except ValueError:
        raise NonLoopbackHost("bridge host must be a literal loopback IP such as 127.0.0.1") from None
    if not ip.is_loopback:
        raise NonLoopbackHost("bridge host is not loopback; the bridge API is for this computer only, refusing")
    return str(ip)


@dataclass(frozen=True)
class SendResult:
    status: str            # sent | failed | unknown | dry_run
    http_status: int | None
    detail: str            # never contains the recipient or the bridge's message text


def send_payload(recipient: str, text: str) -> dict:
    """Exact JSON body for POST /api/send (SendMessageRequest: recipient, message)."""
    return {"recipient": recipient, "message": text}


def send_media_payload(recipient: str, media_path: str, caption: str = "") -> dict:
    """Exact JSON body for a file send: SendMessageRequest recipient, message (= caption), media_path."""
    return {"recipient": recipient, "message": caption or "", "media_path": str(media_path)}


def download_payload(message_id: str, chat_jid: str) -> dict:
    """Exact JSON body for POST /api/download_bytes (DownloadMediaRequest: message_id, chat_jid)."""
    return {"message_id": message_id, "chat_jid": chat_jid}


@dataclass(frozen=True)
class MediaBlob:
    data: bytes
    content_type: str      # bridge mimeForFilename(); untrusted
    media_type: str        # X-Media-Type; untrusted
    filename: str          # X-Filename (sender-controlled for documents); never used as a path


_TS_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$")


def parse_ts(value) -> datetime | None:
    """Go time.Time JSON (RFC 3339, up to 9 fraction digits). Zero time or junk -> None."""
    m = _TS_RE.match(str(value or "").strip())
    if not m:
        return None
    frac = (m.group(2) or "")[:7]
    tz = "+00:00" if m.group(3) == "Z" else m.group(3)
    try:
        dt = datetime.fromisoformat(m.group(1) + frac + tz)
    except ValueError:
        return None
    return None if dt.year <= 1 else dt


_DB_TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$")


def parse_db_ts(value) -> datetime | None:
    """Timestamp as mattn/go-sqlite3 stores a time.Time ("2006-01-02 15:04:05.999999999-07:00"); RFC 3339
    is accepted too. No offset, zero time or junk -> None (fail closed)."""
    m = _DB_TS_RE.match(str(value or "").strip())
    if not m:
        return None
    return parse_ts(f"{m.group(1)}T{m.group(2)}{m.group(3) or ''}{m.group(4)}")


def parse_event(data: dict, sse_event: str = "message") -> dict:
    """Normalise one bridgeEvent. Missing is_from_me means false (Go omitempty); any truthy value is true."""
    d = data if isinstance(data, dict) else {}
    return {
        "type": str(d.get("type") or sse_event),
        "chat_jid": str(d.get("chat_jid") or ""),
        "message_id": str(d.get("message_id") or ""),
        "sender": str(d.get("sender") or ""),
        "is_from_me": bool(d.get("is_from_me")),
        "content": str(d.get("content") or ""),
        "media_type": str(d.get("media_type") or ""),
        "timestamp": parse_ts(d.get("timestamp")),
        "history": bool(d.get("history") or d.get("is_history")),  # not emitted by the pinned bridge
    }


class BridgeClient:
    def __init__(self, host, port, timeout: float = 10.0, opener=None, send_timeout: float | None = None,
                 data_dir: Path | str | None = None):
        ip = require_loopback(host)
        self.send_timeout = send_timeout  # HTTP read timeout for /api/send; default delivery timeout + 10 s
        port = int(port)
        if not 0 < port < 65536:
            raise ValueError("bridge port out of range")
        self.base = f"http://[{ip}]:{port}" if ":" in ip else f"http://{ip}:{port}"
        self.timeout = timeout
        self.opener = opener or NOPROXY
        self.data_dir = Path(data_dir) if data_dir else None   # None: health checks only (no token)

    @classmethod
    def from_config(cls, cfg: dict, **kw) -> "BridgeClient":
        return cls(cfg["bridge"]["host"], cfg["bridge"]["port"],
                   data_dir=resolve_repo_path(cfg.get("bridge_data_dir", "bridge_data")), **kw)

    def _auth(self, headers: dict | None = None) -> dict:
        """Headers plus the token, read on every call (a restarted bridge may have written a new one). No file
        (an older bridge without auth) or junk in it: no header. The token is never logged."""
        headers = dict(headers or {})
        if self.data_dir is not None:
            try:
                token = self.data_dir.joinpath(*TOKEN_FILE).read_text(encoding="utf-8-sig").strip()
            except (OSError, ValueError):
                token = ""
            if _TOKEN_RE.fullmatch(token):
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def _open(self, req, timeout):
        return self.opener.open(req, timeout=timeout)

    def health(self) -> dict:
        # With a data dir, health also checks the token: a bridge that would refuse every send counts as down.
        # A new bridge refuses any wrong header, so a missing token file is found too; an older one ignores it.
        headers = self._auth()
        if self.data_dir is not None:
            headers.setdefault("Authorization", "Bearer none")
        req = urllib.request.Request(self.base + "/api/health", method="GET", headers=headers)
        try:
            with self._open(req, self.timeout) as r:
                data = json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
            if isinstance(e, urllib.error.HTTPError):
                e.close()
                if e.code in AUTH_REFUSED:
                    raise BridgeError("health_refused:" + http_reason(e.code)) from None
            raise BridgeError(f"health_unreachable:{type(e).__name__}") from None
        return {"connected": data.get("connected") is True, "logged_in": data.get("logged_in") is True}

    def qr_png(self) -> bytes | None:
        req = urllib.request.Request(self.base + "/api/qr", method="GET", headers=self._auth())
        try:
            with self._open(req, self.timeout) as r:
                if r.headers.get("Content-Type", "").startswith("image/png"):
                    return r.read()
                return None
        except urllib.error.HTTPError as e:
            with e:
                if e.code == 404:
                    return None
                raise BridgeError("qr_" + http_reason(e.code)) from None
        except (urllib.error.URLError, OSError) as e:
            raise BridgeError(f"qr_unreachable:{type(e).__name__}") from None

    def send_text(self, recipient: str, text: str, delivery_timeout_s: int = 15) -> SendResult:
        """One POST, never retried here. Anything that may have reached WhatsApp is UNKNOWN."""
        return self._post_send(send_payload(recipient, text), delivery_timeout_s)

    def send_media(self, recipient: str, media_path: str, caption: str = "",
                   delivery_timeout_s: int = 60) -> SendResult:
        """One POST /api/send with media_path (the bridge reads the file itself). Never retried here."""
        return self._post_send(send_media_payload(recipient, media_path, caption), delivery_timeout_s)

    def _post_send(self, payload: dict, delivery_timeout_s: int) -> SendResult:
        delivery_timeout_s = max(1, min(int(delivery_timeout_s), MAX_DELIVERY_TIMEOUT_S))
        body = json.dumps(payload).encode("utf-8")
        url = f"{self.base}/api/send?delivery_timeout_seconds={delivery_timeout_s}"
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers=self._auth({"Content-Type": "application/json"}))
        try:
            with self._open(req, self.send_timeout or delivery_timeout_s + 10) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                code = e.code
            if code in DEFINITE_REJECT:
                return SendResult(FAILED, code, http_reason(code))
            return SendResult(UNKNOWN, code, f"http_{code}")  # 500: send error OR timeout after dispatch
        except urllib.error.URLError as e:
            if isinstance(e.reason, ConnectionRefusedError):
                return SendResult(FAILED, None, "connection_refused")
            return SendResult(UNKNOWN, None, f"network:{type(e.reason).__name__}")
        except (TimeoutError, socket.timeout, ConnectionError, OSError, http.client.HTTPException) as e:
            # includes IncompleteRead / RemoteDisconnected: the request may have been processed
            return SendResult(UNKNOWN, None, f"network:{type(e).__name__}")
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return SendResult(UNKNOWN, status, "unparseable_response")
        if status == 200 and data.get("success") is True:
            return SendResult(SENT, 200, "ok")
        return SendResult(UNKNOWN, status, "unexpected_response")

    def download_media(self, message_id: str, chat_jid: str, max_bytes: int,
                       timeout: float | None = None) -> MediaBlob:
        """POST /api/download_bytes. Refuses (BridgeError) anything over max_bytes BEFORE reading the body
        when Content-Length says so, and never reads more than max_bytes + 1 bytes."""
        max_bytes = max(0, min(int(max_bytes), INLINE_DOWNLOAD_CAP))
        body = json.dumps(download_payload(message_id, chat_jid)).encode("utf-8")
        req = urllib.request.Request(self.base + "/api/download_bytes", data=body, method="POST",
                                     headers=self._auth({"Content-Type": "application/json"}))
        try:
            with self._open(req, timeout or max(self.timeout, 60.0)) as r:
                if r.status != 200:
                    raise BridgeError(f"download_http_{r.status}")
                try:
                    length = int(r.headers.get("Content-Length", "-1"))
                except ValueError:
                    length = -1
                if length > max_bytes:
                    raise BridgeError("media_too_large")
                data = r.read(max_bytes + 1)
                headers = r.headers
        except urllib.error.HTTPError as e:
            with e:
                code = e.code
            raise BridgeError("media_too_large" if code == 413 else "download_" + http_reason(code)) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise BridgeError(f"download_unreachable:{type(e).__name__}") from None
        if len(data) > max_bytes:
            raise BridgeError("media_too_large")
        return MediaBlob(data, str(headers.get("Content-Type") or ""), str(headers.get("X-Media-Type") or ""),
                         str(headers.get("X-Filename") or ""))

    def open_stream(self, read_timeout: float):
        req = urllib.request.Request(self.base + "/api/events/stream", method="GET",
                                     headers=self._auth({"Accept": "text/event-stream"}))
        return self._open(req, read_timeout)


class EventStream:
    """SSE consumer with reconnect + capped exponential backoff.

    The bridge keeps no event ids and does not replay: events emitted while we are disconnected are
    lost from the stream. Durable dedupe lives in zevbot.state (seen ids), not here.
    """

    def __init__(self, client: BridgeClient, on_event, backoff=(1, 2, 4, 8, 16, 30, 60),
                 read_timeout: float = 45.0, log=None, on_connect=None, on_disconnect=None):
        self.client = client
        self.on_event = on_event
        # Gap hooks: the pilot records the disconnected interval and re-reads the bridge's message store
        # after every (re)connect, because the stream itself never replays.
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.backoff = tuple(backoff)
        self.read_timeout = read_timeout   # bridge pings every 15 s; silence past this = reconnect
        self.log = log or (lambda msg: None)
        self.connects = 0

    def _dispatch(self, event: str, data: str) -> None:
        try:
            payload = json.loads(data)
        except ValueError:
            self.log("stream: unparseable event dropped")
            return
        try:
            self.on_event(parse_event(payload, event))
        except Exception as e:  # one bad event must not kill the stream; no content in the log
            self.log(f"stream: handler error {type(e).__name__}")

    def _hook(self, fn) -> None:
        if fn is None:
            return
        try:
            fn()
        except Exception as e:  # a failing hook must not kill the stream
            self.log(f"stream: hook error {type(e).__name__}")

    def connect_once(self, stop: threading.Event) -> None:
        with self.client.open_stream(self.read_timeout) as resp:
            self.connects += 1
            self.log("stream: connected")
            self._hook(self.on_connect)
            event, data = "message", []
            for raw in resp:
                if stop.is_set():
                    return
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if data:
                        self._dispatch(event, "\n".join(data))
                    event, data = "message", []
                elif line.startswith(":"):
                    continue  # ": ping - <time>"
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    v = line[5:]
                    data.append(v[1:] if v.startswith(" ") else v)

    def run(self, stop: threading.Event, max_connects: int | None = None) -> None:
        attempt = 0
        while not stop.is_set():
            before = self.connects
            try:
                self.connect_once(stop)
                reason = "stream ended"
            except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
                reason = f"stream error {type(e).__name__}"
                if isinstance(e, urllib.error.HTTPError) and e.code in AUTH_REFUSED:
                    reason = "stream refused " + http_reason(e.code)
            if self.connects > before:
                attempt = 0  # it did connect; start the backoff over
                self._hook(self.on_disconnect)
            if stop.is_set() or (max_connects is not None and self.connects >= max_connects):
                return
            delay = self.backoff[min(attempt, len(self.backoff) - 1)]
            attempt += 1
            self.log(f"stream: {reason}; reconnect in {delay}s")
            stop.wait(delay)


def read_linked_account(bridge_data_dir: Path | str) -> tuple[str | None, str]:
    """The bridge's linked account, read-only from whatsmeow's own store.

    The pinned bridge exposes no own-JID endpoint (/api/health carries only connected, logged_in,
    push_name). whatsmeow keeps the paired device in <workdir>/store/whatsapp.db, table
    whatsmeow_device, column jid ('<user>:<device>@s.whatsapp.net'). Exactly one row is required;
    anything else fails closed.
    """
    db = Path(bridge_data_dir) / "store" / "whatsapp.db"
    if not db.is_file():
        return None, "linked_db_missing"
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute("SELECT jid FROM whatsmeow_device").fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        return None, f"linked_db_error:{type(e).__name__}"
    if len(rows) != 1:
        return None, f"linked_device_rows:{len(rows)}"
    jid = normalize_account_jid(rows[0][0])
    return (jid, "ok") if jid else (None, "linked_jid_unparseable")


# ---------------- SSE-gap safety net: the bridge's own message store, read-only ----------------
MESSAGE_COLUMNS = ("id", "chat_jid", "sender", "content", "timestamp", "is_from_me", "media_type", "filename")


def db_row_event(row) -> dict:
    """One messages row -> the same normalised dict parse_event() returns for a stream event."""
    mid, chat, sender, content, ts, from_me, media_type, _filename = row
    return {
        "type": "message",
        "chat_jid": str(chat or ""),
        "message_id": str(mid or ""),
        "sender": str(sender or ""),
        "is_from_me": bool(from_me),
        "content": str(content or ""),
        "media_type": str(media_type or ""),
        "timestamp": parse_db_ts(ts),
        "history": False,
    }


def read_bridge_messages(db_path: Path | str, after_rowid: int | None, limit: int = 500
                         ) -> tuple[list[tuple[int, dict]], str]:
    """([(rowid, event)], reason) from store/messages.db, opened read-only (URI mode=ro).

    after_rowid None = first scan: the newest `limit` rows. Otherwise rows with rowid > after_rowid in
    rowid order (INSERT OR REPLACE gives a re-stored row a new rowid; dedupe by message id catches it).
    """
    db = Path(db_path)
    if not db.is_file():
        return [], "messages_db_missing"
    cols = ", ".join(MESSAGE_COLUMNS)
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            if after_rowid is None:
                rows = con.execute(f"SELECT rowid, {cols} FROM messages ORDER BY rowid DESC LIMIT ?",
                                   (int(limit),)).fetchall()
                rows.reverse()
            else:
                rows = con.execute(f"SELECT rowid, {cols} FROM messages WHERE rowid > ? ORDER BY rowid LIMIT ?",
                                   (int(after_rowid), int(limit))).fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        return [], f"messages_db_error:{type(e).__name__}"
    return [(int(r[0]), db_row_event(r[1:])) for r in rows], "ok"


def read_chat_tail(db_path: Path | str, chat_jid: str, limit: int = 12) -> list[dict]:
    """The newest `limit` rows of ONE chat from store/messages.db (read-only), oldest first, as the same normalised
    dicts the stream gives. Both directions: the responder needs what the bot sent, not only what came in. Any
    problem (no file, locked, bad rows) -> [] so a reply never waits on it."""
    db = Path(db_path)
    if not db.is_file():
        return []
    cols = ", ".join(MESSAGE_COLUMNS)
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(f"SELECT {cols} FROM messages WHERE chat_jid = ? ORDER BY rowid DESC LIMIT ?",
                               (str(chat_jid), int(limit))).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    rows.reverse()
    from zevbot.codes import is_code_card                 # the model reads this tail: no login code in it
    return [e for e in (db_row_event(r) for r in rows) if not is_code_card(e.get("content"))]


# ---------------- bind-exposure self-check ----------------
def local_ipv4_addrs() -> list[str]:
    """This machine's non-loopback IPv4 addresses. No packets leave the host: the UDP 'connect' only
    asks the OS which source address it would route from."""
    addrs: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1, never contacted
            addrs.add(s.getsockname()[0])
    except OSError:
        pass
    out = []
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if not ip.is_loopback and not ip.is_unspecified:
            out.append(a)
    return sorted(out)


def mask_ip(addr: str) -> str:
    return "*.*.*." + str(addr).rsplit(".", 1)[-1]


def bind_exposure(port: int, addrs: list[str] | None = None, timeout: float = 0.5) -> tuple[bool, str]:
    """(ok, reason). Fails if the bridge port accepts a TCP connection on any non-loopback address of
    this machine, i.e. the unauthenticated API is reachable from the LAN."""
    addrs = local_ipv4_addrs() if addrs is None else list(addrs)
    for a in addrs:
        try:
            with socket.create_connection((a, int(port)), timeout=timeout):
                return False, f"bridge_port_reachable_on_{mask_ip(a)}"
        except OSError:
            continue
    return True, "ok" if addrs else "ok_no_lan_ipv4"
