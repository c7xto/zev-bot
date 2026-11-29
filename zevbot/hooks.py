"""Pre-model interceptors: code paths that may handle a message before (or instead of) the model.

Interface (for the pilot owner and for helpers such as the approvals engine):

    intercept(event, role, cfg) -> dict | None

  * event: a plain dict describing ONE accepted inbound message. Build it with event_from_decision()
    from the ingest Decision, or by hand with the same keys:
        {"sender_jid": verified DM JID, "message_id": str, "text": str, "ts_epoch": float,
         "media_type": str ("" for text)}
  * role: roles.role_for(event["sender_jid"], cfg), i.e. trusted config only.
  * cfg: the loaded config (read it, never modify it).
  * Returns None when no interceptor handled the message (the caller then continues: responder for
    roles that may chat with the model, silence for the others), or a dict when it was handled:
        {"handled": True, "status": "<short log word>", "replies": [{"to": jid, "text": str}, ...]}
    `replies` may be empty. A reply without "to" goes to the event's verified sender.

Rules for interceptors:
  * They are code, never model output. They must not call the model.
  * Replies are REQUESTS: the pilot must pass every one through the outbox and its gates (allowed
    recipients, dry run, kill switch, rate limits). An interceptor cannot bypass a gate.
  * First interceptor to return a dict wins; later ones are not called.
  * An exception inside an interceptor fails CLOSED: the message counts as handled with status
    "interceptor_error" and no replies (it is never passed on to the model).

Registration:
    from zevbot import hooks
    @hooks.register_interceptor
    def approvals(event, role, cfg):
        if role != "approver":
            return None
        ...
The default registry is empty, so intercept() returns None for everything.
"""
from __future__ import annotations

import threading
from typing import Callable, Optional

Interceptor = Callable[[dict, str, dict], Optional[dict]]

_REGISTRY: list[Interceptor] = []
_LOCK = threading.Lock()


def register_interceptor(fn: Interceptor) -> Interceptor:
    """Add an interceptor (idempotent). Returns fn, so it works as a decorator."""
    if not callable(fn):
        raise TypeError("interceptor must be callable")
    with _LOCK:
        if fn not in _REGISTRY:
            _REGISTRY.append(fn)
    return fn


def unregister_interceptor(fn: Interceptor) -> None:
    with _LOCK:
        if fn in _REGISTRY:
            _REGISTRY.remove(fn)


def clear_interceptors() -> None:
    """Empty the registry (tests)."""
    with _LOCK:
        _REGISTRY.clear()


def interceptors() -> tuple[Interceptor, ...]:
    with _LOCK:
        return tuple(_REGISTRY)


def event_from_decision(d) -> dict:
    """The event dict for an ingest Decision (accept or note)."""
    return {"sender_jid": getattr(d, "sender_jid", "") or "", "message_id": getattr(d, "message_id", "") or "",
            "text": getattr(d, "text", "") or "", "ts_epoch": float(getattr(d, "ts_epoch", 0.0) or 0.0),
            "media_type": (getattr(d, "reason", "") or "")[6:] if str(getattr(d, "reason", "")).startswith("media:")
            else ""}


def _normalise(res: dict, event: dict) -> dict:
    sender = event.get("sender_jid", "") if isinstance(event, dict) else ""
    replies = []
    for r in res.get("replies") or []:
        if isinstance(r, dict) and isinstance(r.get("text"), str) and r["text"].strip():
            to = r.get("to") if isinstance(r.get("to"), str) and r.get("to") else sender
            replies.append({"to": to, "text": r["text"]})
    status = res.get("status")
    return {"handled": True, "status": status if isinstance(status, str) and status else "handled",
            "replies": replies}


def intercept(event: dict, role: str, cfg: dict) -> dict | None:
    for fn in interceptors():
        try:
            res = fn(event, role, cfg)
        except Exception:
            return {"handled": True, "status": "interceptor_error", "replies": []}
        if res is None:
            continue
        if not isinstance(res, dict):
            return {"handled": True, "status": "interceptor_error", "replies": []}
        return _normalise(res, event)
    return None
