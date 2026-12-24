"""Claude-first agent, step 2: ACTION TOOLS with gates (docs/AGENT.md).

Step 1 (shadow) only observed. Step 2 lets the agent ACT, through the SAME code paths the fixed rules use, never beside them:

  send_file     Pilot._serve_transmittal (index-first lookup, cache, on-demand fetch, the house caption, the outbox)
  page_count    the same path with a PageAsk (counted locally, one card)
  watch         FileWatcher._register (the watch store, one card)
  gatepass_request  a HAND-OFF: the agent never drafts or sends a gate pass; the message continues into the existing
                gate pass flow (draft first, "YES N" to the CM), exactly as without the agent

The agent's MCP server (a child process of `claude -p`) cannot send anything: an action tool only validates and returns
"would_call". The agent's tool calls are the plan (the stream is the ground truth); the PILOT executes the plan after the
turn, in this module, behind the gates below.

  agent.actions   off | shadow | live (default off)
    off     step 1 as before: the tools are recorded as would_call (agent.shadow), nothing else changes
    shadow  as off, and every plan also goes through the gates; the verdict and whether the plan matched what the fixed
            rules did are recorded (metadata only). Nothing is executed.
    live    for the senders in agent.actions_roles (default owner + admin), BEFORE the file / page / mail handlers: the
            agent reads the message, and its plan is executed behind the gates. Anything it does not act on, or any
            gate that says no, falls through to the fixed rules unchanged.

Gates (a message that fails one is simply the fixed rules' message, never dropped):
  role         agent.actions_roles AND the privilege the fixed rules ask (owner / admin); a listed role without it gets the
               fixed refusal card, once per ten minutes. An admin is never refused.
  flow         an open gate pass request / ask / pending approval owns the words: the agent is not asked
  voice/media  text only
  exact first  a strict, complete command ("cover page of MAT-LAN-0016") stays with the fixed rules (agent.actions_exact_first)
  pace         one turn at a time, agent.max_per_hour (15), agent.min_gap_s, the back-off after a Claude error, the kill switch
  sender cap   agent.actions_per_sender_hour (12) actions per sender per hour
  targets      every reference must be in MASTER LOGS, the revision too, and must come from a tool result or the user's own
               words (never invented); at most 3 items
  one message  one event gives ONE outbound: the PDF with its caption (the agent's own reply is never sent beside it), or one
               card. A send of more than one item, or of more than one file, is first a "Send these N? Reply YES" card; only a
               YES that answers THAT card (swipe-reply, or the bot's last message under five minutes old) sends, once.
  outbox       every message and file goes through the outbox: kill switch, rate limits, per-recipient limit, pacing, caps

Logging: <state>/agent/shadow.jsonl, metadata only (mode, gate, plan tool names / kinds / counts, outcome, timings, the
ref keys the log already carries). No message text, no reply text, no number, no name.
"""
from __future__ import annotations

import collections
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from zevbot import agent as AG
from zevbot import filereq as FR
from zevbot import pagecount as PC
from zevbot import quotes as QU
from zevbot import router as RT
from zevbot import roles as R
from zevbot import transmittals as TX
from zevbot import watcher as FW
from zevbot.dc.refs import parse_refs

MAX_ITEMS = 3
SEND, PAGES, WATCH = "send_file", "page_count", "watch"
EXEC_TOOLS = (SEND, PAGES, WATCH)
# the agent's `kind` words -> the transmittal path's kinds
KIND_MAP = {"": "", "fresh": "fresh", "commented": TX.CS.COMMENTED, "comment_sheet": TX.COMMENT, "full": TX.FULL,
            "all": TX.ALL}
WATCH_KIND = {"comment_sheet": FW.W_COMMENT, "commented": FW.W_COMMENTED, "full": FW.W_FULL}
ACTION_FAMILIES = frozenset({"files", "pages", "watch", "gatepass"})

CARD = {"en": {"head": "Send these {n}?", "head_files": "Send these {n} files?", "foot": "Reply YES to send them.", "pages": "Count the pages", "watch": "Tell me when it comes",
               "rev": "Rev", "latest": "latest revision", "files": "{n} files", "file": "1 file"},
        "ar": {"head": "هل أرسل هذه ({n})؟", "head_files": "هل أرسل هذه الملفات ({n})؟", "foot": "رد بنعم للإرسال.", "pages": "عدّ الصفحات", "watch": "أخبرني عند وصولها",
               "rev": "مراجعة", "latest": "آخر مراجعة", "files": "{n} ملفات", "file": "ملف واحد"}}


@dataclass
class Item:
    tool: str                      # send_file | page_count | watch
    ref: tuple                     # (type, discipline, number)
    rev: int | None = None
    kind: str = ""                 # the agent's word: "", fresh, commented, comment_sheet, full, all
    files: int = 0                 # the cached files a send would carry now (0: none cached or not a send)

    def as_dict(self) -> dict:
        return {"tool": self.tool, "ref": list(self.ref), "rev": self.rev, "kind": self.kind}

    @staticmethod
    def from_dict(d: dict) -> "Item":
        return Item(str(d["tool"]), tuple(d["ref"]), d.get("rev"), str(d.get("kind") or ""))


@dataclass
class Plan:
    verdict: str                   # none | handoff | denied | invalid | too_many | execute | confirm
    reason: str = ""
    items: list = field(default_factory=list)

    def meta(self) -> list[dict]:
        return [{"tool": i.tool, "kind": i.kind, "files": i.files} for i in self.items]


# ---------------------------------------------------------------- the plan (read-only)
def _known_refs(d: "AG.Decision", source: str) -> set:
    """The references a tool result or the user's own blocks hold: a target outside them is a guess."""
    # a vault note is reference data, never the live source: it can not back an action target
    blob = json.dumps([c.get("result") for c in d.tool_calls if c.get("result") is not None
                       and c.get("name") not in AG.REFERENCE_TOOLS], ensure_ascii=False)
    return {r["key"] for r in parse_refs(blob)} | {r["key"] for r in parse_refs(source or "")}


def _rev_of(v):
    if v is None or v == "":
        return None, True
    try:
        return int(v), True
    except (TypeError, ValueError):
        return None, False


def check_items(p, items: list[Item]) -> tuple[str, str]:
    """('ok', '') or ('invalid', why): every item is in MASTER LOGS (the revision too), the cache and the watcher are on, and
    a send's files are counted (item.files). Read-only: nothing is fetched, queued or written."""
    cache = p._tx_cache()
    if cache is None:
        return "invalid", "cache_off"
    for it in items:
        if it.tool == WATCH and not p.watcher.s["enabled"]:
            return "invalid", "watch_off"
        logged = TX.log_revs(p.cfg, it.ref)
        if not logged:
            return "invalid", "unknown_ref"
        rev = it.rev if it.rev is not None else max(logged)
        if rev not in logged:
            return "invalid", "no_rev"
        if it.tool == SEND:
            have = {r: v for r, v in cache.sheets(it.ref).items() if r in logged}.get(rev, {})
            ask = TX.TxAsk("en", it.ref, it.rev, KIND_MAP[it.kind], False, it.kind == "comment_sheet")
            _want, send = p._tx_want(ask, logged[rev], have)
            it.files = len(send)
    return "ok", ""


def make_plan(p, role, d: "AG.Decision", source: str = "") -> Plan:
    """The agent's tool calls as a Plan with its verdict. Pure reads."""
    calls = d.action_tools
    if not calls:
        return Plan("none")
    if any(c["name"] == "gatepass_request" for c in calls):
        return Plan("handoff", "gatepass")           # never executed here: the existing gate pass flow takes the message
    if not FR.is_privileged(role):
        return Plan("denied", "role")
    known, items, seen = _known_refs(d, source), [], set()
    for c in calls:
        inp = c.get("input") or {}
        keys = [r["key"] for r in parse_refs(str(inp.get("ref") or ""))]
        ref = TX.ref_of_key(keys[0]) if keys else None
        kind = str(inp.get("kind") or "").strip().lower()
        rev, ok = _rev_of(inp.get("rev"))
        if ref is None or not ok:
            return Plan("invalid", "bad_ref")
        if kind not in KIND_MAP:
            return Plan("invalid", "bad_kind")
        if keys[0] not in known:
            return Plan("invalid", "ref_unbacked")
        sig = (c["name"], ref, rev, kind)
        if sig not in seen:
            seen.add(sig)
            items.append(Item(c["name"], ref, rev, kind))
    if len(items) > MAX_ITEMS:
        return Plan("too_many", str(len(items)))
    ok_, why = check_items(p, items)
    if ok_ != "ok":
        return Plan("invalid", why)
    confirm = len(items) > 1 or any(i.files > 1 for i in items)
    return Plan("confirm" if confirm else "execute", items=items)


def action_match(tag: str, d: "AG.Decision", today_reply: str | None) -> str:
    """Did the agent's planned action match what the fixed rules did? (the step-3 cutover evidence; flags only)
       match           same family and the same reference(s) as the reply the rules sent
       family_match    same family, nothing in the rules' reply to compare the references with
       refs_differ     same family, other reference(s)
       family_differ   both acted, differently (send vs count, ...)
       agent_no_action the rules acted, the agent planned none
       agent_extra     the agent planned an action, the rules did not act
       both_none       neither acted;  na: a handler outside the agent's scope"""
    fams = AG.HANDLER_FAMILIES.get(tag)
    if fams is None:
        return "na"
    rules_act = bool(fams) and fams <= ACTION_FAMILIES
    agent_act = bool(d.action_tools)
    if not rules_act and not agent_act:
        return "both_none"
    if rules_act and not agent_act:
        return "agent_no_action"
    if agent_act and not rules_act:
        return "agent_extra"
    if d.family not in fams:
        return "family_differ"
    mine = set(d.refs())
    theirs = {r["key"] for r in parse_refs(today_reply or "")}
    if not theirs:
        return "family_match"
    return "match" if mine == theirs else "refs_differ"


# ---------------------------------------------------------------- the confirmations ("Send these 3? Reply YES")
class Confirms:
    """The multi-item sends the bot asked the user to confirm, per sender, in a small file outside Git. A short yes executes
    ONLY one of these, once: matched to the bot's own card by the whole normalised text (or its message id), consumed when
    used, expired after agent.actions_confirm_s. A damaged file is empty."""

    KEEP = 3

    def __init__(self, path, ttl_s: float = 600.0, clock=time.time, log=None):
        self.path, self.ttl, self.clock, self.log = Path(path), ttl_s, clock, log
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        now, out = self.clock(), {}
        for k, v in (d.items() if isinstance(d, dict) else []):
            keep = [e for e in (v if isinstance(v, list) else []) if isinstance(e, dict) and isinstance(e.get("items"), list)
                    and isinstance(e.get("ts"), (int, float)) and 0 <= now - e["ts"] <= self.ttl]
            if keep:
                out[k] = keep
        return out

    def recent(self, hkey: str, max_age_s: float) -> bool:
        """An unused confirmation card this young is stored for this sender."""
        with self._lock:
            es = self._load().get(hkey) or []
        return any(self.clock() - e.get("ts", 0) <= max_age_s for e in es)

    def put(self, hkey: str, lang: str, items: list[Item], card: str, mid: str = "") -> None:
        with self._lock:
            d = self._load()
            d[hkey] = (d.get(hkey, []) + [{"ts": self.clock(), "text": _norm(card), "mid": str(mid or ""), "lang": lang,
                                           "items": [i.as_dict() for i in items]}])[-self.KEEP:]
            FR.write_state(self.path, json.dumps(d), self.log)

    def peek(self, hkey: str, text: str, mid: str = "") -> bool:
        """Whether this exact bot message is a stored, unexpired confirmation card of this chat (nothing is consumed)."""
        want = _norm(text)
        with self._lock:
            es = self._load().get(hkey) or []
        return any((mid and e.get("mid") and mid == e["mid"]) or (want and want == e["text"]) for e in es)

    def take(self, hkey: str, text: str, mid: str = "", max_age_s: float | None = None) -> tuple[str, list[Item]] | None:
        """(lang, items) of the confirmation this exact bot message was, consumed; None for none."""
        want = _norm(text)
        with self._lock:
            d = self._load()
            for e in reversed(d.get(hkey) or []):
                if max_age_s is not None and self.clock() - e["ts"] > max_age_s:
                    continue
                if (mid and e.get("mid") and mid == e["mid"]) or (want and want == e["text"]):
                    d[hkey] = [x for x in d[hkey] if x is not e]
                    FR.write_state(self.path, json.dumps(d), self.log)
                    try:
                        return str(e["lang"]), [Item.from_dict(i) for i in e["items"]]
                    except (KeyError, TypeError, ValueError):
                        return None
        return None


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in str(text or ""))


def _norm(text: str) -> str:
    return " ".join(str(text or "").replace("*", " ").split())


def confirm_card(lang: str, items: list[Item], max_chars: int) -> str:
    """'Send these 3? Reply YES': one numbered line per item, in the house style."""
    from zevbot import housestyle as HS
    t, tx = CARD[lang], TX.TEXT[lang]
    lines = []
    for n, it in enumerate(items, 1):
        label = f"*{TX.key_of(it.ref)}*"
        rev = f" {t['rev']} {it.rev}" if it.rev is not None else f" ({t['latest']})"
        if it.tool == SEND:
            what = tx["kind_ask"].get(KIND_MAP.get(it.kind, ""), tx["kind_ask"][""])
            files = f" · {t['files'].format(n=it.files) if it.files > 1 else t['file']}" if it.files else ""
            lines.append(f"{n}. {label}{rev} · {what}{files}")
        else:
            lines.append(f"{n}. {label}{rev} · {t['pages'] if it.tool == PAGES else t['watch']}")
    if len(items) == 1 and items[0].files > 1:         # one item that is several files: count the files, never "these 1"
        head = t["head_files"].format(n=items[0].files)
    else:
        head = t["head"].format(n=len(items))
    return HS.card("\U0001F4CE", head, (), lines, t["foot"], max_chars)


# ---------------------------------------------------------------- the pilot side
class Actions:
    """Plans, gates and executes the agent's action tools for one pilot (see the module doc)."""

    def __init__(self, pilot, cfg: dict, folder: Path | None, agent: "AG.Agent | None" = None, pace: "AG.Pace | None" = None,
                 clock=time.time, log=None):
        self.p, self.cfg, self.clock = pilot, cfg, clock
        self.s = AG.settings(cfg)
        self.mode = self.s["actions"]
        self.log = log or (lambda m: None)
        a = dict(cfg.get("agent") or {})
        a["timeout_s"] = self.s["actions_timeout_s"]               # a live turn is waited for: shorter than a shadow one
        self.agent = agent or AG.Agent({**cfg, "agent": a}, clock=clock, log=self.log,
                                       work_dir=(Path(folder) / "private" / "run") if folder else None)
        self.logs = AG.ShadowLog(folder, clock, self.s["log_max_bytes"]) if folder else None
        self.pace = pace or AG.Pace(self.s)
        self.confirms = Confirms(pilot.state.path.parent / "agent_confirms.json", self.s["actions_confirm_s"], clock, self.log)
        self._stamps: dict[str, collections.deque] = {}
        self._stash: dict[int, dict] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_pilot(cls, pilot, shadow: "AG.Shadow | None" = None):
        s = AG.settings(pilot.cfg)
        if s["actions"] == "off":
            return None
        folder = AG.agent_dir(pilot.cfg)
        if s["actions"] == "shadow" and shadow is None:
            pilot.log("agent: actions=shadow needs agent.shadow=true; it stays off")
            return None
        return cls(pilot, pilot.cfg, folder, pace=shadow.pace if shadow is not None else None,
                   clock=getattr(pilot, "clock", time.time), log=pilot.log)

    # ---------------------------------------------------------------- gates
    def _killed(self) -> bool:
        from zevbot.outbox import kill_switch_active
        try:
            return bool(kill_switch_active(getattr(self.p, "stop_file", None)))
        except Exception:
            return True                                   # cannot tell: stay quiet

    def _cap_left(self, hkey: str, take: bool = False) -> bool:
        """The per-sender cap (agent.actions_per_sender_hour): peek, or take a slot."""
        now = self.clock()
        with self._lock:
            q = self._stamps.setdefault(hkey, collections.deque(maxlen=500))
            while q and now - q[0] > 3600:
                q.popleft()
            if len(q) >= self.s["actions_per_sender_hour"]:
                return False
            if take:
                q.append(now)
            return True

    def listed(self, role) -> bool:
        r = R.normalize_role(role)
        return r in self.s["actions_roles"] and R.has_dc_rights(r)

    def eligible(self, sender: str, role, events: list[dict]) -> bool:
        if self.mode != "live" or not self.listed(role):
            return False
        if not events or any(e["kind"] != "text" or not (e["text"] or "").strip() for e in events):
            return False                                   # text only: media, voice transcripts handled before are text
        return not self.p._pass_waiting(sender, role)      # an open gate pass / approval owns the words

    def prefilter(self, role, text: str) -> str:
        """Why the agent is NOT asked about this text ('' = ask), from cheap deterministic checks only (no model, no I/O):
        a gate pass / approval message belongs to the gate pass flow, a greeting / thanks / meta question is plain chat."""
        t = " ".join(str(text or "").split())
        if RT.Router._gatepass_like(t):
            return "gatepass_words"
        try:
            r = self.p.router.rule(t, "", role, submittals=True)
        except Exception:
            r = None
        if r is not None and r.intent in (RT.GATEPASS, RT.APPROVAL_COMMAND):
            return "gatepass_flow"
        if r is not None and r.intent == RT.CHAT and r.rule in ("greeting", "meta_question", "empty", "closeout_command"):
            return "plain_chat"
        return ""

    # ---------------------------------------------------------------- live
    def answer(self, jid: int, sender: str, role, events: list[dict], origin_ts: float) -> set:
        """The event ids the agent took (answered with its action or a confirmation card); set() = the fixed rules go on."""
        try:
            if self.mode != "live" or not self.listed(role) or self._killed():
                return set()
            if self._quoted_yes(sender, role, events, origin_ts):     # a swipe-reply YES to OUR card, whatever else waits
                return {e["eid"] for e in events}
            if not self.eligible(sender, role, events):
                return set()
            return self._answer(jid, sender, role, events, origin_ts)
        except Exception as ex:                            # type only, never content; the fixed rules answer
            self.log(f"agent: live action failed {type(ex).__name__}")
            return set()

    def _answer(self, jid, sender, role, events, origin_ts) -> set:
        p = self.p
        hkey = p.state.hid(sender)
        eids = {e["eid"] for e in events}
        text = "\n".join(str(e["text"]).strip() for e in events)
        if len(events) == 1 and TX.is_yes(text):          # a bare yes never runs the agent; "YES 3" is an approval's, never ours
            return eids if (not _has_digit(text) and self._yes(sender, role, events[0], hkey, origin_ts)) else set()
        if self.prefilter(role, text):
            return set()                                   # gate pass words, an approval attempt, a greeting: not for the agent
        if self.s["actions_exact_first"]:
            ask = TX.parse(text)
            if ask is not None and not ask.loose and ask.ref[1] is not None:
                return set()                               # a strict, complete command: the fixed rules, instantly
        mid = p.state.hid(f"{sender}|{events[0]['message_id']}")[:16]
        base = {"mid": mid, "sender": sender, "role": role, "events": events}
        if not self._cap_left(hkey):
            self._keep(jid, base, AG.Decision(status="skipped"), None, "sender_cap")
            return set()
        if not self.pace.busy.acquire(blocking=False):
            return set()                                   # one turn at a time: a busy turn skips, never queues
        try:
            if not self.pace.allowed():
                self._keep(jid, base, AG.Decision(status="skipped"), None, "pace")
                return set()
            now = self.clock()
            ctx = AG.context_from_pilot(p, sender, role, events, now)
            ctx.live = True
            t0 = time.monotonic()
            d = self.agent.run(ctx, sender_key=p.state.hid("agent|" + sender)[:32])
            self.pace.note(d, self.log)
        finally:
            self.pace.busy.release()
        base.update(ctx=ctx, t_agent=round(time.monotonic() - t0, 2), first_ts=min(float(e.get("ts") or now) for e in events))
        if d.status != "ok":
            self._keep(jid, base, d, None, "agent_" + d.status)
            return set()
        plan = make_plan(p, role, d, ctx.source_text())
        if plan.verdict in ("execute", "confirm") and RT.Router._gatepass_like(text):
            plan = Plan("handoff", "gatepass_words")        # never execute a plan for text with gate pass words
        if plan.verdict in ("none", "handoff", "invalid", "too_many") or self._killed():
            self._keep(jid, base, d, plan, plan.verdict if not self._killed() else "killed")
            return set()
        if plan.verdict != "denied" and not self._cap_left(hkey, take=True):
            self._keep(jid, base, d, plan, "sender_cap")
            return set()
        t1 = time.monotonic()
        lang = ctx.lang
        key = "agent:" + mid
        outcome = "error"
        try:                                                # from here on the message is the agent's, whatever happens
            if plan.verdict == "denied":                    # a listed role without the privilege: the fixed refusal card
                p._refuse_once(sender, hkey, TX.refused_text(lang), key, origin_ts)
                outcome = "refused_role"
            elif plan.verdict == "confirm":
                card = confirm_card(lang, plan.items, min(p.outbox.max_chars, 3000))
                p._style_check("transmittal", card)
                self.confirms.put(hkey, lang, plan.items, card)
                p._send_text(sender, card, key, origin_ts, "transmittal")
                outcome = "confirm_asked"
            else:
                outcome = "executed"
                self._run_items(sender, role, plan.items, lang, key, origin_ts)
        except Exception as ex:                             # never a path or data; the fixed rules must not answer again
            self.log(f"agent: live action error {type(ex).__name__}")
        base["t_act"] = round(time.monotonic() - t1, 2)
        self._keep(jid, base, d, plan, outcome, executed=True)
        return eids

    # ---------------------------------------------------------------- YES to a confirmation
    def quoted_confirm_live(self, sender: str, message_id: str, text: str, role) -> bool:
        """Intake's question: is this a short yes (no digit) that swipe-replies to one of OUR stored, unexpired confirmation
        cards, from a listed sender? Then the approvals engine must not see it. Non-consuming; an unquoted yes is never ours
        here (it still goes to approvals when one is pending)."""
        if self.mode != "live" or not self.listed(role) or _has_digit(text) or not TX.is_yes(text or ""):
            return False
        quote = self.p._quote_of(sender, message_id)
        if quote is None or not quote["is_from_me"]:
            return False
        return self.confirms.peek(self.p.state.hid(sender), quote["text"], str(quote.get("id") or ""))

    def _take_confirm(self, sender: str, event: dict, hkey: str, quoted_only: bool = False):
        """(lang, items) of OUR confirmation card this yes answers, consumed; None for none. The card is found as the message
        a swipe-reply quotes, or (not quoted_only) as the bot's last message when it is under five minutes old."""
        p = self.p
        quote = p._quote_of(sender, event["message_id"])
        if quote is not None:
            if not quote["is_from_me"]:
                return None
            msg, mid, age = quote["text"], str(quote.get("id") or ""), None
        else:
            if quoted_only:
                return None
            last = QU.last_from_me(p.messages_db, sender, self.clock(), 300)
            if last is None:
                return None
            msg, mid, age = last["text"], str(last.get("id") or ""), 300
        return self.confirms.take(hkey, msg, mid, age)

    def _quoted_yes(self, sender: str, role, events: list[dict], origin_ts: float) -> bool:
        """A swipe-reply YES to our confirmation card is ours even while a gate pass or approval waits: it is taken here and
        never forwarded to those flows."""
        if len(events) != 1 or events[0]["kind"] != "text":
            return False
        text = (events[0]["text"] or "").strip()
        if not text or not TX.is_yes(text) or _has_digit(text):
            return False
        return self._yes(sender, role, events[0], self.p.state.hid(sender), origin_ts, quoted_only=True)

    def _yes(self, sender: str, role, event: dict, hkey: str, origin_ts: float, quoted_only: bool = False) -> bool:
        """A short yes that answers one of OUR "Send these N?" cards: run its items once. -> whether it was ours. A yes with
        a digit ("YES 3", an approval) is never ours."""
        p = self.p
        if _has_digit(event["text"] or ""):
            return False
        got = self._take_confirm(sender, event, hkey, quoted_only)
        if got is None:
            return False
        lang, items = got
        key = "agentyes:" + p.state.hid(f"{sender}|{event['message_id']}")[:16]
        self.log("agent: confirmation answered yes")
        try:
            if not FR.is_privileged(role):                  # the role changed since the card
                p._refuse_once(sender, hkey, TX.refused_text(lang), key, origin_ts)
            elif check_items(p, items)[0] != "ok" or self._killed():
                p._send_text(sender, TX.failed_text(lang), key + ":x", origin_ts, "transmittal")
            else:
                self._run_items(sender, role, items, lang, key, origin_ts)
        except Exception as ex:
            self.log(f"agent: confirmed action error {type(ex).__name__}")
        self._stash_yes(event, sender, role, len(items))
        return True

    def _stash_yes(self, event, sender, role, n) -> None:
        if self.logs is None:
            return
        try:
            self.logs.record(self.p.state.hid(f"{sender}|{event['message_id']}")[:16], R.normalize_role(role), "", "agent_act",
                             AG.Decision(), "na", "confirmed", "", None,
                             {"mode": "live", "gate": "confirmed", "executed": True, "outcome": "confirmed_yes",
                              "plan": [], "n_items": n})
        except Exception:
            pass

    # ---------------------------------------------------------------- executing items (the fixed rules' own paths)
    def _run_items(self, sender: str, role, items: list[Item], lang: str, key: str, origin_ts: float) -> None:
        p, hkey = self.p, self.p.state.hid(sender)
        cache = p._tx_cache()
        for n, it in enumerate(items):
            k = key if len(items) == 1 else f"{key}:{n}"
            try:
                if it.tool == SEND:
                    ask = TX.TxAsk(lang, it.ref, it.rev, KIND_MAP[it.kind], False, it.kind == "comment_sheet")
                    p._serve_transmittal(sender, ask, cache, k, origin_ts, on_demand=False)
                elif it.tool == PAGES:
                    ask = PC.PageAsk(lang, tuple(it.ref), it.rev, TX.FULL, False, True)
                    p._serve_page_count(sender, hkey, ask, cache, k, origin_ts)
                else:
                    self._watch(sender, hkey, it, lang, k, origin_ts)
            except Exception as ex:                        # never a path or data in the log
                self.log(f"agent: action error {type(ex).__name__}")
                p._send_text(sender, TX.failed_text(lang), k + ":x", origin_ts, "transmittal")

    def _watch(self, sender: str, hkey: str, it: Item, lang: str, key: str, origin_ts: float) -> None:
        p, w = self.p, self.p.watcher
        ask = FW.WatchAsk("add", lang, spec=(it.ref[0], it.ref[1], it.ref[2]), rev=it.rev, kind=WATCH_KIND.get(it.kind, ""),
                          strong=True, named=True, watchword=True)
        msg = w._register(sender, hkey, ask, None)
        if msg is None:
            msg = FW.note_text(lang, "h_which", "n_which", "f_which", icon=TX.ICON_SEARCH)
        p._style_check("transmittal", msg)
        p._send_text(sender, msg, key, origin_ts, "transmittal")
        if msg.startswith(f"{FW.ICON_WATCH} *{FW.TEXT[lang]['h_watching']}*"):
            w._after_register(hkey)

    # ---------------------------------------------------------------- records (metadata only)
    def _keep(self, jid: int, base: dict, d: "AG.Decision", plan: Plan | None, outcome: str, executed: bool = False) -> None:
        with self._lock:
            self._stash[jid] = {**base, "d": d, "plan": plan, "outcome": outcome, "executed": executed}
            for k in list(self._stash)[:-20]:              # a job that never finishes does not pile up
                self._stash.pop(k, None)

    def after_job(self, job: dict, result) -> bool:
        """Called by the pilot when the job's normal path is finished: writes the row of this job's agent turn. -> whether the
        job had one (the shadow hook then skips it: one agent turn per message)."""
        with self._lock:
            rec = self._stash.pop(job["jid"], None)
        if rec is None:
            return False
        if self.logs is None:
            return True
        try:
            d, plan, tag = rec["d"], rec["plan"], AG.outcome_tag(result)
            ctx = rec.get("ctx")
            today_reply, agree, cat = None, "na", f"{rec['outcome']}"
            if rec["executed"]:
                match = "executed"
            else:                                          # the fixed rules answered: compare the plan with what they did
                today_reply = AG.today_reply_of(self.p, rec["sender"], rec.get("first_ts") or self.clock())
                agree, cat = AG.compare(tag, d, AG.today_outcome(today_reply))
                match = action_match(tag, d, today_reply)
            extra = {"mode": "live", "gate": rec["outcome"], "executed": bool(rec["executed"]),
                     "outcome": rec["outcome"], "action_match": match, "plan": plan.meta() if plan else [],
                     "plan_verdict": plan.verdict if plan else "", "plan_reason": plan.reason if plan else "",
                     "t_agent_s": rec.get("t_agent"), "t_act_s": rec.get("t_act")}
            private = AG.private_entry(ctx, d, tag, today_reply) if ctx is not None and d.status == "ok" else None
            self.logs.record(rec["mid"], R.normalize_role(rec["role"]), getattr(ctx, "lang", ""), tag, d, agree, cat,
                             AG.today_outcome(today_reply), private, extra)
        except Exception as ex:
            self.log(f"agent: live record failed {type(ex).__name__}")
        return True

    # ---------------------------------------------------------------- shadow (plan through the gates, never run)
    def shadow_row(self, sender: str, role, d: "AG.Decision", lang: str, tag: str, today_reply: str | None,
                   source: str = "") -> dict:
        """The step-2 fields of a shadow row: the verdict the gates give this plan and whether it matched what the fixed
        rules did. Nothing is executed, sent or written."""
        try:
            hkey = self.p.state.hid(sender)
            if d.status != "ok":
                gate, plan = "agent_" + d.status, None
            elif not self.listed(role):
                gate, plan = "role_not_listed", None
            else:
                plan = make_plan(self.p, role, d, source)
                gate = plan.verdict
                if gate in ("execute", "confirm") and not self._cap_left(hkey, take=True):
                    gate = "sender_cap"
            return {"mode": "shadow", "gate": gate, "plan": plan.meta() if plan else [],
                    "plan_verdict": plan.verdict if plan else "", "plan_reason": plan.reason if plan else "",
                    "action_match": action_match(tag, d, today_reply) if d.status == "ok" else "na", "executed": False}
        except Exception:
            return {"mode": "shadow", "gate": "error", "executed": False}
