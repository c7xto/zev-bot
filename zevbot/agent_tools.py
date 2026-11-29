"""Read-only tools of the Claude-first agent (zevbot/agent.py), served by zevbot/lookup_server.py in agent mode only.

Agent mode is switched on by trusted code (ZEVBOT_AGENT=1 plus ZEVBOT_AGENT_CTX, a private per-run JSON file the agent
writes), never by message text. The live responder never sees these tools: they are not in zevbot/roles.py's table and
the server lists them only in agent mode, for a role with Document Control rights.

  submittal_search  MASTER LOGS + the Gmail index by soft words and filters (type / discipline / code / status / recent)
  list_from_card    the items of a bot list card (the quoted one by default), enriched, and in recency order
  file_availability which cached copies exist for a reference and revision (never sends, never fetches)

Action tools (send_file, page_count, watch, gatepass_request): this server never runs one. A call validates its reference and
returns "would_call"; the agent's tool calls ARE the plan. In shadow mode (step 1, and agent.actions=shadow) the plan is only
recorded; in agent.actions=live the PILOT executes it after the turn, in-process, through the fixed rules' own code paths
and behind the gates of zevbot/agent_actions.py.

Every result is plain JSON the model may quote; nothing here reads or returns a phone number or a name. A failure
returns a fixed line, never a path or a trace.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from pathlib import Path

from zevbot.dc import display as D
from zevbot.dc.codes import status_code
from zevbot.dc.refs import TYPE_ALIASES, parse_refs

ADMIN = "admin"                      # the role name the DC service's own gate expects
MAX_ITEMS = 12                       # a search result is never longer than this
DEFAULT_RECENT_DAYS = 30
UNAVAILABLE = {"status": "unavailable", "note": "The Document Control data cannot be read right now."}
# words that carry no search meaning (the model passes soft words; code never requires every word to match)
_STOP = frozenset("the a an of for and or to in on at is are was were it its this that these those please pls send me "
                  "give get show check any all new recent recently latest last latest one ones copy copies sheet sheets "
                  "comment comments commented revise resubmit resubmitted resubmission rev revision revisions submittal "
                  "submittals shop drawing drawings sd mat ms tec prq code status returned return".split())
_WORD = re.compile(r"[a-z0-9]+")

SEARCH_TOOL = {
    "name": "submittal_search",
    "description": (
        "Search the Document Control register (MASTER LOGS, cross-checked with the email index) by soft words and "
        "filters. NEVER requires every word to match: pass only the topic words (e.g. 'wall'), and put type, "
        "discipline, status and recency in the filters. Returns the LATEST revision of each match with its dates, "
        "code and status, newest activity first. type: SD shop drawings, MAT materials, MS method statements, TEC, "
        "PRQ, RFI, NCR. disc: the discipline code in the reference (STR structural, LAN landscape, MEC mechanical, "
        "ELE electrical, ARC architectural ...; `disciplines` in the result lists what the log holds). code: A "
        "approved, B approved as noted, C revise and resubmit, D rejected (one or several letters, e.g. 'CD'). "
        "status: open (still with the consultant), returned, withdrawn. recent: true or a number of days = only "
        "items with activity in that window (default 30)."),
    "inputSchema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "topic words only; may be empty when the filters say it all"},
        "type": {"type": "string"}, "disc": {"type": "string"}, "code": {"type": "string"},
        "status": {"type": "string", "enum": ["open", "returned", "withdrawn", "any"]},
        "recent": {"description": "true, or a number of days"},
        "limit": {"type": "integer", "description": f"at most {MAX_ITEMS}"}}},
}
LIST_TOOL = {
    "name": "list_from_card",
    "description": (
        "The items of a list card the bot sent (leave `quoted` empty for the card the user is replying to). Returns "
        "each reference in the card's own order with its latest revision, dates and status from the register, plus "
        "`recent_first` (the same references, newest activity first) and `oldest_first`. Use it to answer 'recent "
        "ones', 'the first', 'the returned ones', 'all of them' from the card itself instead of asking."),
    "inputSchema": {"type": "object", "properties": {"quoted": {"type": "string",
                    "description": "the card text; empty = the card this message replies to"}}},
}
AVAILABILITY_TOOL = {
    "name": "file_availability",
    "description": (
        "Which copies of one submittal revision are cached for sending (read-only: nothing is sent or fetched). "
        "kind: fresh (cover as submitted), commented (the returned cover with the consultant's stamp), comment_sheet "
        "(the consultant's comment sheet alone), full (the whole package), all. Returns the cached kinds with page counts, "
        "whether the revision was returned, a link when only a link exists, and `available` for the kind asked."),
    "inputSchema": {"type": "object", "properties": {
        "ref": {"type": "string", "description": "a reference such as SD-STR-0084"},
        "rev": {"type": "integer", "description": "revision number; omit for the latest"},
        "kind": {"type": "string", "enum": ["fresh", "commented", "comment_sheet", "full", "all"]}},
        "required": ["ref"]},
}
_KIND = {"type": "string", "enum": ["fresh", "commented", "comment_sheet", "full", "all"]}
ACTION_TOOL_DEFS = [
    {"name": "send_file",
     "description": ("ACTION (a plan: the system runs it after your turn, behind its safety checks, or only records it in shadow mode). Send the cover sheet / comment sheet / full copy of one "
                     "revision to the user. Call it once per reference and revision, only after submittal_search or "
                     "list_from_card gave you the exact reference and revision."),
     "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}, "rev": {"type": "integer"},
                                                      "kind": _KIND}, "required": ["ref"]}},
    {"name": "page_count",
     "description": "ACTION (a plan, see send_file). Count the pages of a cached copy and tell the user.",
     "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}, "rev": {"type": "integer"},
                                                      "kind": _KIND}, "required": ["ref"]}},
    {"name": "watch",
     "description": ("ACTION (a plan, see send_file). Inform the user when a copy that does not exist yet "
                     "arrives (for example the comment sheet of a revision still with the consultant)."),
     "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}, "rev": {"type": "integer"},
                                                      "kind": _KIND}, "required": ["ref"]}},
    {"name": "gatepass_request",
     "description": ("ACTION (a plan, see send_file; the gate pass desk drafts it and asks the sender first, you never send a pass). The message is a gate pass / material exit pass / access "
                     "pass request or part of one. Hands the user's own words to the gate pass desk."),
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
]
READ_TOOL_DEFS = [SEARCH_TOOL, LIST_TOOL, AVAILABILITY_TOOL]
AGENT_TOOL_DEFS = READ_TOOL_DEFS + ACTION_TOOL_DEFS
READ_TOOL_NAMES = frozenset(t["name"] for t in READ_TOOL_DEFS)
ACTION_TOOL_NAMES = frozenset(t["name"] for t in ACTION_TOOL_DEFS)
AGENT_TOOL_NAMES = READ_TOOL_NAMES | ACTION_TOOL_NAMES


def _date(v) -> _dt.date | None:
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    try:
        return _dt.date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def words_of(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(str(text or "").lower()) if len(w) >= 3 and w not in _STOP]


def title_score(tokens: list[str], title: str, key: str = "") -> int:
    """How many of the soft words the title (or reference) holds, word start to word start ('wall' ~ 'walls')."""
    have = [_stem(w) for w in _WORD.findall(f"{title} {key}".lower())]
    return sum(1 for t in tokens if any(h.startswith(t) or (len(h) >= 4 and t.startswith(h)) for h in have))


def isolate(svc):
    """Make a DC service read-only for the agent: the topic memory and the MORE pages live in this process only, the brain
    store and the discrepancy log write nowhere. The shared parse cache (dc_index.json) stays: it is a cache of the
    workbook, not state of any chat. Idempotent; returns the same service."""
    if getattr(svc, "_agent_isolated", False):
        return svc
    from zevbot.dc.brainstore import BrainStore
    from zevbot.dc.service import MORE_TTL_S, DiscrepancyLog
    from zevbot.dc.topic import MorePages, TopicMemory
    clock = getattr(svc, "clock", None) or __import__("time").time
    svc.memory = TopicMemory(float(getattr(svc.memory, "ttl", 1800)), clock)
    svc._more = MorePages(None, MORE_TTL_S, clock)
    svc.brain = BrainStore(None, clock)
    svc.discrepancies = DiscrepancyLog(None)
    svc._agent_isolated = True
    return svc


def make_service(ctx: dict):
    """The DC service of this run: the live one (default config) or, for the bench, the fixture the ctx names."""
    from zevbot.config import load_config
    from zevbot.dc.service import DCService
    cfg = load_config(ctx.get("config") or None)
    now = ctx.get("now")
    kw = {"clock": (lambda: float(now))} if now else {}
    if ctx.get("state_dir"):
        kw["state_dir"] = Path(ctx["state_dir"])
    if ctx.get("tmp_dir"):
        kw["tmp_dir"] = ctx["tmp_dir"]
    return isolate(DCService(cfg, **kw))


class AgentTools:
    """The tools of one agent run. `service` is a callable returning the DCService (built lazily), `ctx` the run's
    private context (quoted card, config path ...). Every method returns a plain dict."""

    def __init__(self, service, ctx: dict | None = None, cfg_fn=None):
        self._service = lambda: isolate(service())     # every read tool of the agent goes through the isolated service
        self.ctx = ctx or {}
        self._cfg_fn = cfg_fn

    # ------------------------------------------------------------------ dispatch
    def call(self, name: str, args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        try:
            if name == "submittal_search":
                return self.submittal_search(args)
            if name == "list_from_card":
                return self.list_from_card(args)
            if name == "file_availability":
                return self.file_availability(args)
            if name in ACTION_TOOL_NAMES:
                if name != "gatepass_request" and not parse_refs(str(args.get("ref") or "")):
                    return {"tool": name, "status": "bad_ref", "note": "Pass the reference from submittal_search or "
                            "list_from_card, like SD-STR-0084; nothing was planned."}
                return self.would_call(name, args, live=bool(self.ctx.get("live")))
        except Exception:                                  # never a path, a trace or data through an error
            return dict(UNAVAILABLE)
        return {"status": "error", "note": f"unknown tool '{name}'"}

    @staticmethod
    def would_call(name: str, args: dict, live: bool = False) -> dict:
        """An action tool never runs here: it is the plan. Shadow: recorded. Live: the pilot runs it after the turn."""
        note = ("Live mode: the system carries this out after you finish, through its own checks (more than one item or file "
                "is first confirmed with the sender). Do not describe it as done, and keep your reply to one short line."
                if live else
                "Shadow mode: nothing was executed. Treat the action as accepted, but word your reply as "
                "what will happen next, never as already done.")
        return {"tool": name, "status": "would_call", "args": {k: v for k, v in args.items()
                                                                  if k in ("ref", "rev", "kind")}, "note": note}

    # ------------------------------------------------------------------ shared reads
    def _start(self):
        svc = self._service()
        _q, ctx = svc._start("", ADMIN, "agent")
        if not isinstance(ctx, dict) or "rows" not in ctx:
            return svc, None
        return svc, ctx

    @staticmethod
    def _item(rec: dict, key: str) -> dict:
        last = max(filter(None, (_date(rec.get("sent")), _date(rec.get("returned")), _date(rec.get("withdrawn")))),
                   default=None)
        code = "" if rec.get("code_pending") else status_code(rec.get("status_raw"), rec.get("ref_type"))
        return {"ref": rec.get("ref") or key, "key": key, "rev": rec.get("rev"), "rev_num": rec.get("rev_num"),
                "title": D.clean_title(rec.get("title") or ""),
                "submitted": rec.get("sent") or None, "returned": rec.get("returned") or None,
                "withdrawn": rec.get("withdrawn") or None, "code": code or None, "status": D.status_words(rec),
                "last_activity": last.isoformat() if last else None,
                "in_master_logs": bool(rec.get("has_log")), "from_email": bool(rec.get("has_email"))}

    @staticmethod
    def _freshness(ctx: dict) -> dict:
        g = ctx["gmail"]
        return {"used": bool(g.get("fresh")), "available": bool(g.get("available", g.get("fresh")))}

    # ------------------------------------------------------------------ submittal_search
    def submittal_search(self, args: dict) -> dict:
        svc, ctx = self._start()
        if ctx is None:
            return dict(UNAVAILABLE)
        text = str(args.get("text") or "")[:200]
        tokens = list(dict.fromkeys(words_of(text)))
        typ = str(args.get("type") or "").strip().upper()
        typ = TYPE_ALIASES.get(typ, typ)
        disc = str(args.get("disc") or "").strip().upper()
        codes = frozenset(c for c in str(args.get("code") or "").upper() if c.isalpha())
        status = str(args.get("status") or "any").strip().lower()
        recent = args.get("recent")
        days = None
        if recent is True or str(recent).strip().lower() in ("true", "yes"):
            days = DEFAULT_RECENT_DAYS
        elif isinstance(recent, (int, float)) and not isinstance(recent, bool) and recent > 0:
            days = int(recent)
        elif isinstance(recent, str) and recent.strip().isdigit():
            days = int(recent.strip())
        try:
            limit = max(1, min(int(args.get("limit") or MAX_ITEMS), MAX_ITEMS))
        except (TypeError, ValueError):
            limit = MAX_ITEMS
        today = ctx["today"]
        # 1) candidates by type / discipline from the log's latest rows; 2) the soft words only RANK and drop zero hits
        keys, seen = [], set()
        for r in ctx["rows"]:
            if not r.get("is_latest") or r["ref_key"] in seen:
                continue
            t = TYPE_ALIASES.get(r["ref_type"], r["ref_type"])
            parts = r["ref_key"].split("-")
            if typ and t != typ:
                continue
            if disc and parts[1:2] != [disc]:
                continue
            seen.add(r["ref_key"])
            keys.append(r["ref_key"])
        scored = []
        for k in keys:
            row_title = next((r.get("title") or "" for r in ctx["rows"] if r["ref_key"] == k and r.get("is_latest")), "")
            s = title_score(tokens, row_title, k) if tokens else 0
            if tokens and s == 0:
                continue
            scored.append((k, s))
        svc.prime_mail([k for k, _ in scored[:80]], ctx)
        items = []
        for k, s in scored:
            rec = svc._latest_named(k, ctx)
            if rec is None:
                continue
            code = "" if rec.get("code_pending") else status_code(rec.get("status_raw"), rec.get("ref_type"))
            if codes and code not in codes:
                continue
            if status == "open" and not svc._is_open(code, rec):
                continue
            if status == "returned" and not (rec.get("returned") and not rec.get("withdrawn")):
                continue
            if status == "withdrawn" and not (rec.get("withdrawn") or code == "W"):
                continue
            it = self._item(rec, k)
            it["_score"] = s
            items.append(it)
        total_before_window = len(items)
        if days is not None:
            cut = today - _dt.timedelta(days=days)
            items = [i for i in items if (_date(i["last_activity"]) or _dt.date.min) >= cut]
        items.sort(key=lambda i: (i["_score"], i["last_activity"] or ""), reverse=True)
        if days is not None:                                       # recency decides the order of a "recent" ask
            items.sort(key=lambda i: (i["last_activity"] or "", i["_score"]), reverse=True)
        shown = items[:limit]
        for i in shown:
            i.pop("_score", None)
        out = {"tool": "submittal_search", "status": "found" if shown else "none", "count": len(items),
               "shown": len(shown), "items": shown, "today": today.isoformat(),
               "disciplines": sorted(svc._disciplines(ctx["rows"])), "email_data": self._freshness(ctx),
               "words_used": tokens, "filters": {"type": typ or None, "disc": disc or None,
                                                  "code": "".join(sorted(codes)) or None, "status": status,
                                                  "recent_days": days}}
        if days is not None and not items and total_before_window:
            out["note"] = (f"{total_before_window} match(es) exist but none has activity in the last {days} days; "
                           "retry without `recent` to see them.")
        elif not shown:
            out["note"] = ("Nothing matched. Retry with fewer words, a different type or discipline code, or no "
                           "filter; only then tell the user nothing was found.")
        if len(items) > len(shown):
            out["more"] = len(items) - len(shown)
        return out

    # ------------------------------------------------------------------ list_from_card
    def list_from_card(self, args: dict) -> dict:
        svc, ctx = self._start()
        if ctx is None:
            return dict(UNAVAILABLE)
        card = str(args.get("quoted") or "").strip() or str(self.ctx.get("quoted") or "")
        refs = list(dict.fromkeys(r["key"] for r in parse_refs(card)))[:40]
        if not refs:
            return {"tool": "list_from_card", "status": "none", "count": 0,
                    "note": "The card holds no submittal references."}
        svc.prime_mail(refs, ctx)
        items, missing = [], []
        for n, k in enumerate(refs, 1):
            rec = svc._latest_named(k, ctx)
            if rec is None:
                missing.append(k)
                continue
            it = self._item(rec, k)
            it["position"] = n
            items.append(it)
        dated = [i for i in items if i["last_activity"]]
        newest = [i["key"] for i in sorted(dated, key=lambda i: i["last_activity"], reverse=True)]
        oldest = list(reversed(newest))
        return {"tool": "list_from_card", "status": "found" if items else "none", "count": len(items),
                "items": items, "recent_first": newest, "oldest_first": oldest, "not_in_log": missing,
                "today": ctx["today"].isoformat(), "email_data": self._freshness(ctx)}

    # ------------------------------------------------------------------ file_availability
    def file_availability(self, args: dict) -> dict:
        from zevbot import transmittals as TX
        found = parse_refs(str(args.get("ref") or ""))
        if not found:
            return {"tool": "file_availability", "status": "bad_ref", "note": "Pass a reference like SD-STR-0084."}
        key = found[0]["key"]
        ref = TX.ref_of_key(key)
        if ref is None:
            return {"tool": "file_availability", "status": "bad_ref", "note": "Not a submittal reference."}
        svc, ctx = self._start()
        rec = None
        if ctx is not None:
            svc.prime_mail([key], ctx)
            rec = svc._latest_named(key, ctx)
        try:
            rev = int(args["rev"]) if args.get("rev") is not None else (rec["rev_num"] if rec else None)
        except (TypeError, ValueError):
            rev = rec["rev_num"] if rec else None
        cfg = self._cfg_fn() if self._cfg_fn else {}
        s = TX.settings(cfg)
        cache = TX.Cache(s["dir"]) if s.get("enabled") and s.get("dir") else None
        have_all = cache.sheets(ref) if cache is not None and cache.exists() else {}
        by_rev = {}
        for n, kinds in sorted(have_all.items()):
            by_rev[str(n)] = {"cached": {k: {"pages": v.get("pages")} for k, v in kinds.items()},
                              "link": bool(cache.link(ref, n)), "too_large_to_send": bool(cache.large(ref, n))}
        have = have_all.get(rev, {}) if rev is not None else {}
        recs = {r["rev_num"]: r for r in (svc._merge(key, ctx) if ctx is not None else [])}
        r = recs.get(rev) or rec
        returned = bool(r and TX.is_returned({"status": r.get("status_raw"), "type": r.get("ref_type"),
                                              "returned": r.get("returned")}))
        kind = str(args.get("kind") or "").strip().lower()
        want = self._kinds_for(TX, kind, have)
        out = {"tool": "file_availability", "status": "found" if r else "not_in_log", "ref": key, "rev": rev,
               "returned": returned, "returned_date": (r or {}).get("returned") or None,
               "cached_kinds": sorted(have), "revisions_cached": by_rev,
               "cache_available": cache is not None and cache.exists()}
        if kind:
            out["kind"] = kind
            out["available"] = bool(want)
            out["would_send"] = want
            if not want:
                out["why_not"] = ("the revision is still with the consultant: there is no comment sheet yet"
                                  if kind in ("comment_sheet", "commented") and not returned
                                  else "no such copy is cached; it may be fetched on demand")
        return out

    @staticmethod
    def _kinds_for(TX, kind: str, have: dict) -> list[str]:
        """The cached kinds a request of this kind would send (a read-only mirror of the pilot's choice)."""
        fresh = [k for k in (TX.CS.FRESH_CLEAN, TX.CS.FRESH_SIGNED) if k in have]
        if kind == "fresh":
            return fresh
        if kind == "comment_sheet":
            keys = TX.comment_keys(have)
            return keys or ([TX.FULL_RETURNED] if TX.FULL_RETURNED in have else [])
        if kind == "commented":
            return ([TX.CS.COMMENTED] + TX.comment_keys(have)) if TX.CS.COMMENTED in have else []
        if kind == "full":
            return [k for k in (TX.FULL_RETURNED, TX.FULL) if k in have][:1]
        if kind == "all":
            return sorted(have)
        return []


def result_text(res: dict) -> dict:
    """The MCP content wrapper of a tool result."""
    return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]}
