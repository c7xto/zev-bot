"""Roles and permissions. The single source of truth for who may do what.

A role comes ONLY from trusted config (`roles`: jid -> role, `default_role`); nothing in a message
can set or change it. Unknown or missing roles resolve to `viewer`, which has no tools and therefore
never reaches the model. The table below is code, not config: a config file can assign people to
roles but cannot widen what a role may do.

Used by:
  * zevbot/responder.py: --allowedTools and the "no model" refusal
  * zevbot/lookup_server.py: which tools are listed and callable for the role in ZEVBOT_ROLE
  * the pilot / approvals / media helpers: may_chat_with_model, may_receive_files
See docs/ROLES.md.
"""
from __future__ import annotations

from types import MappingProxyType

OWNER = "owner"
ADMIN = "admin"                 # alias kept for existing config/tests: owner-level rights
DC = "dc"                       # document controller
SITE = "site"                   # site storekeeper (gate passes)
HSE = "hse"                     # HSE reports owner
HSE_OFFICER = "hse_officer"
DIRECTOR = "director"           # project director, read-only questions
APPROVER = "approver"           # external approvers (CM, RE): code-only approval verbs, never the model
GROUP_READONLY = "group_readonly"  # capture-only group: never the model, never sent to
VIEWER = "viewer"               # default: no tools, no model

ROLES = frozenset({OWNER, ADMIN, DC, SITE, HSE, HSE_OFFICER, DIRECTOR, APPROVER, GROUP_READONLY, VIEWER})
PRIVILEGED = frozenset({OWNER, ADMIN})   # may teach rules; may never be the default role

# Every MCP tool name the platform knows. Names not in this tuple are never allowed for anyone.
COMPANY_LOOKUP = "company_lookup"
DC_LOOKUP = "dc_lookup"
DC_TIMELINE = "dc_timeline"
GATEPASS_PREPARE = "gatepass_prepare"        # reserved: implemented by another helper
GATEPASS_STATUS = "gatepass_status"          # reserved
ACCESS_PASS_PREPARE = "access_pass_prepare"  # reserved
REPORT_BUILD = "report_build"                # reserved
CLOSEOUT_BUILD = "closeout_build"            # reserved
TOOLS = (COMPANY_LOOKUP, DC_LOOKUP, DC_TIMELINE, GATEPASS_PREPARE, GATEPASS_STATUS, ACCESS_PASS_PREPARE,
         REPORT_BUILD, CLOSEOUT_BUILD)
DC_TOOLS = (DC_LOOKUP, DC_TIMELINE)


def _perm(tools, chat, files, teach=False):
    return MappingProxyType({"tools": tuple(tools), "may_chat_with_model": chat, "may_receive_files": files,
                             "may_teach": teach})


# role -> permissions. may_chat_with_model is further limited to roles with at least one tool.
PERMISSIONS = MappingProxyType({
    OWNER: _perm(TOOLS, True, True, teach=True),
    ADMIN: _perm(TOOLS, True, True, teach=True),
    DC: _perm((COMPANY_LOOKUP, DC_LOOKUP, DC_TIMELINE), True, True),
    SITE: _perm((COMPANY_LOOKUP, GATEPASS_PREPARE, GATEPASS_STATUS, ACCESS_PASS_PREPARE), True, True),
    HSE: _perm((COMPANY_LOOKUP, REPORT_BUILD), True, True),
    HSE_OFFICER: _perm((COMPANY_LOOKUP, CLOSEOUT_BUILD), True, True),
    DIRECTOR: _perm((COMPANY_LOOKUP,), True, True),
    # files only from the approval engine (their own pass PDF); per-recipient file rules live elsewhere
    APPROVER: _perm((), False, True),
    GROUP_READONLY: _perm((), False, False),
    VIEWER: _perm((), True, False),
})
assert set(PERMISSIONS) == ROLES
assert all(set(p["tools"]) <= set(TOOLS) for p in PERMISSIONS.values())


def normalize_role(role) -> str:
    """Exact known role name (surrounding whitespace ignored) or viewer. Case is NOT folded."""
    r = role.strip() if isinstance(role, str) else ""
    return r if r in ROLES else VIEWER


def role_for(sender_jid, cfg: dict) -> str:
    """Role of a verified sender JID, from trusted config only (`roles`, `default_role`).

    The default role can never be owner/admin (that would make every allowlisted sender an owner).
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    default = normalize_role(cfg.get("default_role"))
    if default in PRIVILEGED:
        default = VIEWER
    if not isinstance(sender_jid, str) or not sender_jid:
        return default
    raw = roles.get(sender_jid)
    return normalize_role(raw) if raw is not None else default


def permissions(role) -> MappingProxyType:
    return PERMISSIONS[normalize_role(role)]


def allowed_tools(role) -> tuple[str, ...]:
    """Bare MCP tool names this role may call (empty for approver, group_readonly, viewer, unknown)."""
    return permissions(role)["tools"]


def is_tool_allowed(role, tool) -> bool:
    return isinstance(tool, str) and tool in TOOLS and tool in allowed_tools(role)


def has_dc_rights(role) -> bool:
    return all(t in allowed_tools(role) for t in DC_TOOLS)


def may_chat_with_model(role) -> bool:
    p = permissions(role)
    return bool(p["may_chat_with_model"] and p["tools"])


def may_receive_files(role) -> bool:
    return bool(permissions(role)["may_receive_files"])


def may_teach(role) -> bool:
    return bool(permissions(role)["may_teach"])
