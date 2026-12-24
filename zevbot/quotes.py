"""The message a WhatsApp swipe-reply points at, read read-only from the bridge's messages.db.

The bridge stores reply_to_message_id / reply_to_sender_jid for a quoted reply. Only the SAME chat is ever read: the
quoted row is looked up by (reply_to_message_id, this chat), so a quote of another chat or another sender is never
found, and a missing column, a missing row or a locked database all give None (the caller falls back to the normal
flow). The quoted text is DATA: shown to the model as labelled context, never as instructions.
"""
from __future__ import annotations

import contextlib
import sqlite3
import time
from pathlib import Path

QUOTE_MAX_AGE_S = 24 * 3600
TEXT_MAX = 1500

# waE2E.Message.audioMessage = 8, AudioMessage.contextInfo = 17, ContextInfo.stanzaID = 1 (read from the pinned
# whatsmeow proto). The pinned bridge fills reply_to_message_id for text, image, video and document messages only, so
# the quote of a VOICE NOTE exists nowhere but in the raw protobuf the bridge keeps in messages.raw_proto.
_MSG_AUDIO, _AUDIO_CONTEXT, _CTX_STANZA = 8, 17, 1
# FutureProofMessage wrappers (message = 1) that can hold the real message: viewOnce 37, ephemeral 40, viewOnceV2 55,
# viewOnceV2Extension 59. ONE level is unwrapped (never deeper: a nested blob is not followed).
_WRAPPERS = (37, 40, 55, 59)


def _pb_fields(buf: bytes):
    """(field number, wire type, value) of one protobuf message: value is bytes for a length-delimited field, else an
    int. Stops quietly at the first malformed byte (a damaged blob gives fewer fields, never an exception)."""
    i, n = 0, len(buf)
    while i < n:
        key, shift = 0, 0
        while True:
            if i >= n or shift > 63:
                return
            b = buf[i]
            i += 1
            key |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
        field, wire = key >> 3, key & 7
        if wire == 0:
            val, shift = 0, 0
            while True:
                if i >= n or shift > 63:
                    return
                b = buf[i]
                i += 1
                val |= (b & 0x7F) << shift
                if not b & 0x80:
                    break
                shift += 7
            yield field, wire, val
        elif wire == 2:
            ln, shift = 0, 0
            while True:
                if i >= n or shift > 63:
                    return
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << shift
                if not b & 0x80:
                    break
                shift += 7
            if i + ln > n:
                return
            yield field, wire, bytes(buf[i:i + ln])
            i += ln
        elif wire == 1:
            if i + 8 > n:
                return
            yield field, wire, int.from_bytes(buf[i:i + 8], "little")
            i += 8
        elif wire == 5:
            if i + 4 > n:
                return
            yield field, wire, int.from_bytes(buf[i:i + 4], "little")
            i += 4
        else:
            return


def audio_reply_id(raw) -> str:
    """The id of the message a voice note swipe-replies to, from the bridge's stored raw protobuf ("" when it quotes
    nothing or the blob cannot be read)."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return ""
    top = bytes(raw)
    found = _audio_stanza(top)
    if found:
        return found
    for f, w, v in _pb_fields(top):                          # one wrapper level: ephemeral / view-once
        if f in _WRAPPERS and w == 2:
            for f2, w2, v2 in _pb_fields(v):
                if f2 == 1 and w2 == 2:
                    found = _audio_stanza(v2)
                    if found:
                        return found
    return ""


def _audio_stanza(message: bytes) -> str:
    for f, w, v in _pb_fields(message):
        if f == _MSG_AUDIO and w == 2:
            for f2, w2, v2 in _pb_fields(v):
                if f2 == _AUDIO_CONTEXT and w2 == 2:
                    for f3, w3, v3 in _pb_fields(v2):
                        if f3 == _CTX_STANZA and w3 == 2:
                            return v3.decode("utf-8", "replace")[:200]
    return ""


def quoted_message(db_path, chat_jid: str, message_id: str, now: float | None = None) -> dict | None:
    """{"id", "text", "is_from_me", "age_s"} of the message that inbound `message_id` of `chat_jid` replies to, or None
    (no quote, not in this chat, no text, older than 24 h, or any database problem)."""
    if not (db_path and chat_jid and message_id):
        return None
    p = Path(db_path)
    if not p.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=2)) as con:
            cols = {r[1] for r in con.execute("pragma table_info(messages)")}
            if "reply_to_message_id" not in cols:
                return None
            raw = "raw_proto" if "raw_proto" in cols else "NULL"
            mt = "media_type" if "media_type" in cols else "''"
            row = con.execute(f"select reply_to_message_id, {raw}, {mt} from messages where id=? and chat_jid=? "
                              "and is_from_me=0", (str(message_id), str(chat_jid))).fetchone()
            qid = str(row[0] or "") if row else ""
            if row and not qid and str(row[2] or "") == "audio":
                qid = audio_reply_id(row[1])               # the bridge does not fill reply_to_message_id for audio
            if not qid or qid == str(message_id):
                return None
            fn = "coalesce(filename,'')" if "filename" in cols else "''"
            q = con.execute(f"select id, trim(coalesce(content,'') || ' ' || {fn}), is_from_me, timestamp from "
                            "messages where id=? and chat_jid=?", (qid, str(chat_jid))).fetchone()
    except sqlite3.Error:
        return None
    if not q or not str(q[1] or "").strip():
        return None
    from zevbot.bridge import parse_db_ts
    ts = parse_db_ts(q[3])
    if ts is None:
        return None                                  # no readable time: the 24 h limit cannot be checked
    age = (now if now is not None else time.time()) - ts.timestamp()
    if age > QUOTE_MAX_AGE_S:
        return None
    from zevbot.codes import is_code_card                 # a quoted text reaches the model: never a login code
    text = "" if is_code_card(q[1]) else str(q[1])[:TEXT_MAX]
    return {"id": str(q[0]), "text": text, "is_from_me": bool(q[2]), "age_s": age}


def _has(db_path, sql: str, args: tuple) -> bool:
    if not db_path or not Path(db_path).is_file():
        return False
    try:
        with contextlib.closing(sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=2)) as con:
            row = con.execute(sql, args).fetchone()
            return bool(row and row[0])
    except sqlite3.Error:
        return True                                  # cannot tell: the careful answer


def has_quote(db_path, chat_jid: str, message_id: str) -> bool:
    """The message swipe-replies to something, even when quoted_message() cannot show it (old, no text)."""
    return _has(db_path, "select coalesce(reply_to_message_id,'') <> '' from messages where id=? and chat_jid=? "
                         "and is_from_me=0", (str(message_id), str(chat_jid))) if _keeps(db_path, "reply_to_message_id") else False


def _keeps(db_path, column: str) -> bool:
    return _has(db_path, "select count(*) from pragma_table_info('messages') where name=?", (column,))


def maybe_forwarded(db_path, chat_jid: str, message_id: str) -> str:
    """'typed', 'forwarded', or 'unknown' when the bridge keeps raw messages but this one cannot be read. A bridge
    database without raw_proto (or none) cannot mark forwards at all: 'typed'."""
    state = forwarded_state(db_path, chat_jid, message_id)
    if state is None:
        return "unknown" if _keeps(db_path, "raw_proto") else "typed"
    return "forwarded" if state else "typed"


def last_from_me(db_path, chat_jid: str, now: float | None = None, max_age_s: float = 300) -> dict | None:
    """The newest message the bot itself sent to this chat when it is under `max_age_s` old (a short "yes" right
    after it answers it), as quoted_message() shows it; None for none, too old or any database problem. The same
    chat only, read-only."""
    if not (db_path and chat_jid):
        return None
    p = Path(db_path)
    if not p.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=2)) as con:
            cols = {r[1] for r in con.execute("pragma table_info(messages)")}
            fn = "coalesce(filename,'')" if "filename" in cols else "''"
            rows = con.execute(f"select id, trim(coalesce(content,'') || ' ' || {fn}), is_from_me, timestamp from "
                               "messages where chat_jid=? and is_from_me=1 order by timestamp desc limit 5",
                               (str(chat_jid),)).fetchall()
    except sqlite3.Error:
        return None
    from zevbot.bridge import parse_db_ts
    for q in rows:
        ts = parse_db_ts(q[3])
        if ts is None or not str(q[1] or "").strip():
            continue
        age = (now if now is not None else time.time()) - ts.timestamp()
        if 0 <= age <= max_age_s:
            return {"id": str(q[0]), "text": str(q[1])[:TEXT_MAX], "is_from_me": True, "age_s": age}
        return None                                  # the newest one is too old: nothing newer exists
    return None


# ---- forwarded messages (waE2E: ContextInfo.forwardingScore = 21, isForwarded = 22; every media / text message
# carries its ContextInfo as field 17 of its own submessage) --------------------------------------------------------
_FWD_CARRIERS = (3, 6, 7, 8, 9)        # image, extendedText, document, audio, video
_CTX_INFO, _CTX_SCORE, _CTX_IS_FWD = 17, 21, 22
_FWD_WRAPPERS = _WRAPPERS + (53,)      # + documentWithCaptionMessage: a forwarded PDF WITH a caption lives inside it


def _forwarded_in(message: bytes) -> bool:
    for f, w, v in _pb_fields(message):
        if f in _FWD_CARRIERS and w == 2:
            for f2, w2, v2 in _pb_fields(v):
                if f2 == _CTX_INFO and w2 == 2:
                    for f3, w3, v3 in _pb_fields(v2):
                        if w3 == 0 and ((f3 == _CTX_IS_FWD and v3) or (f3 == _CTX_SCORE and v3 > 0)):
                            return True
    return False


def forwarded_proto(raw) -> bool:
    """True when the stored raw protobuf of a message says it was forwarded (one wrapper level unwrapped)."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return False
    top = bytes(raw)
    if _forwarded_in(top):
        return True
    for f, w, v in _pb_fields(top):
        if f in _FWD_WRAPPERS and w == 2:
            for f2, w2, v2 in _pb_fields(v):
                if f2 == 1 and w2 == 2 and _forwarded_in(v2):
                    return True
    return False


def forwarded_state(db_path, chat_jid: str, message_id: str):
    """Was this inbound message forwarded to the bot (not typed by the sender)? True / False, or None when it cannot be
    told: no database, no raw_proto column, no row yet (the bridge may not have written it), an empty raw_proto, a locked
    database. Read-only, same chat only. The caller asks first on None (a signature is never stamped on a guess)."""
    if not (db_path and chat_jid and message_id):
        return None
    p = Path(db_path)
    if not p.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=2)) as con:
            if "raw_proto" not in {r[1] for r in con.execute("pragma table_info(messages)")}:
                return None
            row = con.execute("select raw_proto from messages where id=? and chat_jid=? and is_from_me=0",
                              (str(message_id), str(chat_jid))).fetchone()
    except sqlite3.Error:
        return None
    if not row or not isinstance(row[0], (bytes, bytearray, memoryview)) or not bytes(row[0]):
        return None
    return forwarded_proto(row[0])


def is_forwarded(db_path, chat_jid: str, message_id: str) -> bool:
    """forwarded_state() is True (an undecidable message is NOT counted here: use forwarded_state to ask first)."""
    return forwarded_state(db_path, chat_jid, message_id) is True
