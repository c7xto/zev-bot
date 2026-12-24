"""The `approvals` config key: defaults, merge and validation. Paths are resolved against the repo root
when relative; signature and stamp folders must lie outside Git (checked again by the stamper).
"""
from __future__ import annotations

import copy

DEFAULTS = {
    "enabled": False,
    "store_dir": "",                 # approval state + per-pass logs (outside Git)
    "drafts_dir": "",                # default: gatepass.out_dir  (<dir>/<requester_key>/<pass>.pdf)
    "signatures_dir": "",            # CM / RE signature images (outside Git); read only by the stamper
    "stamp_image": "",               # company stamp file name inside signatures_dir; added when the pass goes to the CM
    "mode": "test",                  # 'test': approvers must be owner numbers; 'live': the real CM / RE
    "cm_jid": "",                    # active CM id (added to approvers.cm.jids)
    "re_jid": "",                    # active RE id (added to approvers.re.jids)
    "approvers": {
        "cm": {"jids": [], "name": "CM", "first_name_ar": "", "signature_file": ""},
        "re": {"jids": [], "name": "RE", "first_name_ar": "", "signature_file": ""},
    },
    "owners": [],                    # told after owners_after_h, on rejections, expiries, held passes
    "final_to_owners": False,        # signed PDF also to the owners
    "rejections_to_owners": True,
    "timers": {"remind_after_h": 2, "owners_after_h": 6, "expire_after_h": 24},
    "expired_licence_policy": "block",   # 'block' (owner OVERRIDE <n> releases) or 'warn'
    "blocking_docs": ["vehicle_registration", "licence"],
    "late_reply_window_h": 72,
    "require_sidecar": True,         # the engine's <draft>.json (signed false + sha256) must match
    # one person who is CM and RE: an APPROVE this many seconds or less after their own CM signature is a double tap
    # (not the RE signature; they get the 'not counted, send APPROVE again' line every time). 0 = off (owner, 20 Nov):
    # their APPROVE after the CM signature is the RE signature.
    "self_approval_window_s": 0,
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k.startswith("_"):
            continue
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _path(p) -> str:
    if not p:
        return ""
    from zevbot.config import resolve_repo_path
    return str(resolve_repo_path(p))


def settings(cfg: dict) -> dict:
    cfg = cfg or {}
    s = _merge(DEFAULTS, cfg.get("approvals") or {})
    gp = cfg.get("gatepass") or {}
    if not s["drafts_dir"]:
        s["drafts_dir"] = gp.get("out_dir", "")
    s["ledger_path"] = gp.get("ledger_path", "")
    s["number_prefix"] = str(gp.get("number_prefix", "GP-"))
    for k in ("store_dir", "drafts_dir", "signatures_dir", "ledger_path"):
        s[k] = _path(s[k])
    if s["expired_licence_policy"] not in ("block", "warn"):
        s["expired_licence_policy"] = "block"
    if s["mode"] not in ("test", "live"):
        s["mode"] = "test"
    s["owners"] = [str(j) for j in s.get("owners") or [] if j]
    for r in ("cm", "re"):
        a = s["approvers"][r]
        jids = [str(s[f"{r}_jid"])] if s.get(f"{r}_jid") else []
        jids += [str(j) for j in a.get("jids") or [] if j and str(j) not in jids]
        if s["mode"] == "test":          # test phase: only the owners' own numbers may act as CM / RE
            jids = [j for j in jids if j in s["owners"]]
        a["jids"] = jids
    try:
        s["self_approval_window_s"] = max(0.0, float(s.get("self_approval_window_s") or 0))
    except (TypeError, ValueError):
        s["self_approval_window_s"] = 0.0
    for k, v in DEFAULTS["timers"].items():
        try:
            s["timers"][k] = float(s["timers"].get(k, v))
        except (TypeError, ValueError):
            s["timers"][k] = float(v)
    return s
