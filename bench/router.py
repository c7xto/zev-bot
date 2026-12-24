"""Router interface for the bench, plus an adapter that mirrors what the CURRENT main code decides.

Interface (any router the bench scores implements this):

    classify(text: str, attachments: list[dict] | None, context: dict | None) -> dict
        {"intent": "GATEPASS" | "DC_LOOKUP" | "APPROVAL_COMMAND" | "CHAT",
         "confidence": float in [0, 1],
         "method": short str (which rule / model decided)}

    attachments: [{"kind": "image" | "pdf" | "audio", "name": str?}]  (synthetic in the eval set)
    context:     {"last_intent": INTENT | None,   # what the previous turn of this sender was about
                  "open_gatepass": bool,           # photos / a gate pass request are still open
                  "pending_approval": bool,        # a pass is waiting for this sender's YES / NO
                  "history": [{"from": "user" | "bot", "text": str}]}

Plugging in another router (e.g. the deterministic router being built on the gatepass-v2 branch):

    python -m bench.run --router some.module:classify      (or env BENCH_ROUTER=some.module:classify)

The target may be a function or an object/class with .classify; it is called with
(text, attachments, context) and, if that raises TypeError, with (text) only. Its result is normalised:
unknown intents become CHAT with method "invalid:<raw>", a missing confidence becomes 0.5.

MainAdapter: main has no intent router. Before the model it only decides (pilot.intake / run_job):
  * media from a gate-pass role goes to the gate pass flow,
  * done / cancel words close or cancel an open gate pass request,
  * the approvals engine (zevbot.approvals.words) takes YES / NO / approve <n> / override <n>,
  * a short follow-up joins an open gate pass request (pilot._open_request),
and everything else goes to the model, which picks DC tools itself. To give the bench something to score,
the adapter adds the deterministic DC signals that already exist on main (zevbot.dc.refs.parse_refs,
zevbot.dc.service is_update_request / is_write_request / query_filters, zevbot.dc.topic synonyms and
is_followup) plus a minimal gate-pass keyword list. Each rule reports its own method name so the report
can show which signals carry the score. Learned patterns (bench/learned) are applied when given.
"""
from __future__ import annotations

import importlib
import os
import re
from typing import Callable, Protocol

from bench import learned as learned_mod
from bench.textutil import has_phrase, norm, tokens

INTENTS = ("GATEPASS", "DC_LOOKUP", "APPROVAL_COMMAND", "CHAT")


class Router(Protocol):
    name: str

    def classify(self, text: str, attachments: list | None = None, context: dict | None = None) -> dict: ...


def result(intent: str, confidence: float, method: str) -> dict:
    return {"intent": intent, "confidence": round(float(confidence), 3), "method": method}


def normalise(res) -> dict:
    if isinstance(res, str):
        res = {"intent": res}
    if not isinstance(res, dict):
        return result("CHAT", 0.0, "invalid:non_dict")
    intent = str(res.get("intent") or res.get("route") or "").upper()
    try:
        conf = float(res.get("confidence", 0.5))
    except (TypeError, ValueError):
        conf = 0.5
    conf = min(1.0, max(0.0, conf))
    method = str(res.get("method") or res.get("source") or "unknown")[:60]
    if intent not in INTENTS:
        return result("CHAT", 0.0, f"invalid:{intent[:20]}")
    return result(intent, conf, method)


# ---------------------------------------------------------------- main adapter
_GP_WORDS = ("gate pass", "gatepass", "gate-pass", "material pass", "exit pass", "access pass", "entry pass",
             "material exit", "material access", "تصريح", "جيت باس", "قيت باس", "تصريح خروج", "تصريح دخول")
_TEACH_RE = re.compile(r"\b(from now on|always|never|don'?t ever|remember that|learn)\b", re.I)


# Frozen copies of zevbot.jobs DONE_WORDS / CANCEL_WORDS as they were on main 8e6fada (removed by the v2 flow).
_OLD_DONE = frozenset({"done", "yes", "ok", "okay", "start", "go", "that's all", "thats all", "تم", "خلاص",
                       "نعم", "ابدأ", "بس"})
_OLD_CANCEL = frozenset({"cancel", "stop", "الغاء", "إلغاء", "الغ", "ألغ"})


def is_cancel_word(text) -> bool:
    return " ".join(str(text or "").lower().replace("❌", " cancel ").split()).strip(" .!") in _OLD_CANCEL


def is_done_word(text) -> bool:
    return " ".join(str(text or "").lower().replace("✅", " ").replace("👍", " ok ").split()).strip(" .!") in _OLD_DONE


class MainAdapter:
    """The pre-v2 main (8e6fada) decisions, frozen as the historical baseline ('main-old')."""

    name = "main-old"

    def __init__(self, learned: dict | None = None):
        from zevbot.dc.topic import DEFAULT_SYNONYMS
        self.learned = learned if learned is not None else learned_mod.load()
        syn = {k: list(v) for k, v in DEFAULT_SYNONYMS.items()}
        for k, v in learned_mod.dc_synonyms(self.learned).items():
            syn.setdefault(k, []).extend(v)
            syn[k].append(k)
        # 'external' alone is a qualifier, not a topic: it only counts next to a type word
        self.topics = {k: sorted(set(v), key=len, reverse=True) for k, v in syn.items() if k != "external"}
        self.patterns = [(p["phrase"], p["intent"]) for p in self.learned.get("router_patterns", [])]

    # helpers
    def _topic_hit(self, text: str) -> bool:
        return any(has_phrase(text, w) for words in self.topics.values() for w in words)

    def classify(self, text: str, attachments: list | None = None, context: dict | None = None) -> dict:
        from zevbot.approvals import words as W
        from zevbot.dc.refs import parse_refs
        from zevbot.dc.service import is_update_request, is_write_request, query_filters
        from zevbot.dc.topic import is_followup

        text = text or ""
        ctx = context or {}
        atts = [a for a in (attachments or []) if isinstance(a, dict)]
        kinds = {str(a.get("kind", "")).lower() for a in atts}
        open_gp = bool(ctx.get("open_gatepass"))
        pending = bool(ctx.get("pending_approval"))
        last = ctx.get("last_intent")

        # 1. media from a gate-pass role -> gate pass flow (pilot._gatepass_flow)
        if kinds & {"image", "pdf"}:
            return result("GATEPASS", 0.9, "attachment")
        # 2. done / cancel words with an open request (pilot.intake)
        if open_gp and is_done_word(text):
            return result("GATEPASS", 0.95, "done_word")
        if open_gp and is_cancel_word(text):
            return result("GATEPASS", 0.95, "cancel_word")
        # 3. approvals engine: override <n>, "ok <n>" or a no with a pass number
        if W.override_num(text):
            return result("APPROVAL_COMMAND", 0.99, "override")
        reply = W.parse(text)
        if reply is not None and reply.num:
            return result("APPROVAL_COMMAND", 0.95, "approval_word_num")
        # 4. DC hard signals
        if parse_refs(text):
            return result("DC_LOOKUP", 0.95, "dc_ref")
        if is_write_request(text):
            return result("DC_LOOKUP", 0.85, "dc_write_request")
        # 5. owner-approved learned phrases
        for phrase, intent in self.patterns:
            if has_phrase(text, phrase):
                return result(intent, 0.8, "learned")
        # 6. yes / no while a pass waits for this sender
        if reply is not None and pending:
            return result("APPROVAL_COMMAND", 0.85, "approval_word_pending")
        if pending and W.approval_like(text):     # not the one-word OK: the engine answers it once 'reply OK'
            return result("APPROVAL_COMMAND", 0.8, "approval_attempt_pending")
        # 7. DC soft signals
        f = query_filters(text)
        if self._topic_hit(text) and not open_gp:
            return result("DC_LOOKUP", 0.75, "dc_topic")
        if is_update_request(text):
            return result("DC_LOOKUP", 0.7, "dc_update_phrase")
        if f["ref_type"] and (f["status"] or f["open_only"] or re.search(r"\bsubmittals?\b|\bstatus\b", text, re.I)):
            return result("DC_LOOKUP", 0.7, "dc_filters")
        if is_followup(text) and last == "DC_LOOKUP":
            return result("DC_LOOKUP", 0.7, "dc_followup")
        # 8. gate pass words; a short follow-up joins an open request (pilot._open_request)
        if any(has_phrase(text, w) for w in _GP_WORDS):
            return result("GATEPASS", 0.7, "gp_keyword")
        if open_gp and len(tokens(text)) <= 8 and not _TEACH_RE.search(text):
            return result("GATEPASS", 0.6, "open_request")
        if reply is not None:
            return result("CHAT", 0.3, "approval_word_no_context")
        # 9. everything else goes to the model
        return result("CHAT", 0.4, "model")


class V2Adapter:
    """zevbot.router (gate pass flow v2): code rules only, no model call, owner role (docs/ROUTER.md).
    Learned data: the given snapshot, else what zevbot.router reads itself (bench/learned/current.json)."""

    name = "v2"

    def __init__(self, learned: dict | None = None, role: str = "owner"):
        from zevbot.router import Router
        self.router = Router({}, classify=None, learned=learned)
        self.role = role

    def classify(self, text: str, attachments: list | None = None, context: dict | None = None) -> dict:
        res = self.router.classify_message(text, attachments or [], context or {}, role=self.role)
        out = normalise(res)
        if res.get("rule"):
            out["method"] = f"{res.get('method')}:{res['rule']}"
        return out


class _Wrapped:
    def __init__(self, target: Callable, name: str):
        self.target, self.name = target, name

    def classify(self, text, attachments=None, context=None) -> dict:
        try:
            out = self.target(text, attachments or [], context or {})
        except TypeError:
            out = self.target(text)
        return normalise(out)


def load_router(spec: str | None = None, learned: dict | None = None):
    """'v2' (default: zevbot.router), 'main-old' (pre-v2 main) or 'pkg.module:attr'.
    env BENCH_ROUTER is used when spec is None."""
    spec = spec or os.environ.get("BENCH_ROUTER") or "v2"
    if spec in ("v2", "main", "zevbot.router:classify"):
        return V2Adapter(learned)
    if spec == "main-old":
        return MainAdapter(learned)
    if ":" not in spec:
        raise ValueError("router spec must be 'v2', 'main-old' or 'module:attr'")
    mod_name, attr = spec.split(":", 1)
    obj = getattr(importlib.import_module(mod_name), attr)
    if isinstance(obj, type):
        obj = obj()
    fn = obj.classify if hasattr(obj, "classify") else obj
    if not callable(fn):
        raise TypeError(f"{spec} is not callable")
    return _Wrapped(fn, spec)


__all__ = ["INTENTS", "MainAdapter", "V2Adapter", "Router", "load_router", "normalise", "result", "norm"]
