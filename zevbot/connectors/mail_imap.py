"""IMAP mail connector: any mailbox (Gmail with an app password, Outlook, any IMAP host) into the SAME local mail index
the Gmail path fills, so mail answers, attachment requests and timelines work unchanged. Standard library only.

    python -m zevbot.connectors.mail_imap sync  [--config PATH] [--timeout S]     one fetch round (what autosync runs)
    python -m zevbot.connectors.mail_imap check [--config PATH]                    log in and count, nothing is imported

Selected by config `mail.connector = "imap"`. A missing key (or "gmail") keeps today's Gmail path exactly; nothing in
this module runs for such an install. Design: docs/MAIL_IMAP.md.

  * Read-only: folders are opened with EXAMINE (select(readonly=True)) and every fetch is BODY.PEEK, so nothing is
    marked read, moved, flagged or deleted. The only commands sent are LOGIN, EXAMINE, UID SEARCH, UID FETCH, LOGOUT.
  * The password is never in config.json: the env var named by `mail.imap.password_env` (default ZEVBOT_IMAP_PASSWORD), else the OS keyring when the optional `keyring` package is installed. It is never logged.
  * Output is the page format scripts/gmail_import.py reads ({id, thread_id, date, subject, from, to, cc, labels,
    snippet} + an `attachments` list the importer ignores). zevbot.dc.sync --pages imports it and moves the cursor, so
    the index, its freshness and everything above it are the Gmail path's own.
  * Resume: per folder the last UID is kept in <index folder>/imap_state.sqlite with the folder's UIDVALIDITY. A changed
    UIDVALIDITY re-reads the since_days window (message ids come from the Message-ID header, not the UID, so the
    index row of a message never doubles). The state moves only AFTER the import succeeded. A round is capped
    (max_per_run messages, --timeout seconds) and paced (gap_s between fetches); a capped round holds the index cursor
    (exit 10) and the next round goes on.
  * Logs and the JSON printed hold counts and error codes only: never a subject, a sender, an address or the password.
Exit codes: 0 done, 10 partial (continues next round), 12 not set up (host / user / password missing: the Sync card
says so), 4 connection or login failed (retried later).
"""
from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import datetime as _dt
import email
import email.header
import email.policy
import email.utils
import hashlib
import imaplib
import json
import os
import quopri
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PASSWORD_ENV = "ZEVBOT_IMAP_PASSWORD"
LEGACY_PASSWORD_ENV = PASSWORD_ENV
KEYRING_SERVICE = "zevbot-imap"
EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_NOT_SET_UP = 0, 4, 10, 12
SNIPPET_MAX = 160
TEXT_BYTES = 4000                                   # the start of the body, enough for a 160 character snippet
PAGE_SIZE = 200
_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MID_RX = re.compile(r"[A-Za-z0-9_-]{6,64}")
FETCH_ITEMS = (f"(BODY.PEEK[HEADER.FIELDS (DATE FROM TO CC SUBJECT MESSAGE-ID IN-REPLY-TO REFERENCES CONTENT-TYPE "
               f"CONTENT-TRANSFER-ENCODING MIME-VERSION)] BODY.PEEK[TEXT]<0.{TEXT_BYTES}> BODYSTRUCTURE FLAGS INTERNALDATE)")

DEFAULTS = {"host": "", "port": 993, "ssl": True, "username": "", "folders": ["INBOX"], "since_days": 90,
            "password_env": PASSWORD_ENV, "gap_s": 0.3, "max_per_run": 300, "timeout_s": 60}


class ImapError(Exception):
    """A connector problem with a stable code (never the server's text, never a credential)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- settings
def is_imap(cfg: dict) -> bool:
    """True only for mail.connector == "imap". A missing key or "gmail" is today's behaviour."""
    m = cfg.get("mail") if isinstance(cfg, dict) and isinstance(cfg.get("mail"), dict) else {}
    return str(m.get("connector") or "").strip().lower() == "imap"


def settings(cfg: dict) -> dict:
    m = cfg.get("mail") if isinstance(cfg.get("mail"), dict) else {}
    raw = m.get("imap") if isinstance(m.get("imap"), dict) else {}
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}

    def num(key, lo, hi, cast=float):
        try:
            return max(lo, min(cast(s[key]), hi))
        except (TypeError, ValueError):
            return DEFAULTS[key]
    s["host"] = str(s["host"] or "").strip()
    s["username"] = str(s["username"] or "").strip()
    s["port"] = int(num("port", 1, 65535, int))
    s["ssl"] = s["ssl"] is not False
    s["since_days"] = int(num("since_days", 1, 3650, int))
    s["gap_s"] = num("gap_s", 0.0, 10.0)
    s["max_per_run"] = int(num("max_per_run", 1, 5000, int))
    s["timeout_s"] = int(num("timeout_s", 5, 300, int))
    folders = s["folders"] if isinstance(s["folders"], list) else DEFAULTS["folders"]
    s["folders"] = [str(f).strip() for f in folders if isinstance(f, str) and f.strip()] or ["INBOX"]
    s["password_env"] = str(s["password_env"] or PASSWORD_ENV).strip()
    return s


def get_password(s: dict, env=None, keyring_mod=None) -> str | None:
    """The mailbox password: the env var first, then the OS keyring (optional `keyring` package). Never from config."""
    e = os.environ if env is None else env
    for name in dict.fromkeys((s["password_env"], PASSWORD_ENV, LEGACY_PASSWORD_ENV)):
        v = e.get(name)
        if v:
            return v
    if s["username"]:
        try:
            kr = keyring_mod if keyring_mod is not None else __import__("keyring")
            v = kr.get_password(KEYRING_SERVICE, s["username"])
            return v or None
        except Exception:                              # no keyring installed, or no backend: not set
            return None
    return None


def readiness(cfg: dict, env=None, keyring_mod=None) -> tuple[bool, str]:
    """(ready, code): 'ok', 'not_imap', 'host_missing', 'username_missing', 'password_missing'. For the Sync card and
    the chat mode that asks whether mail questions can work."""
    if not is_imap(cfg):
        return False, "not_imap"
    s = settings(cfg)
    if not s["host"]:
        return False, "host_missing"
    if not s["username"]:
        return False, "username_missing"
    if not get_password(s, env, keyring_mod):
        return False, "password_missing"
    return True, "ok"


def mask_addr(addr: str) -> str:
    """'jo@example.com' -> 'j***@example.com' (the format of zevbot.codes.mask_mail: all a log line may hold)."""
    local, _, dom = str(addr or "").partition("@")
    return f"{local[:1]}***@{dom}" if local and dom else "***"


# ---------------------------------------------------------------- state (last UID per folder, message id map)
class State:
    def __init__(self, path):
        self.path = Path(path)

    def _con(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10)
        con.executescript(
            "create table if not exists folders(folder text primary key, uidvalidity text, last_uid integer, "
            "updated text);"
            "create table if not exists msgs(id text primary key, folder text, uidvalidity text, uid integer, "
            "msgid text);"
            "create table if not exists fails(folder text, uidvalidity text, uid integer, n integer, "
            "primary key(folder, uidvalidity, uid));")
        return con

    def fetch_failed(self, folder: str, uidvalidity: str, uid: int) -> int:
        """Count one more failed fetch of this message (kept even when the round imports nothing). -> the count."""
        key = (folder, uidvalidity, uid)
        with contextlib.closing(self._con()) as con, con:
            con.execute("insert into fails values(?,?,?,1) on conflict(folder, uidvalidity, uid) do update set n=n+1", key)
            return con.execute("select n from fails where folder=? and uidvalidity=? and uid=?", key).fetchone()[0]

    def folder(self, name: str):
        with contextlib.closing(self._con()) as con:
            r = con.execute("select uidvalidity, last_uid from folders where folder=?", (name,)).fetchone()
        return (r[0], int(r[1])) if r else None

    def lookup(self, mid: str):
        """(folder, uidvalidity, uid, message-id header) of an index message id, or None."""
        with contextlib.closing(self._con()) as con:
            r = con.execute("select folder, uidvalidity, uid, msgid from msgs where id=?", (mid,)).fetchone()
        return (r[0], r[1], int(r[2]), r[3]) if r else None

    def commit(self, pending: dict) -> None:
        now = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
        with contextlib.closing(self._con()) as con, con:
            con.executemany("insert or replace into msgs(id, folder, uidvalidity, uid, msgid) values(?,?,?,?,?)",
                            pending["msgs"])
            for folder, (uv, last) in pending["folders"].items():
                con.execute("insert or replace into folders(folder, uidvalidity, last_uid, updated) values(?,?,?,?)",
                            (folder, uv, last, now))


# ---------------------------------------------------------------- the connection
def _default_factory(s: dict):
    def make(host, port, timeout):
        if s["ssl"]:
            return imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)
        return imaplib.IMAP4(host, port, timeout=timeout)
    return make


def connect(s: dict, password: str, factory=None):
    """A logged-in IMAP connection. Only an ImapError with a code ever leaves: never the server's text."""
    make = factory or _default_factory(s)
    try:
        conn = make(s["host"], s["port"], timeout=s["timeout_s"])
    except Exception:
        raise ImapError("connect_failed") from None
    try:
        conn.login(s["username"], password)
    except Exception:
        with contextlib.suppress(Exception):
            conn.logout()
        raise ImapError("login_failed") from None
    return conn


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _open(conn, folder: str):
    """EXAMINE the folder (read-only) -> (uidvalidity, uidnext or None); None when the folder cannot be opened."""
    typ, _ = conn.select(_quote(folder), readonly=True)
    if typ != "OK":
        return None
    uv = _untagged(conn, "UIDVALIDITY")
    nxt = _untagged(conn, "UIDNEXT")
    return (uv or "0"), (int(nxt) if nxt and nxt.isdigit() else None)


def _untagged(conn, name: str) -> str | None:
    try:
        typ, data = conn.response(name)
    except Exception:
        return None
    for d in data or []:
        if d:
            return (d.decode("ascii", "replace") if isinstance(d, bytes) else str(d)).strip()
    return None


def _imap_date(d: _dt.date) -> str:
    return f"{d.day:02d}-{_MON[d.month - 1]}-{d.year}"


def _uid_list(data) -> list[int]:
    out: list[int] = []
    for d in data or []:
        if isinstance(d, bytes):
            out += [int(x) for x in d.split() if x.isdigit()]
    return out


# ---------------------------------------------------------------- reading one message
_LIT = re.compile(r"BODY\[([^\]]*)\](?:<\d+>)?\s*\{\d+\}\s*$", re.I)


def _split_fetch(data) -> tuple[dict, str]:
    """({'header': bytes, 'text': bytes}, the rest of the response as text) of one UID FETCH answer."""
    lits: dict = {}
    meta: list[str] = []
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2:
            head = item[0].decode("latin-1") if isinstance(item[0], bytes) else str(item[0])
            m = _LIT.search(head)
            if m:
                lits["header" if m.group(1).upper().startswith("HEADER") else "text"] = item[1] or b""
                head = head[:m.start()]
            meta.append(head)
        elif isinstance(item, bytes):
            meta.append(item.decode("latin-1"))
    return lits, " ".join(meta)


def _tokens(s: str, i: int):
    """Parse one IMAP s-expression starting at s[i] -> (value, next index). Lists, quoted strings, atoms, NIL."""
    n = len(s)
    while i < n and s[i] == " ":
        i += 1
    if i >= n:
        return None, i
    if s[i] == "(":
        out, i = [], i + 1
        while i < n:
            while i < n and s[i] == " ":
                i += 1
            if i < n and s[i] == ")":
                return out, i + 1
            v, i = _tokens(s, i)
            out.append(v)
        return out, i
    if s[i] == '"':
        j, buf = i + 1, []
        while j < n and s[j] != '"':
            if s[j] == "\\" and j + 1 < n:
                j += 1
            buf.append(s[j])
            j += 1
        return "".join(buf), j + 1
    j = i
    while j < n and s[j] not in " ()":
        j += 1
    atom = s[i:j]
    return (None if atom.upper() == "NIL" else atom), max(j, i + 1)


def _decode_name(v: str) -> str:
    try:
        v = str(email.header.make_header(email.header.decode_header(v)))
    except Exception:
        pass
    return re.split(r"[\\/]", v.strip())[-1][:200]


def _param(params, *keys) -> str:
    """A MIME parameter by name, with RFC 2231 forms (name*, name*0*) and encoded words decoded."""
    if not isinstance(params, list):
        return ""
    pairs = {str(params[i]).lower(): str(params[i + 1]) for i in range(0, len(params) - 1, 2)
             if isinstance(params[i], str) and isinstance(params[i + 1], str)}
    for k in keys:
        if k in pairs:
            return _decode_name(pairs[k])
        if k + "*" in pairs:
            v = pairs[k + "*"]
            if "''" in v:
                v = urllib.parse.unquote(v.split("''", 1)[1])
            return _decode_name(v)
    return ""


def parse_parts(bs) -> list[dict]:
    """Attachment parts of a parsed BODYSTRUCTURE: [{part, name, size, enc, type}]. A leaf is an attachment when it
    carries a file name (disposition filename or content-type name); plain text / html bodies are not."""
    out: list[dict] = []

    def walk(node, prefix: str) -> None:
        if not isinstance(node, list) or not node:
            return
        if isinstance(node[0], list):                                  # multipart: its children come first
            for n, child in enumerate([c for c in node if isinstance(c, list)], 1):
                walk(child, f"{prefix}.{n}" if prefix else str(n))
            return
        typ = str(node[0] or "").lower()
        sub = str(node[1] or "").lower() if len(node) > 1 else ""
        params = node[2] if len(node) > 2 else None
        enc = str(node[5] or "7bit").lower() if len(node) > 5 else "7bit"
        size = int(node[6]) if len(node) > 6 and isinstance(node[6], str) and node[6].isdigit() else None
        disp_params = None
        for el in node[7:]:                                            # ("attachment" ("filename" "x.pdf"))
            if isinstance(el, list) and el and isinstance(el[0], str) and el[0].lower() in ("attachment", "inline"):
                disp_params = el[1] if len(el) > 1 else None
        name = _param(disp_params, "filename") or _param(params, "name")
        if typ == "message" and sub == "rfc822":
            return
        if name:
            out.append({"part": prefix or "1", "name": name, "size": size, "enc": enc, "type": f"{typ}/{sub}"})
    walk(bs, "")
    return out


def decoded_size(part: dict) -> int | None:
    n = part.get("size")
    if n is None:
        return None
    return n * 3 // 4 if part.get("enc") == "base64" else n


def _decode_part(data: bytes, enc: str) -> bytes:
    if enc == "base64":
        return base64.b64decode(re.sub(rb"\s+", b"", data) + b"==", validate=False)
    if enc == "quoted-printable":
        return quopri.decodestring(data)
    return data


def _text_of(header: bytes, text: bytes) -> str:
    """The readable start of the body: the first text/plain (else text/html) part of the partial message."""
    head = header.rstrip(b"\r\n") + b"\r\n\r\n"
    try:
        msg = email.message_from_bytes(head + (text or b""), policy=email.policy.default)
        body = msg.get_body(preferencelist=("plain", "html"))
        if body is None:
            return ""
        try:
            s = body.get_content()
        except Exception:
            s = (body.get_payload(decode=True) or b"").decode("utf-8", "replace")
        if body.get_content_type() == "text/html":
            s = re.sub(r"(?is)<(script|style).*?(</\1>|$)", " ", s)
            s = re.sub(r"<[^>]+>", " ", s)
        return re.sub(r"\s+", " ", str(s)).strip()
    except Exception:
        return ""


def _flags(meta: str) -> set:
    m = re.search(r"FLAGS \(([^)]*)\)", meta)
    return {f.lower() for f in m.group(1).split()} if m else set()


def _internal_date(meta: str):
    m = re.search(r'INTERNALDATE "\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-]\d{4})"', meta)
    if not m or m.group(2).title() not in _MON:
        return None
    sign = -1 if m.group(7)[0] == "-" else 1
    off = _dt.timezone(sign * _dt.timedelta(hours=int(m.group(7)[1:3]), minutes=int(m.group(7)[3:5])))
    try:
        return _dt.datetime(int(m.group(3)), _MON.index(m.group(2).title()) + 1, int(m.group(1)), int(m.group(4)),
                            int(m.group(5)), int(m.group(6)), tzinfo=off)
    except ValueError:
        return None


def _addresses(msg, name: str) -> list[str]:
    vals = [str(v) for v in (msg.get_all(name) or [])]
    return [email.utils.formataddr(p) for p in email.utils.getaddresses(vals) if p[1]]


def message_key(msgid: str, folder: str, date: str, subject: str, sender: str) -> str:
    """The index id: stable across UIDVALIDITY changes and folder copies (the Message-ID header, else its fields)."""
    base = msgid.strip().lower() or f"{folder}|{date}|{subject}|{sender}"
    return "m" + hashlib.sha1(base.encode("utf-8", "replace")).hexdigest()[:24]


def build_record(folder: str, header: bytes, text: bytes, meta: str, now: _dt.datetime):
    """(page record or None, message-id header). None for a draft or a message flagged deleted."""
    flags = _flags(meta)
    if "\\deleted" in flags:
        return None, ""
    msg = email.message_from_bytes(header.rstrip(b"\r\n") + b"\r\n\r\n", policy=email.policy.default)
    try:
        d = email.utils.parsedate_to_datetime(str(msg.get("Date") or ""))
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
    except (TypeError, ValueError, IndexError):
        d = _internal_date(meta) or now
    subject = re.sub(r"\s+", " ", str(msg.get("Subject") or "")).strip()
    sender = str(msg.get("From") or "")
    msgid = str(msg.get("Message-ID") or "").strip()
    refs = re.findall(r"<[^<>\s]+>", str(msg.get("References") or "")) or re.findall(
        r"<[^<>\s]+>", str(msg.get("In-Reply-To") or ""))
    root = (refs[0] if refs else msgid) or f"{subject}|{sender}"
    mid = message_key(msgid, folder, d.isoformat(), subject, sender)
    attachments = []
    bs = meta.find("BODYSTRUCTURE")
    if bs >= 0:
        with contextlib.suppress(Exception):
            start = meta.find("(", bs)
            attachments = [{"name": p["name"], "size": p["size"]} for p in parse_parts(_tokens(meta, start)[0])]
    labels = [folder.upper()] + (["DRAFT"] if "\\draft" in flags else [])
    return ({"id": mid, "thread_id": "t" + hashlib.sha1(root.lower().encode("utf-8", "replace")).hexdigest()[:20],
             "date": d.isoformat(), "subject": subject, "from": sender, "to": _addresses(msg, "To"),
             "cc": _addresses(msg, "Cc"), "labels": labels, "snippet": _text_of(header, text)[:SNIPPET_MAX],
             "attachments": attachments}, msgid)


# ---------------------------------------------------------------- one fetch round
def _reads(conn, uid: int) -> bool:
    """Does the folder still serve this other message? Proof that a refusal is one mail's, not the server's."""
    try:
        typ, got = conn.uid("FETCH", str(uid), FETCH_ITEMS)
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        return False
    return typ == "OK" and "header" in _split_fetch(got)[0]


FETCH_GIVE_UP = 3       # rounds a refused message is tried before it is skipped (only while another one still reads)


def collect(s: dict, password: str, state: State, factory=None, clock=time.time, sleep=time.sleep,
            deadline_s: float | None = None) -> dict:
    """Read the new mail of every folder. -> {records, pending, partial, stats}. Touches nothing on the server and
    nothing local: the caller imports the records, then calls state.commit(pending)."""
    t0 = time.monotonic()
    now = _dt.datetime.fromtimestamp(clock(), _dt.timezone.utc)
    stats = {"folders": 0, "folders_failed": 0, "fetched_messages": 0, "gone": 0, "bad_messages": 0, "given_up": 0,
             "skipped_drafts": 0, "uidvalidity_resets": 0}
    records: list[dict] = []
    pending = {"folders": {}, "msgs": []}
    partial = held_any = False
    conn = connect(s, password, factory)
    try:
        for folder in s["folders"]:
            if partial:
                break
            opened = _open(conn, folder)
            if opened is None:
                stats["folders_failed"] += 1
                continue
            stats["folders"] += 1
            uv, nxt = opened
            prev = state.folder(folder)
            reset = prev is not None and prev[0] != uv
            if prev is None or reset:
                floor = 0
                since = (now - _dt.timedelta(days=s["since_days"])).date()
                criteria = ("SINCE", _imap_date(since))
                stats["uidvalidity_resets"] += int(reset)
            else:
                floor = prev[1]
                criteria = ("UID", f"{floor + 1}:*")
            typ, data = conn.uid("SEARCH", None, *criteria)
            if typ != "OK":
                stats["folders_failed"] += 1
                continue
            last = floor
            todo, held = sorted(u for u in _uid_list(data) if u > floor), False
            for uid in todo:
                if stats["fetched_messages"] + stats["skipped_drafts"] >= s["max_per_run"] or (
                        deadline_s is not None and time.monotonic() - t0 > deadline_s):
                    partial = True
                    break
                try:
                    typ, got = conn.uid("FETCH", str(uid), FETCH_ITEMS)
                except imaplib.IMAP4.abort:
                    raise                                               # the connection, not this message
                except imaplib.IMAP4.error:
                    typ, got = "NO", None
                if typ != "OK":
                    others = [u for u in todo if u > uid][:1] + ([last] if last else [])
                    if state.fetch_failed(folder, uv, uid) < FETCH_GIVE_UP or not any(_reads(conn, u) for u in others):
                        held = held_any = True                          # hold here: the next round tries this one again
                        break
                    stats["given_up"] += 1                              # never for ever: skipped and counted
                    last = uid
                    continue
                lits, meta = _split_fetch(got)
                if "header" not in lits:
                    stats["gone"] += 1                                  # expunged between the search and the fetch
                else:
                    try:
                        rec, msgid = build_record(folder, lits["header"], lits.get("text", b""), meta, now)
                    except Exception:
                        rec, msgid = None, ""
                        stats["bad_messages"] += 1
                    if rec is not None:
                        if "DRAFT" in rec["labels"]:
                            stats["skipped_drafts"] += 1
                        else:
                            records.append(rec)
                            pending["msgs"].append((rec["id"], folder, uv, uid, msgid))
                            stats["fetched_messages"] += 1
                last = uid
                if s["gap_s"]:
                    sleep(s["gap_s"])
            if not partial and not held and nxt:
                last = max(last, nxt - 1)                               # an empty window stays empty next time
            pending["folders"][folder] = (uv, last)
    finally:
        with contextlib.suppress(Exception):
            conn.logout()
    return {"records": records, "pending": pending, "partial": partial or held_any, "stats": stats}


def write_pages(records: list[dict], folder: Path) -> int:
    """Page files zevbot.dc.sync reads. No records: the empty search page that marks a clean check."""
    folder.mkdir(parents=True, exist_ok=True)
    if not records:
        (folder / "search_00.json").write_text("{}", encoding="utf-8")
        return 1
    n = 0
    for i in range(0, len(records), PAGE_SIZE):
        n += 1
        (folder / f"page_{n:02d}.json").write_text(json.dumps(records[i:i + PAGE_SIZE]), encoding="utf-8")
    return n


def _last_json(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        try:
            d = json.loads(line)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return {}


def sync_round(cfg: dict, config_path: str | None = None, factory=None, runner=subprocess.run, clock=time.time,
               sleep=time.sleep, env=None, keyring_mod=None, timeout: float | None = None) -> tuple[int, list[dict]]:
    """One fetch + import. -> (exit code, JSON lines to print: counts and codes only)."""
    from zevbot.config import resolve_repo_path
    ok, why = readiness(cfg, env, keyring_mod)
    if not ok:
        return EXIT_NOT_SET_UP, [{"error": f"imap_{why}"}]
    gi = (cfg.get("paths") or {}).get("gmail_index")
    if not gi:
        return EXIT_NOT_SET_UP, [{"error": "imap_no_index_path"}]
    index = Path(resolve_repo_path(gi))
    s = settings(cfg)
    state = State(index.parent / "imap_state.sqlite")
    try:
        got = collect(s, get_password(s, env, keyring_mod), state, factory, clock, sleep, timeout)
    except ImapError as e:
        return EXIT_FAILED, [{"error": f"imap_{e.code}"}]
    except Exception as e:                                              # never a server text: the class only
        return EXIT_FAILED, [{"error": "imap_failed", "kind": type(e).__name__[:40]}]
    work = index.parent / "imap_raw" / ("auto_" + _dt.datetime.fromtimestamp(clock()).strftime("%Y%m%d_%H%M%S"))
    pages = write_pages(got["records"], work)
    cmd = [sys.executable, "-m", "zevbot.dc.sync", "--pages", str(work)]
    cmd += ["--hold-cursor"] if got["partial"] else []
    cmd += ["--config", config_path] if config_path else []
    r = runner(cmd, cwd=str(REPO), capture_output=True, text=True, encoding="utf-8")
    out = [{"mode": "imap", "files": pages, "partial": got["partial"], **got["stats"]}]
    if (r.stdout or "").strip():
        out.append(_last_json(r.stdout))
    if r.returncode:
        return r.returncode, out                                        # not imported: the state stays where it was
    state.commit(got["pending"])
    shutil.rmtree(work, ignore_errors=True)                             # the index holds it; no mail text left on disk
    return (EXIT_PARTIAL if got["partial"] else EXIT_OK), out


def check(cfg: dict, factory=None, env=None, keyring_mod=None) -> tuple[int, list[dict]]:
    """Log in and count each folder (EXAMINE only). Nothing is imported. The user name is masked."""
    ok, why = readiness(cfg, env, keyring_mod)
    if not ok:
        return EXIT_NOT_SET_UP, [{"error": f"imap_{why}"}]
    s = settings(cfg)
    try:
        conn = connect(s, get_password(s, env, keyring_mod), factory)
    except ImapError as e:
        return EXIT_FAILED, [{"error": f"imap_{e.code}"}]
    rows = []
    try:
        for f in s["folders"]:
            typ, d = conn.select(_quote(f), readonly=True)
            n = d[0].decode("ascii", "replace") if d and isinstance(d[0], bytes) else ""
            rows.append({"folder": f, "ok": typ == "OK", "messages": int(n) if n.isdigit() else 0})
    finally:
        with contextlib.suppress(Exception):
            conn.logout()
    return EXIT_OK, [{"imap": "ok", "user": mask_addr(s["username"]), "host": s["host"], "folders": rows}]


# ---------------------------------------------------------------- attachments on request
def attachment_fetcher(cfg: dict, timeout: int = 90, factory=None, env=None, keyring_mod=None):
    """fetcher(message_id, thread_id, max_bytes) -> {'files', 'skipped', 'listed', 'ok', 'complete', 'failed'}, the
    contract zevbot.mailfiles reads (the same as claude_attachment_fetcher). Opens the folder read-only, lists the
    message's attachments from BODYSTRUCTURE and downloads each allowed one with BODY.PEEK[part]. Free, no model."""
    from zevbot import mailfiles as MF
    s = settings(cfg)
    s["timeout_s"] = max(5, int(timeout))
    state = State(_state_path(cfg))

    def fetch(mid: str, tid: str, max_bytes: int) -> dict:
        failed = {"files": [], "skipped": [], "listed": [], "failed": True}
        if not _MID_RX.fullmatch(mid or ""):
            return failed
        row = state.lookup(mid)
        password = get_password(s, env, keyring_mod)
        if row is None or not password or not s["host"] or not s["username"]:
            return failed
        folder, uv, uid, msgid = row
        t0 = time.monotonic()
        try:
            conn = connect(s, password, factory)
        except ImapError:
            return failed
        try:
            opened = _open(conn, folder)
            if opened is None:
                return failed
            if opened[0] != uv:                                         # the folder was rebuilt: find it by Message-ID
                uid = _find_uid(conn, msgid)
                if uid is None:
                    return failed
            typ, data = conn.uid("FETCH", str(uid), "(BODYSTRUCTURE)")
            _lits, meta = _split_fetch(data)
            i = meta.find("BODYSTRUCTURE")
            if typ != "OK" or i < 0:
                return failed
            parts = parse_parts(_tokens(meta, meta.find("(", i))[0])
            files, skipped, kept = [], [], set()
            for p in parts:
                name, ext = p["name"], MF.ext_of(p["name"])
                est = decoded_size(p)
                if ext not in MF.EXTS:
                    skipped.append((name, "type"))
                elif est is not None and est > max_bytes:
                    skipped.append((name, "size"))
                elif len(files) >= MF.FETCH_CAP:
                    skipped.append((name, "limit"))
                elif time.monotonic() - t0 > timeout:
                    skipped.append((name, "unreadable"))
                else:
                    typ, got = conn.uid("FETCH", str(uid), f"(BODY.PEEK[{p['part']}])")
                    raw = next((it[1] for it in got or [] if isinstance(it, tuple) and len(it) >= 2), None) \
                        if typ == "OK" else None
                    try:
                        data = _decode_part(raw, p["enc"]) if raw is not None else None
                    except (binascii.Error, ValueError):
                        data = None
                    if data is None:
                        skipped.append((name, "unreadable"))
                    elif len(data) > max_bytes:
                        skipped.append((name, "size"))
                    elif not MF.looks_like(ext, data):
                        skipped.append((name, "content"))
                    elif name not in kept:
                        kept.add(name)
                        files.append((name, data))
            return {"files": files, "skipped": skipped, "listed": [p["name"] for p in parts], "ok": True,
                    "complete": not any(w == "unreadable" for _n, w in skipped), "failed": False}
        except Exception:
            return failed
        finally:
            with contextlib.suppress(Exception):
                conn.logout()
    return fetch


def _find_uid(conn, msgid: str):
    if not msgid:
        return None
    typ, data = conn.uid("SEARCH", None, "HEADER", "Message-ID", _quote(msgid))
    uids = _uid_list(data) if typ == "OK" else []
    return uids[-1] if uids else None


def _state_path(cfg: dict) -> Path:
    from zevbot.config import resolve_repo_path
    gi = (cfg.get("paths") or {}).get("gmail_index")
    return Path(resolve_repo_path(gi)).parent / "imap_state.sqlite" if gi else Path("imap_state.sqlite")


# ---------------------------------------------------------------- CLI
def main(argv=None, **kw) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.connectors.mail_imap")
    ap.add_argument("command", choices=("sync", "check"))
    ap.add_argument("--config", default=None)
    ap.add_argument("--timeout", type=float, default=None, help="stop fetching after this many seconds (partial)")
    a = ap.parse_args(argv)
    from zevbot.config import load_config
    cfg = load_config(a.config) if a.config else load_config()
    if not is_imap(cfg):
        print(json.dumps({"error": "imap_not_selected"}))
        return EXIT_NOT_SET_UP
    if a.command == "check":
        code, lines = check(cfg, **{k: v for k, v in kw.items() if k in ("factory", "env", "keyring_mod")})
    else:
        code, lines = sync_round(cfg, a.config, timeout=a.timeout, **kw)
    for line in lines:
        print(json.dumps(line, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
