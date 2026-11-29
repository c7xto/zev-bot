"""MCP tool definitions for the gate pass engine (same style as zevbot/dc in zevbot/lookup_server.py).

Tools: gatepass_prepare, gatepass_status, access_pass_prepare. They only build UNSIGNED drafts and list
them: no tool sends anything, approves anything or touches a signature.

Who may call them is decided outside this module by zevbot.roles (another helper); this module does no
role check of its own. The requester is the keyed sender hash the responder sets in ZEVBOT_SENDER_KEY
(never the number, never message text). Photo ids are names from the job's own attachment list, which
trusted code passes in ZEVBOT_ATTACHMENTS (a JSON list); without it any file inside the requester's own
work folder may be named, never a path.

# ---- REGISTRATION POINT (for zevbot/lookup_server.py) ------------------------------------------------
#   from zevbot.gatepass.tools import GATEPASS_TOOL_DEFS, GATEPASS_TOOL_NAMES, GatepassTools
#   tools():      + [t for t in GATEPASS_TOOL_DEFS if zevbot.roles allows t["name"] for this role]
#   call_tool():  if name in GATEPASS_TOOL_NAMES (and allowed): return GatepassTools().call(name, args)
# ------------------------------------------------------------------------------------------------------
"""
from __future__ import annotations

import json
import os

from zevbot.gatepass import health

SENDER_ENV = "ZEVBOT_SENDER_KEY"
ATTACHMENTS_ENV = "ZEVBOT_ATTACHMENTS"
UNAVAILABLE = "I can't prepare gate passes right now. Please try again later."

_ITEMS = {"type": "array", "maxItems": 30, "items": {"type": "object", "properties": {
    "name": {"type": "string", "description": "item as the requester wrote it, e.g. 'ledger 1.7' or 'scrap rebar'"},
    "quantity": {"type": "string", "description": "exactly as typed; omit when none was given (never invent one)"}},
    "required": ["name"]}}
_PHOTOS = {"type": "array", "maxItems": 10, "items": {"type": "string"},
           "description": "ids of photos from THIS job's attachment list (file names, never paths)"}

GATEPASS_PREPARE = {
    "name": "gatepass_prepare",
    "description": (
        "Prepare an UNSIGNED Material Exit Pass draft (2-page PDF) from the requester's truck photos and items. "
        "The plate is read from the photos in code and the driver is found in the registry; pass the plate "
        "and/or driver name only when the requester wrote them. Missing quantities stay empty (never invent "
        "one, never write 'quantity not stated'). Returns status draft_ready | needs_input | ambiguous | "
        "not_found | blocked, `missing`, `warnings`, `draft_id`, `summary` and a ready-made `display`. "
        "It never sends anything."),
    "inputSchema": {"type": "object", "properties": {
        "plate": {"type": "string", "description": "plate as written by the requester, any format"},
        "driver_name": {"type": "string"},
        "photo_ids": _PHOTOS,
        "items": _ITEMS,
        "reason": {"type": "string", "description": "only when the requester gave one; default FINISH AGREEMENT"},
        "pass_type": {"type": "string", "description": "the requester's words, e.g. 'gate pass' or 'access pass'"},
        "best_photo_id": {"type": "string", "description": "optional: the photo that best shows truck and load"},
        "vehicle_type": {"type": "string", "description": "only when the registry lacks it"}}},
}
GATEPASS_STATUS = {
    "name": "gatepass_status",
    "description": "List the requester's recent gate pass drafts (unsigned) with a ready-made `display`.",
    "inputSchema": {"type": "object", "properties": {}},
}
ACCESS_PASS_PREPARE = {
    "name": "access_pass_prepare",
    "description": (
        "Prepare an UNSIGNED Gate Access Pass draft (application page + the driver's card set) for a "
        "registered driver. Use it only for 'access pass' / 'site access' / 'register' with nothing leaving. "
        "Same statuses and `display` as gatepass_prepare. It never sends anything."),
    "inputSchema": {"type": "object", "properties": {
        "plate": {"type": "string"}, "driver_name": {"type": "string"},
        "applied_for": {"type": "string", "description": "what the access is for, as written"}}},
}
GATEPASS_TOOL_DEFS = [GATEPASS_PREPARE, GATEPASS_STATUS, ACCESS_PASS_PREPARE]
GATEPASS_TOOL_NAMES = frozenset(t["name"] for t in GATEPASS_TOOL_DEFS)


def _attachments_from_env():
    raw = os.environ.get(ATTACHMENTS_ENV)
    if raw is None:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return []                                    # unreadable list: nothing may be named
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


class GatepassTools:
    """Dispatch for the three tools. Results are MCP `content` with the JSON result as text."""

    def __init__(self, service=None, requester_key: str | None = None, attachments=None, cfg: dict | None = None):
        self._service, self._cfg = service, cfg
        self.requester_key = str(os.environ.get(SENDER_ENV, "") if requester_key is None else requester_key).strip()
        self.attachments = _attachments_from_env() if attachments is None else list(attachments)

    def tools(self) -> list[dict]:
        return list(GATEPASS_TOOL_DEFS)

    def service(self):
        if self._service is None:
            from zevbot.config import load_config
            from zevbot.gatepass.service import GatepassService
            self._service = GatepassService(self._cfg if self._cfg is not None else load_config())
        return self._service

    def call(self, name: str, args) -> dict:
        args = args if isinstance(args, dict) else {}
        if name not in GATEPASS_TOOL_NAMES:
            return {"isError": True, "content": [{"type": "text", "text": f"unknown tool '{name}'"}]}
        try:
            if health.problem() is not None:         # damaged region pack or form template: no draft
                raise RuntimeError("gate pass off")
            svc = self.service()
            args = {k: v for k, v in args.items() if k not in ("check", "list_plate", "list_photos")}
            if name == "gatepass_prepare":
                result = svc.prepare(args, self.requester_key, self.attachments)
            elif name == "access_pass_prepare":
                result = svc.access_prepare(args, self.requester_key, self.attachments)
            else:
                result = svc.status(self.requester_key)
        except Exception:  # never leak details (paths, registry data) through an error
            result = {"tool": name, "status": "unavailable", "display": UNAVAILABLE}
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}]}
