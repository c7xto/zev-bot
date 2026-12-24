"""Wiring to the rest of zevbot. Nothing here runs on import.

register(cfg)            registers `interceptor` with zevbot.hooks.register_interceptor.
interceptor(event, role, cfg) -> None | {'handled': bool, 'actions': [...]}
                         called for incoming DM events before the model; handled=True means the event must
                         never reach the model. Approver-role events are always handled.
dispatch(actions, outbox, origin_ts)
                         hands actions to the outbox: PDFs and messages to people other than the sender
                         through the APPROVER recipient class, replies to the sender through the REPLY class.
                         An outbox without recipient classes is refused (never downgraded to a plain send).
tick(cfg, outbox)        the scheduler's call: due_actions(now) then dispatch.
"""
from __future__ import annotations

import inspect
import threading

from zevbot.approvals.engine import Engine
from zevbot.config import is_dm_jid

from zevbot.hooks import register_interceptor as _register

_engines: dict = {}
_lock = threading.Lock()


def engine_for(cfg: dict) -> Engine:
    key = id(cfg)
    with _lock:
        eng = _engines.get(key)
        if eng is None or eng.cfg is not cfg:
            eng = _engines[key] = Engine(cfg)
        return eng


def enabled(cfg: dict) -> bool:
    return (cfg or {}).get("approvals", {}).get("enabled") is True


def interceptor(event: dict, role, cfg: dict):
    if not enabled(cfg) or not isinstance(event, dict):
        return None
    if event.get("is_from_me") or event.get("history"):
        return None
    chat = event.get("chat_jid") or ""
    if not is_dm_jid(chat):
        return None
    eng = engine_for(cfg)
    consumed, acts = eng.handle(chat, event.get("content", ""), event.get("message_id"), event.get("timestamp"),
                                role=role, source="caption" if event.get("media_type") else "typed")
    if role == "approver":
        consumed = True
    if not consumed and not acts:
        return None
    return {"handled": bool(consumed), "actions": acts}


def register(cfg: dict | None = None):
    _register(interceptor)
    return interceptor


def _accepts(fn, name) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def dispatch(actions, outbox, origin_ts=None) -> list[dict]:
    """-> one result per action: {'key', 'klass', 'status'}. Never sends by itself."""
    results = []
    for a in actions or []:
        klass = a.get("klass")
        status = "refused"
        if klass in ("approver", "reply"):
            if a.get("file"):
                fn = getattr(outbox, "enqueue_file", None)
                if fn and _accepts(fn, "klass"):
                    kw = {"klass": "approver", "origin": "approvals"}
                    if _accepts(fn, "caption"):
                        kw["caption"] = a.get("text") or ""
                    elif a.get("text"):
                        _send_text(outbox, a["to"], a["text"], a["key"] + ":t", origin_ts, "approver")
                    r = fn(a["to"], a["file"], a["key"], origin_ts, **kw)
                    status = (r or {}).get("status", "queued") if isinstance(r, dict) else "queued"
            else:
                status = _send_text(outbox, a["to"], a.get("text") or "", a["key"], origin_ts, klass)
        results.append({"key": a.get("key"), "klass": klass, "status": status})
    return results


def _send_text(outbox, to, text, key, origin_ts, klass):
    fn = getattr(outbox, "enqueue_text", None) or getattr(outbox, "enqueue", None)
    if not fn or not _accepts(fn, "klass"):
        return "refused"
    r = fn(to, text, key, origin_ts, klass=klass, origin="approvals")
    return (r or {}).get("status", "queued") if isinstance(r, dict) else "queued"


def tick(cfg: dict, outbox, now=None) -> list[dict]:
    if not enabled(cfg):
        return []
    acts = engine_for(cfg).due_actions(now)
    return dispatch(acts, outbox, None)
