"""DC lookup: role gate, query routing, MASTER LOGS + Gmail merge, structured result + display text.

Rules (ported from the previous bot):
  * only role "admin" may use DC lookups; the role comes from trusted config, never from text
  * per ref and rev, the Gmail value wins over MASTER LOGS only when both describe the same event
    (effective dates within 7 days, or the log field empty); a bigger gap is a different event
  * the cutoff rule (cutoff.py) turns every Gmail timestamp into the date the log should show
  * a real disagreement is always logged silently (discrepancy store); only the update mode
    ("any update on X", admin only like every DC answer) shows one short mismatch line
  * a stale (> 48 h) or missing Gmail index means MASTER LOGS only, no discrepancies, and one line
    in the answer saying so
  * dc_timeline: per revision, the dated events from both sources (same rules); single-item answers
    carry `facts` (short plain sentences) so a specific question needs no second call
  * 'it' / 'that one' / 'the same' (or an empty query) means the last single item shown to that sender
"""
from __future__ import annotations

import datetime as _dt
import re
import sqlite3
import threading
import time
from pathlib import Path

from zevbot import housestyle as HS
from zevbot import names
from zevbot import profile as P
from zevbot.config import REPO, SESSIONS, resolve_repo_path
from zevbot.dc import display as D
from zevbot.dc.codes import status_code
from zevbot.dc import guard as G
from zevbot.dc import timeline as T
from zevbot.dc.brainstore import BrainStore, brain_dir
from zevbot.dc.timeline import (SAME_EVENT_DAYS, _date, _email_date, _is_later, _prefer_row,  # noqa: F401
                               _text_code_ok, relabel_map)
from zevbot.dc.cutoff import DUBAI, effective_log_date, to_dubai
from zevbot.dc.gmail import GmailIndex
from zevbot.dc.masterlogs import MasterLogs
from zevbot.dc import answers as A
from zevbot.dc import numbers as N
from zevbot.dc.arabic import unknown_words as arabic_unknown_words
from zevbot.dc.arabic_text import translate as to_arabic
from zevbot.dc.refs import (TYPE_ALIASES, broken_refs, build_families, is_range, mail_belongs, normalize_query_refs,
                           number_spellings, parse_refs, resolve_logged)
from zevbot.dc.topic import (FileTopicMemory, MorePages, TitleIndex, TopicMemory, arabic_topic_query, content_tokens,
                            content_words, has_word, is_followup, sing)

ADMIN = "admin"
MAX_QUERY = 300
DEFAULT_DISCREPANCIES = names.pick(REPO.parent, "state") / "dc" / "discrepancies.sqlite"

_WRITE_RE = re.compile(r"\b(mark|update|change|set|edit|modify|delete|remove|add|enter|record|close)\b.{0,60}"
                       r"(\bmaster\s*logs?\b|\bregister\b|\bas\s+(approved|closed|rejected|returned|under\s+review|"
                       r"[abcd])\b)", re.I)
_REV_IN_TEXT = re.compile(r"\brev(?:ision)?\.?\s*0*(\d{1,3})\b", re.I)
_TYPE_WORDS = [(r"shop\s*drawings?|\bsd\b", "SD"), (r"\bmaterials?\b|\bmat\b|\bmt\b", "MAT"),
               (r"pre-?qual|\bprq\b|\bpq\b", "PRQ"), (r"method\s+statements?|\bms\b", "MS"), (r"\brfis?\b", "RFI"),
               (r"\bncrs?\b", "NCR"), (r"\bsors?\b", "SOR"), (r"\bwirs?\b|inspection\s+requests?", "WIR"),
               (r"\bmirs?\b", "MIR"), (r"\btec\b|technical\s+submittals?", "TEC"), (r"\bwfis?\b", "WFI"),
               (r"\bsamples?\b|\bsam\b", "SAM")]
# status words -> the codes they mean (director wording: "approved" = Code A + B, "rejected" = Code C + D)
_STATUS_WORDS = [(r"under\s+review|\bpending\b|awaiting|not\s+yet\s+approved", ("UR",)),
                 (r"approved\s+(as\s+noted|with\s+comments?)", ("B",)),
                 (r"revise|resubmit", ("C",)), (r"not\s+approved", ("D",)), (r"\brejected\b|\brejections?\b", ("C", "D")),
                 (r"(?<!not )\bapproved\b", ("A", "B")), (r"withdrawn", ("W",)), (r"\bon\s+hold\b", ("HOLD",))]
_CODE_WORD = re.compile(r"\bcodes?\s*\(?\s*([abcd])(?:\s*(?:,|/|&|and|or)\s*([abcd]))?\b", re.I)
# "landscape shop drawings under review": a discipline word filters on the reference's discipline code
_DISC_WORDS = [(r"\blandscap\w*", "LAN"), (r"\bmep\b", "MEP"), (r"\bcivil\b", "CIV"), (r"\barchitect\w*", "ARC"),
               (r"\bstructur\w*", "STR"), (r"\belectrical\b", "ELE"), (r"\bmechanical\b", "MEC"),
               (r"\bplumbing\b", "PLU"), (r"\binfrastructure\b", "INF")]
_COUNT_RE = re.compile(r"\bhow\s+many\b|\bnumber\s+of\b|\bcount\b|\btotal\b|\bwhich\b|\blist\b|\bshow\b|"
                       r"\bstill\b|\bso\s+far\b|\u0643\u0645", re.I)   # with a filter, and only words NO title holds
_HOW_MANY = re.compile(r"\bhow\s+many\b|\bnumber\s+of\b|\bcount\b|كم", re.I)
_SUBMITTALS_WORD = re.compile(r"\bsubmittals?\b|\bsubmissions?\b", re.I)
SUBMITTAL_TYPES = P.get_strs("doctypes.submittal")
# #8 what the register does not hold: cost, programme, manpower, other projects. STRONG words are out of scope unless a
# register title holds the word itself; WEAK words ("payment certificate", "programme submittal", "completion
# certificate", "labour camp") also need no register noun in the question. Arabic on whole words ("عمال" is not "أعمال").
_OUT_STRONG = re.compile(r"\b(?:costs?|costing|price[sd]?|prices|pricing|budgets?|aed|dirhams?|invoices?|invoiced|"
                         r"manpower|man\s*power|headcount|(?:staff|people|workers?|labou?r)\s+on\s+site)\b", re.I)
_OUT_WEAK = re.compile(r"\b(?:payments?|programme|completion\s+date|handover\s+date|finish\s+date|workers?|labou?r)\b",
                       re.I)
_AR = "\u0600-\u06FF"
_OUT_AR_STRONG = re.compile(f"(?<![{_AR}])(?:ال)?(?:تكلفة|كلفة|سعر|أسعار|ميزانية)(?![{_AR}])")
_OUT_AR_WEAK = re.compile(f"(?<![{_AR}])(?:ال)?(?:عمال|عمالة)(?![{_AR}])|البرنامج الزمني")
_REGISTER_NOUN = re.compile(r"\b(?:submittals?|submissions?|shop\s*drawings?|drawings?|materials?|samples?|rfis?|"
                            r"inspections?|method\s+statements?|certificates?|documents?|approved|rejected|submitted|"
                            r"returned|rev(?:ision)?s?|codes?\s+[abcd])\b|\bunder\s+review\b", re.I)
_NAMED_PROJECT = re.compile(r"\b(?:on|for|in|at)\s+(?:the\s+)?((?:[A-Z][\w'-]*\s+){1,3})[Pp]roject\b")
_OUR_PROJECT = re.compile("|".join([*map(re.escape, P.get_strs("project.own_project_words")), "this", "our", "the", "same", "whole"]), re.I)
OUT_OF_SCOPE = HS.card("🗂️", "Outside the register",
                       [(HS.ICON_NOTE, "Note", P.get_str("replies.out_of_scope_note_en"))],
                       footer="I don't have cost, programme or manpower data.")
_STATUS_WORDS.append((r"\bresponded\b", ("R",)))  # RFIs only
# "any update on X", "latest status of X", "what is the status of X", "any news on X": update mode
_UPDATE_RE = re.compile(
    r"\b(?:any|got)\s+(?:updates?|news)(?:\s+(?:on|for|about|regarding|re))?\b"
    r"|\b(?:latest|last|current|recent)\s+(?:status|updates?|news)(?:\s+(?:of|on|for|about|regarding))?\b"
    r"|\bwhat(?:['\u2019]?s|\s+is)\s+the\s+(?:latest\s+|current\s+)?status(?:\s+(?:of|on|for))?\b"
    r"|\b(?:updates?|news)\s+(?:on|for|about|regarding)\b"
    r"|\banything\s+new(?:\s+(?:on|for|about))?\b", re.I)
_CLOSED_RE = re.compile(r"\bclosed\b|مغلق")
_NOT_CLOSED_RE = re.compile(r"(?:\bnot|n['\u2019]t|\bnever|\bto\s+be)\s+(?:(?:yet|been|being|all|fully|officially)\s+){0,3}closed\b"
                            r"|(?:غير|لم|ليست?|لا)\s+(?:(?:تزال|يتم|تكن)\s+)?(?:ال)?(?:مغلق|تغلق|يغلق)")


def closed_asked(*texts) -> str:
    """"yes" / "no" (the not-closed ones) / "": how many of which the question asks for."""
    if any(_NOT_CLOSED_RE.search(t or "") for t in texts):
        return "no"
    return "yes" if any(_CLOSED_RE.search(t or "") for t in texts) else ""
_OPEN_RE = re.compile(r"\bopen\b|outstanding|not\s+(yet\s+)?returned|still\s+with", re.I)
# a question about one item's specific fact: with several matches, ask which one instead of listing
_SPECIFIC_RE = re.compile(r"\bwhen\b|\b(which|what)\s+(date|day|rev(ision)?)\b|\bwho\b|\bhow\s+long\b", re.I)
EMAIL_DIRECTIONS = ("submission", "return", "withdrawal")
MAX_TIMELINE_REVS = 6
MORE_TTL_S = 1800                 # a MORE answers the topic list shown in the last 30 minutes
_NOT_TOPIC = frozenset("status update updates any the for and what where how many which show list items item "
                       "submittal submittals shop drawing drawings material materials approved".split())


def is_write_request(text: str) -> bool:
    return bool(_WRITE_RE.search(text or ""))


def is_update_request(text: str) -> bool:
    return bool(_UPDATE_RE.search(text or ""))


def strip_update(text: str) -> str:
    """The query without its update phrase ('any news on paver' -> 'paver')."""
    return " ".join(_UPDATE_RE.sub(" ", text or "").split()).strip(" ?!.,:;")


def query_filters(text: str) -> dict:
    """ref_type, status (truthy when a status word is present), statuses (the codes it means), open_only, discipline,
    submittals (the word "submittals": submittal types only, never inspection requests)."""
    t = (text or "").lower()
    m = _CODE_WORD.search(t)
    if m:
        codes = tuple(sorted({x.upper() for x in m.groups() if x}))
    else:
        codes = next((c for rx, c in _STATUS_WORDS if re.search(rx, t)), ())
    return {"ref_type": next((c for rx, c in _TYPE_WORDS if re.search(rx, t)), None),
            "status": "".join(codes) or None, "statuses": frozenset(codes),
            "open_only": bool(_OPEN_RE.search(t)),
            "closed": closed_asked(t),                  # not a filter: "how many are closed" heads with that number
            "discipline": next((c for rx, c in _DISC_WORDS if re.search(rx, t)), None),
            "submittals": bool(_SUBMITTALS_WORD.search(t)),
            # "awaiting (a decision)": UR, or a submission with no status yet ("Awaiting decision"). "pending" / "under
            # review" / "not yet approved" stay Code UR only (main's rule; one definition with D-B's pending list later)
            "pending": bool(re.search(r"\bawaiting\b", t))}


def out_of_scope(text: str, matched: bool = False) -> bool:
    """A question about something the document register does not hold (#8). matched: the whole question finds
    register titles (then it is a register question: "labour camp layout", "cost plan"); one shared word is not enough
    ("workers on site": some NCR title says "workers")."""
    t = text or ""
    if matched:
        return False
    if _OUT_STRONG.search(t):
        return True
    if not _REGISTER_NOUN.search(t) and _OUT_WEAK.search(t):
        return True
    if _OUT_AR_STRONG.search(t):
        return True
    if _OUT_AR_WEAK.search(t) and not _REGISTER_NOUN.search(t):
        return True
    m = _NAMED_PROJECT.search(t)                    # "on the Al Mamsha project": a named other project
    return bool(m) and not any(_OUR_PROJECT.fullmatch(w) or _OUR_PROJECT.search(w) for w in m.group(1).split())


class DiscrepancyLog:
    """Silent store of email-vs-log disagreements. Failures never reach the answer."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()

    def log(self, key, rev, field, gmail_value, log_value, event, now_iso) -> None:
        self.log_many([(key, rev, field, gmail_value, log_value, event, now_iso)])

    def log_many(self, rows) -> None:
        """Every row over ONE connection and ONE commit (a list answer found a disagreement on dozens of items: a
        connection and a disk sync each was half a second, QA-10)."""
        rows = list(rows)
        if not self.path or not rows:
            return
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                con = sqlite3.connect(self.path, timeout=2)
                try:
                    with con:
                        con.execute("create table if not exists discrepancies(id integer primary key, ref text, "
                                    "rev text, field text, gmail_value text, log_value text, gmail_message_id text, "
                                    "gmail_thread_id text, gmail_date text, logged_at text, "
                                    "unique(ref, rev, field, gmail_value, log_value))")
                        con.executemany("insert or ignore into discrepancies(ref, rev, field, gmail_value, log_value, "
                                        "gmail_message_id, gmail_thread_id, gmail_date, logged_at) "
                                        "values (?,?,?,?,?,?,?,?,?)",
                                        [(key, str(rev), field, str(gmail_value), str(log_value or ""),
                                          event.get("message_id"), event.get("thread_id"), event.get("date"), now_iso)
                                         for key, rev, field, gmail_value, log_value, event, now_iso in rows])
                finally:
                    con.close()
        except (sqlite3.Error, OSError):
            pass


class DCService:
    def __init__(self, cfg: dict, clock=time.time, memory: TopicMemory | None = None, tmp_dir=None,
                 state_dir=None):
        """state_dir (default .sessions, gitignored) holds the parsed-index cache and the topic memory."""
        paths = cfg.get("paths") or {}
        dc = cfg.get("dc") or {}
        res = lambda p: resolve_repo_path(p) if p else None  # noqa: E731
        state = Path(state_dir) if state_dir else SESSIONS
        self.clock = clock
        self.master = MasterLogs(res(paths.get("master_logs")), dc.get("check_seconds", 600), clock, tmp_dir,
                                 cache_path=state / "dc_index.json")
        self.gmail = GmailIndex(res(paths.get("gmail_index")), dc.get("gmail_max_age_hours", 48), clock)
        self.discrepancies = DiscrepancyLog(res(paths.get("dc_discrepancies")) or DEFAULT_DISCREPANCIES)
        self.memory = memory or FileTopicMemory(state / "dc_topic.json",
                                                float(dc.get("followup_ttl_minutes", 30)) * 60, clock)
        self.consultant = str(dc.get("consultant_name") or D.DEFAULT_CONSULTANT)[:30]
        self.synonyms = dc.get("synonyms") or {}
        self.last_display_en = None  # the English display of the last Arabic answer (tests, bench)
        self.arabic_extra = dc.get("arabic_topics") or {}  # owner entries on top of the profile's arabic_topics.json
        self.age_hours = float(dc.get("data_age_hours", A.DEFAULT_AGE_HOURS))  # older data gets one age line
        self._index = (None, None)
        self.brain = BrainStore(brain_dir(cfg), clock)
        # sender -> the topic list's next page. A file in the state dir: the lookup server is started anew for each
        # message, so a page kept in memory would be gone before the MORE arrives (tests that pass an in-memory topic
        # memory and no state dir keep it in memory)
        self._more = MorePages(state / "dc_more.json" if (state_dir or memory is None) else None, MORE_TTL_S, clock)

    # ---------------- public ----------------
    def _arabic(self, res: dict, lang: str) -> dict:
        """An Arabic question gets the Arabic display (the model relays `display` as written, so the reply is Arabic);
        the English text stays in `last_display_en` (not in the result)."""
        self.last_display_en = None
        if lang == "ar" and res.get("display") and res.get("tool") == "dc_lookup":
            self.last_display_en = res["display"]   # for tests and the bench; never part of the result the model reads
            res["display"] = to_arabic(res["display"])
            res["lang"] = "ar"
        return res

    def _flush_disc(self, ctx: dict) -> None:
        held, ctx["disc_buffer"] = ctx.get("disc_buffer") or [], None
        self.discrepancies.log_many(held)

    def lookup(self, query, role, sender: str = "default") -> dict:
        q, ctx = self._start(query, role, "dc_lookup")
        if "status" in ctx:
            return self._arabic(ctx, A.text_lang(str(query or "")))
        ctx["disc_buffer"] = []
        try:
            return self._lookup(q, query, sender, ctx)
        finally:
            self._flush_disc(ctx)

    def _lookup(self, q: str, query, sender: str, ctx: dict) -> dict:
        mode = "update" if is_update_request(q) else "plain"
        if mode == "update":
            q = strip_update(q)
        else:
            ctx["kind"] = A.yes_no_kind(ctx["raw"])  # a yes/no status question gets a verdict line first
            ctx["negated"] = A.is_negated(ctx["raw"])  # ... or, negated, the plain fact (no Yes / No)
        if not parse_refs(q) and self._out_of_scope_q(ctx, q):
            return self._arabic(self._out_of_scope(ctx), ctx.get("lang", "en"))
        res = self._route(q, sender, ctx, allow_recall=True, mode=mode)
        res = self._guarded(res, q, sender, ctx, mode)
        return self._arabic(self._finish(res, ctx), ctx.get("lang", "en"))

    def _out_of_scope_q(self, ctx: dict, q: str) -> bool:
        """#8 on the question as typed and as read (the Arabic reading); a word some register title holds stays."""
        raw = ctx.get("raw") or q
        if not (out_of_scope(raw) or (raw != q and out_of_scope(q))):
            return False
        matched = bool(self._title_index(ctx["rows"]).match(q)[0])
        return not matched

    def _out_of_scope(self, ctx: dict) -> dict:
        from zevbot.dc.arabic import OUT_OF_SCOPE_AR       # lane D-C's Arabic wording of the same line
        text = OUT_OF_SCOPE_AR if ctx.get("lang") == "ar" else OUT_OF_SCOPE
        return self._result("out_of_scope", text, ctx=ctx, need=None)

    # ---------------- the answer guard ----------------
    def _guarded(self, res: dict, q: str, sender: str, ctx: dict, mode: str) -> dict:
        """zevbot/dc/guard.py: check the answer's claims against the resolver; rebuild a failing answer, else send the
        safe minimum (the latest MASTER LOGS row as it is) and log the case. A contradiction never leaves."""
        if res.get("tool") != "dc_lookup" or res.get("status") not in ("found", "multiple"):
            return res
        try:
            v = self._violations(res, q, ctx)
            if not v:
                self._remember_answer(sender, q, res, ctx)
                return res
            for k in ("resolved", "resolved_quiet", "emails"):
                ctx.pop(k, None)                       # rebuild from the resolver, nothing cached
            again = self._route(q, sender, ctx, allow_recall=True, mode=mode)
            if again.get("status") in ("found", "multiple") and not self._violations(again, q, ctx):
                self.brain.guard_case(sender, q, v, "rebuilt")
                self._remember_answer(sender, q, again, ctx)
                return again
            bad = {x.get("key") for x in self._violations(again, q, ctx) or v} - {None}
            safe = self._safe_minimum(again if again.get("status") == res.get("status") else res, ctx, bad)
            safe = self._ref_notes(safe, ctx)
            self.brain.guard_case(sender, q, v, "safe_minimum")
            self._remember_answer(sender, q, safe, ctx)      # every answer sent can be corrected
            return safe
        except Exception as e:                          # the guard never blocks an answer by crashing
            self.brain.guard_case(sender, q, [{"rule": "guard_error", "error": type(e).__name__}], "passed")
            return res

    def _ref_keys(self, ctx: dict) -> dict[str, str]:
        if "ref_keys" not in ctx:
            m = {}
            for r in ctx["rows"]:
                m.setdefault(r["ref"], r["ref_key"])
                m.setdefault(r["ref_key"], r["ref_key"])
            ctx["ref_keys"] = m
        return ctx["ref_keys"]

    def _violations(self, res: dict, q: str, ctx: dict) -> list[dict]:
        refs = self._ref_keys(ctx)
        keys = {refs.get(m.get("ref")) for m in res.get("matches") or []} - {None}
        resolved = {k: self._resolved(k, ctx) for k in keys}
        want = _REV_IN_TEXT.search(q or "")
        return G.check(res, resolved, refs, int(want.group(1)) if want else None)

    def _safe_minimum(self, res: dict, ctx: dict, bad: set) -> dict:
        """The answer of last resort, PER ITEM: only the items that still fail get their latest MASTER LOGS row as it is
        (no email); every other item keeps its resolved line, the header keeps its label."""
        refs = self._ref_keys(ctx)
        keys = [k for k in dict.fromkeys(refs.get(m.get("ref")) for m in res.get("matches") or []) if k]
        log_only = lambda k: T.resolve(k, [r for r in ctx["rows"] if r["ref_key"] == k], []).latest  # noqa: E731
        if res.get("status") == "found" and len(keys) == 1:
            k = keys[0]
            rows = [r for r in ctx["rows"] if r["ref_key"] == k]
            label = (ctx.get("shown") or {}).get("label") or k
            text = G.safe_minimum(k, rows, label, ctx["today"], self.consultant)
            rec = log_only(k)
            return self._result("found", text, ctx=ctx, matches=[self._public(rec)] if rec else [], count=1,
                                guard="safe_minimum")
        recs = [r for r in ((log_only(k) if k in bad else self._latest_named(k, ctx)) for k in keys) if r]
        label = ctx.get("list_label") or (ctx.get("shown") or {}).get("label") or "items"
        total = max(int(res.get("count") or 0), len(recs))
        if res.get("mode") == "update":
            text = D.update(recs, total, label, ctx["gmail"], self.consultant)
        else:
            text = D.multiple(recs, total, label, ctx["gmail"], ctx["today"])
        return self._result("multiple", text, ctx=ctx, matches=[self._public(r) for r in recs], count=total,
                            guard="safe_minimum", **({"mode": "update"} if res.get("mode") == "update" else {}))

    def _remember_answer(self, sender: str, q: str, res: dict, ctx: dict) -> None:
        """The last DC answer per sender, for an owner correction ("wrong", "غلط") right after it."""
        m = (res.get("matches") or [{}])[0]
        key = self._ref_keys(ctx).get(m.get("ref"), "") if m else ""
        claim = " | ".join(res.get("display", "").splitlines()[:4])
        self.brain.last_answer(sender, ctx.get("raw") or q, key, str(m.get("rev") or ""), claim)

    def _finish(self, res: dict, ctx: dict) -> dict:
        """Data age: when the MASTER LOGS copy and / or the mail index is over the threshold (24 h), ONE plain note line
        names what is old ("Note: MASTER LOGS was last saved 40 h ago and email was last checked 30 h ago, so the
        newest changes may not show yet."). Fresh data adds nothing."""
        if res.get("status") not in ("found", "multiple", "not_found") or res.get("tool") != "dc_lookup":
            return res
        lang = ctx.get("lang", "en")
        logs_line, mail_span = A.age_parts(ctx.get("logs_age"), ctx.get("mail_age"), lang, self.age_hours)
        line = A.age_line(ctx.get("logs_age"), ctx.get("mail_age"), lang, self.age_hours)
        res["data_age"] = {"logs_hours": None if ctx.get("logs_age") is None else round(ctx["logs_age"], 1),
                           "mail_hours": None if ctx.get("mail_age") is None else round(ctx["mail_age"], 1),
                           "line": line, "mail_span": mail_span}
        if not line:
            return res
        res["display"] = D.add_note(res["display"], line)       # a note row above the footer, never after it
        return res

    def timeline(self, query, role, sender: str = "default") -> dict:
        """dc_timeline: dated events per revision for one item (a ref, a topic, or the last item shown)."""
        q, ctx = self._start(query, role, "dc_timeline")
        if "status" in ctx:
            return ctx
        T = "dc_timeline"
        want = _REV_IN_TEXT.search(q)
        rev = None
        refs = parse_refs(q)
        topic, gone = q, []
        if refs:
            keys, twins, missing, revs = self._resolve_refs(refs, ctx)
            gone = missing + (ctx.get("broken") or [])
            if twins or len(keys) > 1:
                return self._name_missing(self._choose(twins or keys, ctx, T), gone)
            found = list(keys)
            if not found:
                keys = missing
            if not found:
                close = self._similar_keys(keys[0], ctx)
                return self._name_missing(self._result("not_found", D.not_found(keys[0], close, ctx["gmail"]), ctx=ctx,
                                                       tool=T, closest=[{"ref": k, "title": t} for k, t in close]), gone[1:])
            key, label = found[0], found[0]
            if revs.get(key) is not None:
                rev = int(revs[key])
            topic = key
        else:
            index = self._title_index(ctx["rows"])
            toks = content_tokens(q, index.syn)
            filters = query_filters(q)
            # the same guard as lookup's follow-up: a word the Arabic lists cannot read is a new topic, never "it"
            nums = N.extract_numbers(ctx.get("raw") or q)   # cues and counts live in the words the Arabic reading drops
            if nums and not ctx.get("ar_unknown") and not [t for t in toks if t.upper() not in self._disciplines(ctx["rows"]) | set(D.TYPE_ORDER) | set(TYPE_ALIASES)]:  # as dc_lookup
                found = self._number_resolve(q, nums, filters, ctx, T)
                if isinstance(found, dict):
                    return found
                res = self.timeline(found[0], role, sender)
                return self._with_note(res, N.taken_note(found[0], found[1], ctx.get("lang", "en")), False)
            followish = not ctx.get("ar_unknown") and (not toks or is_followup(q))
            item = self.memory.recall_item(sender) if followish else None
            if item and self._merge(item["key"], ctx):
                key, label, rev = item["key"], item["label"] or item["key"], item["rev"]
                topic = self.memory.recall(sender) or key
            else:
                if followish:
                    topic = self.memory.recall(sender) or ""
                    toks, filters = content_tokens(topic, index.syn), query_filters(topic)
                    refs = parse_refs(topic)
                    if refs:  # the last topic was a reference
                        return self.timeline(" ".join(r["key"] for r in refs) + (f" {want.group(0)}" if want else ""),
                                             role, sender)
                if not toks and not (filters["ref_type"] or filters["status"] or filters["open_only"]):
                    return self._result("ambiguous", D.AMBIGUOUS, tool=T, need="a title word or a reference")
                keys, close, label = self._search(topic, toks, filters, ctx)
                if not keys:
                    return self._result("not_found", D.not_found(label or topic, close, ctx["gmail"]), ctx=ctx,
                                        tool=T, closest=[{"ref": k, "title": t} for k, t in close])
                if len(keys) > 1:
                    return self._choose(keys, ctx, T)
                key = keys[0]
                label = (label[:1].upper() + label[1:]) if toks and label else key
        if want:
            rev = int(want.group(1))
        res = self._timeline_answer(key, rev, label, ctx)
        self._remember(sender, topic or key, ctx, res)
        return self._name_missing(res, gone)

    def _start(self, query, role, tool):
        """(normalised query, ctx) or ('', a final result) for refusals and an unreadable workbook."""
        if role != ADMIN:
            return "", self._result("refused", D.REFUSED, tool=tool)
        q = N.normalize_digits(" ".join(str(query or "").split())[:MAX_QUERY])
        if is_write_request(q):
            return "", self._result("refused_write", D.WRITE_REFUSAL, tool=tool)
        try:
            rows = self.master.rows()
        except Exception:  # missing/unreadable workbook: fixed text, no details
            return "", self._result("unavailable", D.UNAVAILABLE, tool=tool)
        try:
            ginfo = self.gmail.info()
        except Exception:
            ginfo = {"available": False, "fresh": False, "last_sync": None, "reason": "unreadable"}
        raw = q
        unknown = arabic_unknown_words(q, self.arabic_extra)
        q = normalize_query_refs(q, self._disciplines(rows))          # before the Arabic reading, which drops what it
        broken = broken_refs(q, self._disciplines(rows))              # cannot read
        span = is_range(q)
        q = normalize_query_refs(arabic_topic_query(q, self.arabic_extra), self._disciplines(rows))
        if broken and not parse_refs(q):
            return "", self._arabic(self._result("not_found", D.not_found(", ".join(broken), [], ginfo), tool=tool),
                                    A.text_lang(raw))
        now = self.clock()
        saved = self.master.saved_at()
        return q, {"rows": rows, "gmail": ginfo, "today": _dt.datetime.fromtimestamp(now, DUBAI).date(),
                   "raw": raw, "lang": A.text_lang(raw), "kind": None, "ar_unknown": unknown, "broken": broken, "range": span,
                   "logs_age": (now - saved) / 3600 if saved else None,
                   "mail_age": ginfo.get("age_hours") if ginfo.get("fresh") else None}

    def _disciplines(self, rows) -> set[str]:
        """Discipline codes present in the log (LAN, ELE ...): a spaced 'ncr hse 0006' is a reference only then."""
        if getattr(self, "_disc", (None, None))[0] is not rows:
            self._disc = (rows, {str(r["ref_key"]).split("-")[1] for r in rows if str(r["ref_key"]).count("-") >= 2})
        return self._disc[1]

    def _resolve_refs(self, refs: list[dict], ctx: dict):
        """(keys, twins, missing, revs) for the typed references, by the one family rule
        (zevbot.dc.refs.resolve_logged): an exact logged key, else the single logged key of the number's family;
        several = ambiguous (asked when it is the only reference); none = missing. A key only a mail mentions is
        missing. revs: {resolved key: the revision typed on the reference that resolved to it}, so a revision never
        travels to another reference's key."""
        logged, fams = self._log_keys(ctx), self._families(ctx)
        keys, missing, revs = [], [], {}
        for r in refs:
            kind, ks = resolve_logged(r["key"], logged, fams)
            if kind == "ambiguous" and len(refs) == 1:
                return [], ks, [], {}
            if kind == "none":
                missing.append(r["key"])
            for k in ks:
                if r["rev"] is not None:
                    revs.setdefault(k, r["rev"])
            keys.extend(ks)
        return list(dict.fromkeys(keys)), [], missing, revs

    def _families(self, ctx: dict) -> dict:
        if "families" not in ctx:
            ctx["families"] = build_families(self._log_keys(ctx))
        return ctx["families"]

    def _log_keys(self, ctx: dict) -> set[str]:
        if "log_keys" not in ctx:
            ctx["log_keys"] = {r["ref_key"] for r in ctx["rows"]}
        return ctx["log_keys"]

    def _remember(self, sender, topic, ctx, res) -> None:
        """Topic + the single item just shown (or none). An open question keeps the previous memory."""
        shown = ctx.pop("shown", None)
        if res.get("status") in ("found", "multiple"):
            self.memory.remember(sender, topic, shown, ctx.get("lang"))

    # ---------------- routing ----------------
    def _route(self, q: str, sender: str, ctx: dict, allow_recall: bool, mode: str = "plain",
               full: bool = False) -> dict:
        ctx["_sender"] = sender
        if allow_recall and A.is_more_request(q):  # the reply to "Reply MORE to see more": the next items
            page = self._more.get(self._more_key(sender))
            if page:
                ctx["offset"] = page["offset"]
                ctx["kind"], ctx["negated"] = page.get("kind"), bool(page.get("negated"))   # the list asked, as asked
                if ctx.get("lang") != "ar":
                    ctx["lang"] = page.get("lang") or ctx.get("lang", "en")
                return self._route(page["q"], sender, ctx, allow_recall=False, mode="plain",
                                   full=bool(page.get("full")))
            return self._result("ambiguous", D.NO_MORE, need="a title word or a reference")
        ctx.setdefault("topic_q", q)
        if allow_recall and A.is_list_request(q):  # the reply to "Reply LIST to see all N"
            prev = self.memory.recall(sender)
            if prev:
                if ctx.get("lang") != "ar":  # a bare "LIST" is answered in the language of the question it follows
                    ctx["lang"] = self.memory.recall_lang(sender) or ctx.get("lang", "en")
                ctx["topic_q"] = prev                      # MORE after a LIST page re-runs this question, as a list
                return self._route(prev, sender, ctx, allow_recall=False, mode="plain", full=True)
            return self._result("ambiguous", D.AMBIGUOUS, need="a title word or a reference")
        refs = parse_refs(q)
        if refs:
            return self._by_refs(q, refs, sender, ctx, mode)
        index = self._title_index(ctx["rows"])
        toks = content_tokens(q, index.syn)
        filters = query_filters(q)
        filters["closed"] = closed_asked(q, ctx.get("raw"))       # the raw text too: the Arabic words
        ctx["filters"] = filters
        if filters["discipline"] and not (filters["ref_type"] or filters["status"] or filters["open_only"]
                                          or filters["submittals"] or filters["pending"]) and index.match(q)[0]:
            filters["discipline"] = None    # "landscape lighting": no filter word, the full words find titles: a title word
        if filters["discipline"] and filters["discipline"] in self._disciplines(ctx["rows"]):
            rx = next(r for r, c in _DISC_WORDS if c == filters["discipline"])
            word = re.search(rx, q, re.I)
            own = set(content_tokens(word.group(0), index.syn)) if word else set()   # its synonym tokens too
            toks = [t for t in toks if t not in own and not re.match(rx, t[3:] if t.startswith("syn") else t, re.I)]
            qs = " ".join(re.sub(rx, " ", q, flags=re.I).split())
        else:
            filters["discipline"] = None
            qs = q
        has_filter = bool(filters["ref_type"] or filters["status"] or filters["open_only"] or filters["discipline"])
        short = self._short_ref(q, ctx)
        if short is not None:                            # "LAN-0009": the matching refs across types (#13)
            if isinstance(short, str):
                return self._by_refs(q, [{"key": short, "rev": None}], sender, ctx, mode)
            return self._choose(short, ctx)
        nums = N.extract_numbers(ctx.get("raw") or q)   # cues and counts live in the words the Arabic reading drops
        codes = self._disciplines(ctx["rows"]) | set(D.TYPE_ORDER) | set(TYPE_ALIASES)   # "STR 33", "MAT 12": a discipline or type code beside a number is not a title word
        if nums and not ctx.get("ar_unknown") and not [t for t in toks if t.upper() not in codes]:  # a number alone is not a key (zevbot.dc.numbers)
            found = self._number_resolve(q, nums, filters, ctx, "dc_lookup")
            if isinstance(found, dict):
                return found
            res = self._by_refs(q, [{"key": found[0], "rev": None}], sender, ctx, mode)
            return self._with_note(res, N.taken_note(found[0], found[1], ctx.get("lang", "en")), ctx.get("has_lead", False))
        # a follow-up reuses the last item or topic only when the new text names no topic of its own; an Arabic word
        # the lists cannot read is a topic too ("هل تم اعتماد الكراسي؟" after a ceiling answer is NOT about the ceiling)
        if allow_recall and not ctx.get("ar_unknown") and ((not toks and not has_filter) or is_followup(q)):
            item = self.memory.recall_item(sender)
            if item and self._merge(item["key"], ctx):  # 'it' / 'that one' = the last single item shown
                return self._by_item(item, q, sender, ctx, mode)
            prev = self.memory.recall(sender)
            if prev:
                want = _REV_IN_TEXT.search(q)
                follow = f"{_REV_IN_TEXT.sub(' ', prev).strip()} {want.group(0)}" if want else prev
                return self._route(follow, sender, ctx, allow_recall=False, mode=mode, full=full)
        if not toks and not has_filter:
            return self._result("ambiguous", D.AMBIGUOUS, need="a title word or a reference")
        keys, close, label = self._search(qs, toks, filters, ctx)
        if not keys and toks and has_filter and _COUNT_RE.search(ctx.get("raw") or q) \
                and not any(self._title_holds(t, ctx) for t in toks):
            # "how many materials approved todate?": a count with a filter, and NO title holds any of the other words;
            # a real topic word ("which chiller shop drawings under review") is never dropped
            toks, close = [], []
            keys, _, label = self._search(qs, [], filters, ctx)
        if toks and keys and (filters["statuses"] or filters["open_only"] or filters["discipline"]) \
                and not ctx.get("kind") and not _SPECIFIC_RE.search(q):   # a yes/no or "when was X ..." question
                                                  # keeps every item (its verdict / one question)
            before = len(keys)
            narrowed = self._narrow(keys, filters, ctx)   # a title word AND the filter (one merged status)
            if not narrowed and filters["discipline"]:
                # "structural steel shop drawings under review" with the steel items under another discipline code, or
                # "landscape lighting": the discipline word was a title word; search with it, filter on the status only
                f2 = dict(filters, discipline=None)
                with_word, _, _ = self._search(q, content_tokens(q, index.syn), f2, ctx)
                cand = with_word or keys
                narrowed = self._narrow(cand, f2, ctx) if (f2["statuses"] or f2["open_only"]) else cand
                before = len(cand)
            if not narrowed:
                return self._zero(filters, label, ctx, before)
            keys = narrowed
        if not keys and has_filter and not toks:
            return self._zero(filters, label, ctx)
        ctx["was"] = dict(index.last_was) if keys else {}   # keys matched only through an earlier title
        ctx["was_words"] = list(index.last_words)
        if keys:
            ctx["prefix_only"] = set(ctx.get("prefix_only", ())) | set(index.last_prefix_only)   # no verdict counts these
        else:
            ctx["prefix_only"] = set()
        if toks and len(keys) > 1:
            ctx["relevance"] = index.relevance(q)
        if not keys:
            close = self._strong_close(close, toks)       # no "closest titles" when the match is weak (#8)
            return self._result("not_found", D.not_found(label or q, close, ctx["gmail"]), ctx=ctx,
                                closest=[{"ref": k, "title": t} for k, t in close])
        label = (label[:1].upper() + label[1:]) if label else ""
        if full and len(keys) > 1:
            return self._full_list(keys, ctx)
        how_many = bool(_HOW_MANY.search(ctx.get("raw") or q))
        if not toks and (len(keys) > D.MAX_LIST or (how_many and len(keys) > 1)) and mode == "plain":
            # a broad question, or "how many ...": counts first, then the offer of the list
            res = self._counts(keys, filters, ctx)
            self._remember(sender, q, ctx, res)
            return res
        if mode == "update":
            res = self._update(keys, label or q or "Document Control", q, ctx)
        elif len(keys) == 1:  # a filter-only query ("open NCRs") is labelled by the item's own title
            res = self._single(keys[0], q, label if toks else "", ctx)
        elif toks and _SPECIFIC_RE.search(q):  # 'when was X withdrawn?' with several X: ask which one
            res = self._choose(keys, ctx)
        else:
            res = self._multiple(keys, label or q, ctx)
        self._remember(sender, q, ctx, res)
        return res

    def _number_resolve(self, q: str, nums: list[str], filters: dict, ctx: dict, tool: str):
        """A number with no title word and no reference, searched like a document controller (zevbot.dc.numbers):
        (key, shown number) when exactly one logged reference has that number; else a result dict, never a pick:
        2-5 candidates are numbered choices, none or more than 5 is one line asking for the full reference (an example
        from the log's real prefixes), the subject or a title word."""
        lang, logged = ctx.get("lang", "en"), self._log_keys(ctx)
        if "by_number" not in ctx:
            ctx["by_number"] = N.number_index(logged)
        shown = nums[0].lstrip("0") or "0"
        many = list(dict.fromkeys((n.lstrip("0") or "0") for n in nums))
        if len(many) > 1:   # "is 1250 approved or 12?": two items, one line, no pick
            ex = N.example_ref(logged, [], int(many[0]), None)
            return self._result("ambiguous", N.ask_many_text(many, ex, lang), ctx=ctx, tool=tool,
                                need="the full reference of each item, or the subject")
        types = {filters["ref_type"]} if filters["ref_type"] else (set(N.SUBMITTAL_TYPES) if N.wants_submittals(q) else None)
        words = {w.upper() for w in re.findall(r"(?<![A-Za-z])[A-Za-z]{2,4}(?![A-Za-z])", q)}
        if not types:   # "MAT 12": the type code typed beside the number narrows to that type's sheet
            tw = {TYPE_ALIASES.get(w, w) for w in words if w in D.TYPE_ORDER or w in TYPE_ALIASES}
            types = tw or None
        discs = (words & self._disciplines(ctx["rows"])) - set(TYPE_ALIASES) - {"SD", "MAT", "PRQ", "MS", "TEC", "SAM", "RFI",
                                                                              "NCR", "SOR", "WFI", "WIR", "MIR", "CVI"}
        cands = N.candidates(ctx["by_number"], int(shown), types, discs)
        if not cands and types and not filters["ref_type"]:   # the word "submittal" prefers submittal types, no more
            types, cands = None, N.candidates(ctx["by_number"], int(shown), None, discs)
        codes = filters.get("statuses") or frozenset()
        raw = ctx.get("raw") or q      # the Arabic reading drops the question mark: "هل 12 معتمد؟" -> "12 approved"
        asked = q.rstrip().endswith(("?", "؟")) or raw.rstrip().endswith(("?", "؟")) or bool(A.yes_no_kind(raw))
        if codes and not ctx.get("kind") and not asked and 1 < len(cands) <= 60:   # "approved no 33" narrows
            cands = [k for k in cands if (r := self._latest_named(k, ctx)) and status_code(r["status_raw"], r["ref_type"]) in codes]
        if len(cands) == 1:
            return cands[0], shown
        if 2 <= len(cands) <= N.MAX_CHOICES:
            items = [(k, D.short_title((self._latest_named(k, ctx) or {}).get("title", ""), 36)) for k in cands]
            return self._result("ambiguous", N.choices_text(shown, items, lang), ctx=ctx, tool=tool,
                                need="which item they mean (one short question)", count=len(cands),
                                options=[{"ref": k, "title": t} for k, t in items])
        example = N.example_ref(logged, cands, int(shown), types)
        return self._result("ambiguous", N.ask_text(shown, example, lang), ctx=ctx, tool=tool,
                            need="the full reference, the subject, or a word from the title")

    @staticmethod
    def _with_note(res: dict, note: str, has_lead: bool) -> dict:
        """The note naming the item taken, as a note row right under the heading (the heading stays the first line)."""
        if res.get("status") == "found" and res.get("display"):
            lines = res["display"].split("\n")
            lines.insert(1, HS.row(HS.ICON_NOTE, "Note", note))
            res["display"] = "\n".join(lines)
        return res

    def _latest_all(self, keys: list[str], ctx: dict) -> list[dict]:
        self.prime_mail(keys, ctx)
        return self._newest_first([r for r in (self._latest_named(k, ctx) for k in keys) if r], ctx.get("relevance"))

    def _counts(self, keys: list[str], filters: dict, ctx: dict) -> dict:
        """Counts per category for a broad question, then the offer of the exact list."""
        recs = self._latest_all(keys, ctx)
        text = A.counts_text(recs, filters, ctx.get("lang", "en"), ctx["today"])
        res = self._result("multiple", text, ctx=ctx, count=len(recs), matches=[])
        res["note"] = ("Send `display` exactly as written. If the user replies LIST, call dc_lookup again with the "
                       "query LIST: it returns the full list.")
        return res

    def _zero(self, filters: dict, label: str, ctx: dict, of: int = 0) -> dict:
        """A filter that matches nothing: "0 ...", never "Nothing found for 'how many ...'"."""
        text = A.zero_text(filters, ctx.get("lang", "en"), label if of else "", of)
        return self._result("multiple", text, ctx=ctx, count=0, matches=[])

    def _merged_code(self, key: str, ctx: dict) -> tuple[str, dict | None]:
        """(code, latest record) by the one resolver: the status the answer line shows is the one the filter uses."""
        rec = self._latest_named(key, ctx)
        if rec is None:
            return "", None
        return ("" if rec.get("code_pending") else status_code(rec["status_raw"], rec["ref_type"])), rec

    @staticmethod
    def _is_open(code: str, rec: dict) -> bool:
        """Still with the consultant: under review / open / on hold, or no status but a submission and no return."""
        if code in ("O", "HOLD"):
            return True                                  # an open NCR / a held RFI is open whatever dates it carries
        if rec.get("returned") or rec.get("code_pending") or rec.get("withdrawn"):
            return False
        return code in ("UR", "O", "HOLD") or (code == "" and bool(rec.get("sent")))

    def _narrow(self, keys: list[str], f: dict, ctx: dict) -> list[str]:
        out = []
        if f.get("statuses") or f.get("open_only"):
            self.prime_mail([k for k in keys if not f.get("discipline") or k.split("-")[1:2] == [f["discipline"]]], ctx)
        for k in keys:
            if f.get("discipline") and k.split("-")[1:2] != [f["discipline"]]:
                continue
            if f.get("statuses") or f.get("open_only"):
                code, rec = self._merged_code(k, ctx)
                if rec is None:
                    continue
                if f.get("statuses") and code not in f["statuses"] and \
                        not (f.get("pending") and "UR" in f["statuses"] and code == "" and self._is_open(code, rec)):
                    continue                             # "pending": UR, or submitted with no status yet
                if f.get("open_only") and not self._is_open(code, rec):
                    continue
            out.append(k)
        return out

    def _short_ref(self, q: str, ctx: dict):
        """"LAN-0009" (a discipline and a number, no type): the one logged key, or the keys of every type with it."""
        if parse_refs(q):
            return None
        m = re.fullmatch(r"\s*([A-Za-z]{2,4})[\s-]*0*(\d{1,5})\s*[?.!]?\s*", q or "")
        if not m:
            return None
        disc, num = m.group(1).upper(), int(m.group(2))
        if disc not in self._disciplines(ctx["rows"]) or disc in D.TYPE_ORDER or disc in TYPE_ALIASES:
            return None
        keys = sorted({r["ref_key"] for r in ctx["rows"] if r["ref_key"].count("-") >= 2
                       and r["ref_key"].split("-")[1] == disc and r["ref_key"].split("-")[2].isdigit()
                       and int(r["ref_key"].split("-")[2]) == num})
        if not keys:
            return None
        return keys[0] if len(keys) == 1 else keys

    @staticmethod
    def _strong_close(close: list, toks: list[str]) -> list:
        """Closest titles only when one shares a word start (4+ letters) with the question; else none."""
        bare = [t[3:] if t.startswith("syn") else t for t in toks]   # synonym-tagged tokens: "synlighting"
        words = [t.lower()[:4] for t in bare if len(t) >= 3]
        if not words:
            return []
        title_words = lambda t: re.findall(r"[A-Za-z]{3,}", str(t).lower())  # noqa: E731
        return [(k, t) for k, t in close if any(x.startswith(w) for w in words for x in title_words(t))]

    def _full_list(self, keys: list[str], ctx: dict) -> dict:
        """The answer to LIST: every key, one per line, grouped by type, as many as fit in one message; the rest
        behind MORE (the next page of the same list)."""
        recs = self._latest_all(keys, ctx)
        offset = int(ctx.get("offset") or 0)
        text, shown = A.full_list_page(recs, D.MAX_CHARS - D.NOTE_RESERVE, ctx.get("lang", "en"), offset)
        more_key = self._more_key(ctx.get("_sender") or "")
        if offset + shown < len(recs):
            self._more.put(more_key, {"q": ctx.get("topic_q") or "", "offset": offset + shown, "full": True,
                                      "lang": ctx.get("lang", "en"), "kind": ctx.get("kind"),
                                      "negated": ctx.get("negated")})
        else:
            self._more.drop(more_key)
        res = self._result("multiple", text, ctx=ctx, count=len(recs), matches=[])
        if offset + shown < len(recs):
            res["note"] = ("Send `display` exactly as written. If the user replies MORE, call dc_lookup again with the "
                           "query MORE: it returns the next page of the list.")
        return res

    def _by_item(self, item: dict, q: str, sender: str, ctx: dict, mode: str) -> dict:
        key, label = item["key"], item["label"] or item["key"]
        want = _REV_IN_TEXT.search(q)
        if mode == "update":  # 'any update?' = the newest revision unless one is named
            res = self._update([key], label, f"rev {want.group(1)}" if want else "", ctx)
        else:
            rev = int(want.group(1)) if want else item["rev"]
            res = self._single(key, f"rev {rev}" if rev is not None else "", label, ctx)
        self._remember(sender, self.memory.recall(sender) or key, ctx, res)
        return res

    def _search(self, q: str, toks: list[str], filters: dict, ctx: dict):
        """(keys, closest, label) for a query without a ref. A type word prefers items of that type."""
        index = self._title_index(ctx["rows"])
        label = " ".join(content_words(q))
        ctx["prefix_only"] = set()
        hits, close, corrected = index.match(q) if toks else ([], [], False)
        keys = hits
        if not keys and toks and not corrected:
            keys = self._prefix_search(ctx["rows"], toks)
            ctx["prefix_only"] = set(keys)   # the old word-start fallback: every hit is prefix-only
            if keys:  # titles reached only by a word start ("contact" ~ "Contactor", "signa" ~ Signage, Signal): suggestions
                titles = {}
                for r in ctx["rows"]:
                    if r["ref_key"] in keys and r["title"] and r["is_latest"]:
                        titles.setdefault(r["ref_key"], " ".join(str(r["title"]).split()))
                close, keys = [(k, titles.get(k, "")) for k in keys][:3], []
                ctx["prefix_only"] = set()
        if not toks:
            keys = self._filter_search(ctx, filters)
            label = re.sub(r"^(?:which|list|show(?:\s+me)?|how\s+many|all)\s+(?:the\s+)?", "", q.strip(" ?!."), flags=re.I)
        elif keys and filters["ref_type"]:
            narrowed = [k for k in keys if k.split("-")[0] == filters["ref_type"]]
            keys = narrowed or keys
        return keys, close, label

    @staticmethod
    def _name_missing(res: dict, missing: list[str]) -> dict:
        """The references of the question that the answer does not cover, in one note line."""
        if missing:
            res["display"] = D.add_note(res["display"], "Not found: " + ", ".join(dict.fromkeys(missing)))
        return res

    def _ref_notes(self, res: dict, ctx: dict) -> dict:
        """Every note _by_refs has for this question, on its answer or on the guard's safe minimum."""
        for note in ctx.get("ref_notes") or []:
            res["display"] = D.add_note(res["display"], note)
        return self._name_missing(res, ctx.get("missing") or [])

    def _by_refs(self, q, refs, sender, ctx, mode="plain") -> dict:
        keys, twins, missing, revs = self._resolve_refs(refs, ctx)
        missing += ctx.get("broken") or []
        ctx["missing"], ctx["ref_notes"] = missing, []
        if ctx.get("range"):                           # the ones between are not looked up: no Yes / No for them
            ctx["kind"] = None
            ctx["ref_notes"].append("Only the first and last are shown")
        if twins:
            return self._name_missing(self._choose(twins, ctx), missing)
        if not keys:
            return self._name_missing(self._not_in_log(missing[0] if missing else refs[0]["key"], ctx), missing[1:])
        if len(keys) > 1:
            old = [f"{k} Rev {int(r)}" for k, r in revs.items() if int(r) != T.latest(self._merge(k, ctx))["rev_num"]]
            if old:
                ctx["kind"] = None                     # the list shows latest revisions: no Yes / No for an older one
                ctx["ref_notes"].append("Latest revisions shown, not " + ", ".join(old))
            if mode == "update":
                res = self._update(keys, "Those references", "", ctx)
            else:
                res = self._multiple(keys, "those references", ctx)
            self._remember(sender, " ".join(keys), ctx, res)
            return self._ref_notes(res, ctx)
        key = keys[0]
        rev = revs.get(key)
        said = _REV_IN_TEXT.search(q) if len(refs) == 1 else None
        if rev is not None and not (said and re.match(r"\s+of\b", q[said.end():])):     # "rev 2 of ..._01": rev 2
            q = f"rev {rev} {q}"                       # else the revision on the reference itself comes first
        res = self._update([key], key, q, ctx) if mode == "update" else self._single(key, q, key, ctx)
        self._remember(sender, key, ctx, res)
        return self._ref_notes(res, ctx)

    def _not_in_log(self, key: str, ctx: dict) -> dict:
        """A reference MASTER LOGS does not hold. Mail alone never makes it an answer, but one line says so."""
        close = self._similar_keys(key, ctx)
        mailed = any(self._mail_events_any(k, ctx) for k in [key, *number_spellings(key)])
        return self._result("not_found", D.not_found(key, close, ctx["gmail"], mailed), ctx=ctx,
                            closest=[{"ref": k, "title": t} for k, t in close])

    def _mail_events_any(self, key: str, ctx: dict) -> bool:
        if not ctx["gmail"].get("fresh"):
            return False
        try:
            return bool(self.gmail.events(key, directions=EMAIL_DIRECTIONS)[0])
        except Exception:
            return False

    # ---------------- searches ----------------
    def _title_index(self, rows) -> TitleIndex:
        if self._index[0] is not rows:
            # every distinct title of a key: an item renamed between revisions is still found by its old
            # name; the latest revision's title comes first and is the one shown
            titles, seen = [], set()
            for r in sorted(rows, key=lambda r: not r["is_latest"]):
                t = " ".join(str(r["title"] or "").split())
                if t and (r["ref_key"], t.lower()) not in seen:
                    seen.add((r["ref_key"], t.lower()))
                    titles.append((r["ref_key"], t, r["ref_type"]))
            self._index = (rows, TitleIndex(titles, self.synonyms))
        return self._index[1]

    def _prefix_search(self, rows, toks) -> list[str]:
        """Every content word is the start of a title word (or part of the ref)."""
        words = [t for t in toks if not t.startswith("syn") and len(t) >= 3]
        if not words or len(words) != len(toks):
            return []
        out = []
        for r in rows:
            if not r["is_latest"] or r["ref_key"] in out:
                continue
            title_toks = [sing(w) for w in re.findall(r"[a-z0-9]+", r["title"].lower())]
            if all(any(t.startswith(w) for t in title_toks) or w in r["ref"].lower() for w in words):
                out.append(r["ref_key"])
        return out

    def _filter_search(self, ctx, f) -> list[str]:
        """Keys by type / discipline / status. MASTER LOGS' latest row picks the candidates; the one resolver's merged
        status then decides (the status the answer line shows is the one counted)."""
        out, seen = [], set()
        statuses = f.get("statuses") or frozenset()
        for r in ctx["rows"]:
            if not r["is_latest"] or r["ref_key"] in seen:
                continue
            t = TYPE_ALIASES.get(r["ref_type"], r["ref_type"])
            if f["ref_type"] and t != f["ref_type"]:
                continue
            if not f["ref_type"] and f.get("submittals") and t not in SUBMITTAL_TYPES + ("RFI",):
                continue                                 # "submittals": never inspection requests
            if f.get("discipline") and r["ref_key"].split("-")[1:2] != [f["discipline"]]:
                continue
            code = status_code(r["status_raw"], r["ref_type"])
            later_mail = self._mail_after(r["ref_key"], r.get("returned"), ctx)   # a reissue may have reopened it
            if statuses and code not in statuses and code not in ("UR", "") and not later_mail:
                continue                                 # a log-decided other code and no later mail: never this one
            if f["open_only"] and code not in ("UR", "O", "", "HOLD") and not later_mail:
                continue
            seen.add(r["ref_key"])
            out.append(r["ref_key"])
        if statuses or f["open_only"]:
            out = self._narrow(out, {"statuses": statuses, "open_only": f["open_only"], "pending": f.get("pending")}, ctx)
        return out

    def _title_holds(self, word: str, ctx: dict) -> bool:
        index = self._title_index(ctx["rows"])
        w = word[3:] if word.startswith("syn") else word
        return any(has_word(w, toks) for _, _, toks, _ in index.items)

    def _mail_keys(self, ctx: dict) -> dict[str, str]:
        """{ref key: newest mail date} from the mail index in ONE read (filter lists); {} without a fresh index."""
        if "mail_keys" not in ctx:
            out: dict[str, str] = {}
            path = getattr(self.gmail, "path", None)
            if ctx["gmail"].get("fresh") and path:
                try:
                    con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
                    try:
                        if con.execute("select 1 from sqlite_master where name='gmail_refs'").fetchone():
                            q = ("select r.ref_key, max(g.date) from gmail_refs r join gmail g "
                                 "on g.message_id = r.message_id group by r.ref_key")
                            out = {str(k).upper(): str(d or "") for k, d in con.execute(q)}
                        else:
                            out = None                   # an old index: ask per key
                    finally:
                        con.close()
                except sqlite3.Error:
                    out = {}
            ctx["mail_keys"] = out
        return ctx["mail_keys"]

    def _mail_after(self, key: str, day, ctx: dict) -> bool:
        """Some mail about this item is dated after `day` (the log's return; any mail when there is none)."""
        known = self._mail_keys(ctx)
        if known is None:
            if not ctx.get("mail_primed"):               # an old index: one batched read of every logged key
                ctx["mail_primed"] = True
                self.prime_mail(sorted(self._log_keys(ctx)), ctx)
            dates = [str(e.get("date") or "") for e in self._email_events(key, ctx)]
            newest = max(dates) if dates else ""
        else:
            newest = known.get(key.upper(), "")
        if not newest:
            return False
        d = _date(day)
        return d is None or newest[:10] > d.isoformat()

    def _similar_keys(self, key, ctx) -> list[tuple[str, str]]:
        """Same type and discipline with the same number value, then the same type/discipline nearby."""
        m = re.match(r"^([A-Z]+)-([A-Z]+)-0*(\d+)$", key.upper())
        if not m:
            return []
        same, near, seen = [], [], set()
        for r in ctx["rows"]:
            mm = re.match(r"^([A-Z]+)-([A-Z]+)-0*(\d+)$", r["ref_key"])
            if not mm or not r["is_latest"] or r["ref_key"] in seen \
                    or (mm.group(1), mm.group(2)) != (m.group(1), m.group(2)):
                continue
            seen.add(r["ref_key"])
            item = (r["ref_key"], r["title"])
            if mm.group(3) == m.group(3):
                same.append(item)
            else:
                near.append((abs(int(mm.group(3)) - int(m.group(3))), item))
        return (same + [i for _, i in sorted(near)])[:3]

    # ---------------- merge ----------------
    def _resolved(self, key: str, ctx: dict, quiet: bool = False) -> T.Resolved:
        """The one resolver for a reference (zevbot/dc/timeline.py): every answer path reads its revisions, events,
        conflicts and latest revision from here, once per answer. quiet: no discrepancy rows (the submittal tracker
        and the audit only read)."""
        cache = ctx.setdefault("resolved_quiet" if quiet else "resolved", {})
        if key not in cache:
            now_iso = _dt.datetime.fromtimestamp(self.clock(), DUBAI).isoformat(timespec="seconds")
            rows = [r for r in ctx["rows"] if r["ref_key"] == key]
            events = self._email_events(key, ctx)
            held: list[tuple] = []                       # discrepancy rows of the FINAL resolve only (never twice)
            disc = None if quiet else (lambda *a: held.append(a))
            res = T.resolve(key, rows, events, now_iso, disc)
            other = self._mail_for_other_ref(key, res, ctx)
            if other:                                    # #7(d) a sample / sister item's mail: not this item's revision
                ids = {m for m, _ in other}
                held.clear()
                res = T.resolve(key, rows, [e for e in events if e.get("message_id") not in ids], now_iso, disc)
                c = {"kind": "mail_for_other_ref", "rev": res.revs[-1]["rev_num"] if res.revs else 0, "other": other[0][1]}
                res.conflicts.append(c)
                if res.revs and not res.revs[-1].get("note"):
                    res.revs[-1]["note"] = c
            if ctx.get("disc_buffer") is not None:
                ctx["disc_buffer"].extend(held)          # flushed once at the end of the request (_flush_disc)
            else:
                self.discrepancies.log_many(held)
            cache[key] = res
        return cache[key]

    _GENERIC = {"material", "materials", "submittal", "submittals", "shop", "drawing", "drawings", "sample", "samples",
                "supply", "proposed", "details", "detail", "method", "statement", "installation", "technical",
                "prequalification", "with", "from", "zone", "zones", "block", "layout", "general", "typical"}

    def _mail_for_other_ref(self, key: str, res: T.Resolved, ctx: dict) -> list[tuple[str, str]]:
        """#7(d) A mail-only open revision above an APPROVED (Code A / B: no resubmission expected) MASTER LOGS
        revision belongs to a sister item when ALL hold: the decided log revision is the highest revision in any source below it (no mail-only revision in
        between: a mail chain of its own means the item really moved on); one of the two is a sample (SAM) and the
        other is not; the sister's LATEST log row shares 2+ title words (e.g. "Fitness Equipment" sample vs
        material), is logged as submitted within SISTER_DAYS of that mail, and has no submission mail of its own
        then (else the mail is this item's own). -> [(message id, other key)] or []. Anything less stays this item's
        open revision: hiding a real revision is worse than showing a doubtful one."""
        rec = res.revs[-1] if res.revs else None
        if not rec or rec["has_log"] or rec.get("returned") or not rec["ev"]["sub"]:
            return []
        logged = [r for r in res.revs if r["has_log"]]
        if not logged or status_code(logged[-1].get("status_raw"), logged[-1].get("ref_type")) not in ("A", "B"):
            return []                                    # after Code C / D a higher revision is the item's own
        if max(r["rev_num"] for r in res.revs[:-1]) != logged[-1]["rev_num"]:
            return []                                    # a mail-only revision in between: the item's own chain
        mine = self._title_words(logged[-1].get("title") or rec.get("title") or "")
        if len(mine) < 2:
            return []
        sd = _date(rec["ev"]["sub"]["date"])
        mails = [e for e in res.mail_events if e["rev_num"] == rec["rev_num"] and e["direction"] == "submission"]
        my_type = TYPE_ALIASES.get(key.split("-")[0], key.split("-")[0])
        for r in ctx["rows"]:
            if r["ref_key"] == key or not r.get("is_latest") or not r.get("title"):
                continue
            other_type = TYPE_ALIASES.get(r["ref_type"], r["ref_type"])
            if (my_type == "SAM") == (other_type == "SAM"):
                continue                                 # only a sample vs its material / item
            if len(mine & self._title_words(r["title"])) < 2:
                continue
            d = _date(r.get("sent"))
            if d and sd and abs((d - sd).days) <= self.SISTER_DAYS:
                if self._own_submission_mail(r["ref_key"], sd, ctx):
                    return []                            # the sister has its own mail: this one is ours
                return [(e.get("message_id"), r["ref_key"]) for e in mails]
        return []

    SISTER_DAYS = 2

    def _own_submission_mail(self, key: str, day, ctx: dict) -> bool:
        for e in self._email_events(key, ctx):
            p = _email_date(e)
            if e.get("direction") == "submission" and p and abs((p[1] - day).days) <= SAME_EVENT_DAYS:
                return True
        return False

    def _title_words(self, title: str) -> set[str]:
        return {w for w in re.findall(r"[a-z]{4,}", str(title).lower()) if w not in self._GENERIC}

    def _merge(self, key: str, ctx: dict) -> list[dict]:
        """Per-rev records for one key, oldest rev first."""
        return self._resolved(key, ctx).revs

    def _relabelled(self, key: str, ctx: dict) -> tuple[list[dict], dict[int, dict]]:
        r = self._resolved(key, ctx)
        return r.mail_events, {c["rev"]: {"date": c["date"], "label": c["label"], "rev": c["rev"]}
                               for c in r.conflicts if c["kind"] == "rev_label_slip"}

    def _mail_spellings(self, key: str, ctx: dict) -> list[str]:
        """The keys whose mails belong to this logged key: itself, plus a spelling (66, 066, 00066) only on an exact
        key match, or when the number's family holds this one logged key (never on twins)."""
        logged, fams = self._log_keys(ctx), self._families(ctx)
        return [key] + [v for v in number_spellings(key) if mail_belongs(v, key, logged, fams)]

    def prime_mail(self, keys, ctx: dict) -> None:
        """Read the mail events of many keys in ONE connection (one batched query), into the per-answer cache that
        _email_events reads: a list answer (LIST, what came back, a topic) touches hundreds of references, and a
        connection per reference was ~4,000 connects (QA-10). Keys already cached are left alone."""
        cache = ctx.setdefault("emails", {})
        if not ctx["gmail"].get("fresh"):
            return
        todo = [k for k in dict.fromkeys(keys) if k not in cache]
        if len(todo) < 2:
            return
        spell = {k: self._mail_spellings(k, ctx) for k in todo}
        try:
            got = self.gmail.events_many([v for vs in spell.values() for v in vs], directions=EMAIL_DIRECTIONS)
        except Exception:
            return                                   # _email_events falls back to one key at a time
        for k in todo:
            cache[k] = self._merge_spellings(spell[k], {v: got.get(v.upper(), ([], 0))[0] for v in spell[k]})

    @staticmethod
    def _merge_spellings(spellings: list[str], by_spelling: dict) -> list[dict]:
        events, seen = [], set()
        for k in spellings:
            for e in by_spelling.get(k) or []:
                if (e["message_id"], e["direction"]) not in seen:
                    seen.add((e["message_id"], e["direction"]))
                    events.append({**e, "key_spelling": k})   # the spelling that found it (audit)
        events.sort(key=lambda e: str(e.get("date") or ""))
        return events

    def _email_events(self, key: str, ctx: dict) -> list[dict]:
        """All usable email events for a key (submission, return, withdrawal), once per answer.
        None with a stale or missing index. Instruction-like mails are already dropped by the index reader."""
        cache = ctx.setdefault("emails", {})
        if key not in cache:
            events = []
            if ctx["gmail"].get("fresh"):
                keys = self._mail_spellings(key, ctx)
                try:
                    got = self.gmail.events_many(keys, directions=EMAIL_DIRECTIONS)
                except Exception:
                    got = {}
                events = self._merge_spellings(keys, {k: got.get(k.upper(), ([], 0))[0] for k in keys})
            cache[key] = events
        return cache[key]

    def _timeline(self, key: str, ctx: dict) -> dict[int, list[dict]]:
        return self._resolved(key, ctx).events

    def _timeline_answer(self, key: str, rev, label: str, ctx: dict) -> dict:
        recs = self._merge(key, ctx)
        tl = self._timeline(key, ctx)
        rec = T.latest(recs)
        if rev is not None:
            rec = next((r for r in recs if r["rev_num"] == rev), None)
            if rec is None:
                have = [f"Rev {r['rev'] or r['rev_num']}" for r in recs]
                return self._result("ambiguous", D.rev_question(key, have), tool="dc_timeline",
                                    need="a revision that exists")
        rec = self._named(rec, recs)
        named = [self._named(r, recs) for r in recs]
        earlier = [r for r in named if r["rev_num"] < rec["rev_num"]]
        text = D.timeline(label or key, [(r, tl.get(r["rev_num"], [])) for r in named], ctx["gmail"],
                          self.consultant)
        ctx["shown"] = {"key": key, "rev": rec["rev_num"], "label": label or key}
        rt = rec["ref_type"]
        return self._result(
            "found", text, ctx=ctx, tool="dc_timeline", ref=rec["ref"], title=rec["title"], rev=rec["rev"],
            current_status=D.status_words(rec),
            revisions=[{"rev": r["rev"] or str(r["rev_num"]),
                        "events": [D.public_event(e, rt) for e in tl.get(r["rev_num"], [])]}
                       for r in named][-MAX_TIMELINE_REVS:],
            facts=D.facts(rec, tl.get(rec["rev_num"], []), earlier, ctx["gmail"], self.consultant))

    _named = staticmethod(T.named)

    # ---------------- answers ----------------
    def _single(self, key: str, q: str, label: str, ctx: dict) -> dict:
        recs = self._merge(key, ctx)
        want = _REV_IN_TEXT.search(q or "")
        rec = T.latest(recs)
        if want:
            rec = next((r for r in recs if r["rev_num"] == int(want.group(1))), None)
            if rec is None:
                have = [f"Rev {r['rev'] or r['rev_num']}" for r in recs]
                return self._result("ambiguous", D.rev_question(key, have), need="a revision that exists")
            rec = self._named(rec, recs)
        earlier = [r for r in recs if r["rev_num"] < rec["rev_num"]]
        label = label or key
        was = (ctx.get("was") or {}).get(key)
        if was and was.strip().lower() != str(rec.get("title") or "").strip().lower():
            rec = {**rec, "was": was, "was_words": ctx.get("was_words")}
        lead = "" if key in ctx.get("prefix_only", ()) else \
            A.verdict(ctx.get("kind"), [rec], ctx["today"], ctx.get("lang", "en")) or ""
        if lead and ctx.get("negated"):
            lead = A.plain_fact(lead, ctx.get("lang", "en"))
        ctx["has_lead"] = bool(lead)
        text = D.single(rec, label, earlier, ctx["today"], ctx["gmail"], lead, self.consultant)
        ctx["shown"] = {"key": key, "rev": rec["rev_num"], "label": label}
        events = self._timeline(key, ctx).get(rec["rev_num"], [])
        return self._result("found", text, ctx=ctx, matches=[self._public(rec)], count=1,
                            facts=D.facts(rec, events, earlier, ctx["gmail"], self.consultant))

    def _choose(self, keys: list[str], ctx: dict, tool: str = "dc_lookup") -> dict:
        """Several items for a one-item question: one short question with the newest 3 as options."""
        latest = self._newest_first([T.latest(self._merge(k, ctx)) for k in keys if self._merge(k, ctx)])
        opts = [(r["key"], r["title"]) for r in latest[:3]]
        return self._result("ambiguous", D.choose(opts, len(latest)), ctx=ctx, tool=tool,
                            need="which item they mean (one short question)", count=len(latest),
                            options=[{"ref": k, "title": t} for k, t in opts])

    @staticmethod
    def _newest_first(latest: list[dict], relevance: dict | None = None) -> list[dict]:
        """Titles holding more of the user's own words first, then newest activity first."""
        rel = relevance or {}

        def newest(r):
            d = max(filter(None, (_date(r["sent"]), _date(r["returned"]))), default=None)
            return (rel.get(r["key"], 0), d is not None, d or _dt.date.min)
        latest = sorted(latest, key=lambda r: r["key"])
        return sorted(latest, key=newest, reverse=True)

    def _latest_named(self, key: str, ctx: dict) -> dict | None:
        """Latest revision of a key (email may know a newer one than MASTER LOGS), named like its logged revs."""
        recs = self._merge(key, ctx)
        if not recs:
            return None
        rec = T.latest(recs)
        was = (ctx.get("was") or {}).get(key)
        if was and was.strip().lower() != str(rec.get("title") or "").strip().lower():
            rec = {**rec, "was": was, "was_words": ctx.get("was_words")}
        return rec

    def _multiple(self, keys: list[str], label: str, ctx: dict) -> dict:
        self.prime_mail(keys, ctx)
        latest = self._newest_first([r for r in (self._latest_named(k, ctx) for k in keys) if r],
                                    ctx.get("relevance"))
        sure = [r for r in latest if r["key"] not in ctx.get("prefix_only", ())]   # prefix-only hits: listed, not counted
        # a verdict leads the list only when it covers every line of it: never "Yes" above a prefix-only "revise" line;
        # it counts submittals only (an RFI or an inspection request is not "approved")
        subs = [r for r in sure if str(r.get("ref_type") or "").upper() in SUBMITTAL_TYPES]
        lead = (A.verdict(ctx.get("kind"), subs or sure, ctx["today"], ctx.get("lang", "en")) or "") \
            if len(sure) == len(latest) else ""
        if lead and ctx.get("negated"):
            lead = A.plain_fact(lead, ctx.get("lang", "en"))
        ctx["list_label"] = label
        latest, loc = self._topic_first(latest, label, ctx)
        ft = (ctx.get("filters") or {}).get("ref_type")
        many = D.TYPE_WORDS.get(ft, ("", ""))[1] if ft else ""
        if many and all(str(r.get("ref_type") or "").upper() == ft.upper() for r in latest)                 and many.lower() not in (label or "").lower() and many.lower()[:-1] not in (label or "").lower():
            label = f"{label} {many}".strip()               # 'WIR for screed' -> 'Screed inspection requests'
            ctx["list_label"] = label
        offset = int(ctx.get("offset") or 0)
        text, shown = D.multiple_page(latest, len(latest), label, ctx["gmail"], ctx["today"],
                                      lead if not offset else "", offset, self._vocab(ctx["rows"]), loc)
        listed = [r for r in latest if str(r.get("ref_type") or "").upper() not in D.INSPECTION_TYPES] \
            if any(str(r.get("ref_type") or "").upper() not in D.INSPECTION_TYPES for r in latest) else latest
        more = offset + len(shown) < len(listed)
        key = self._more_key(ctx.get("_sender") or "")
        if more:
            self._more.put(key, {"q": ctx.get("topic_q") or label, "offset": offset + len(shown),
                                 "lang": ctx.get("lang", "en"), "kind": ctx.get("kind"),
                                 "negated": ctx.get("negated")})
        else:
            self._more.drop(key)
        res = self._result("multiple", text, ctx=ctx, matches=[self._public(r) for r in shown],
                           count=len(latest))
        if more:
            res["note"] = ("Send `display` exactly as written. If the user replies MORE, call dc_lookup again with the "
                           "query MORE: it returns the next items.")
        return res

    # the searched word named only as a place: 'primer ABOVE screed', 'tiles on top of screed'. Never after a document
    # word ('Inspection Request on screed works' is about screed)
    _LOCATION = re.compile(r"(?<!request )(?<!submittal )(?<!report )(?<!statement )(?<!drawing )(?<!drawings )"
                           r"(?<!inspection )\b(?:on\s+top\s+of|above|on|upon|over|onto|beneath|below|under)\s+"
                           r"(?:the\s+)?$", re.I)

    def _topic_first(self, recs: list[dict], label: str, ctx: dict) -> tuple[list[dict], int]:
        """Items truly about the topic first: a title that names the searched word only as a place ("waterproofing
        primer ABOVE SCREED" for "screed") is listed after the ones about it, never dropped. -> (recs, how many
        are location-only: their keys)."""
        words = [w for w in re.findall(r"[a-z]{3,}", (label or "").lower()) if w not in _NOT_TOPIC]
        if not words:
            return recs, set()
        main, loc = [], []
        for r in recs:
            title = " ".join(str(r.get("title") or "").split()).lower()
            hits = [(m.start(), w) for w in words for m in re.finditer(self._stem_rx(w), title)]
            only_place = bool(hits) and all(self._LOCATION.search(title[:pos]) for pos, _ in hits)
            (loc if only_place else main).append(r)
        return (main + loc, {r["key"] for r in loc}) if main else (recs, set())

    @staticmethod
    def _stem_rx(word: str) -> str:
        """The word and its plural / -ing forms, whole words only: 'screed' finds 'screeding', never 'screen'."""
        stem = word[:-1] if word.endswith("s") and len(word) > 4 else word
        return r"\b" + re.escape(stem) + r"(?:s|es|ing|ed|e)?\b"

    def _vocab(self, rows):
        if getattr(self, "_vocab_rows", None) is not rows:
            self._vocab_rows, self._vocab_set = rows, D.title_vocab(r.get("title") for r in rows)
        return self._vocab_set

    @staticmethod
    def _more_key(sender: str) -> str:
        return str(sender or "")          # the state-dir file only (gitignored, like dc_topic.json): never logged

    def _update(self, keys: list[str], label: str, q: str, ctx: dict) -> dict:
        """Update mode: the latest rev of each matching ref, newest activity first, capped at 3 in the text."""
        want = _REV_IN_TEXT.search(q or "") if len(keys) == 1 else None
        items = []
        self.prime_mail(keys, ctx)
        for k in keys:
            recs = self._merge(k, ctx)
            if not recs:
                continue
            if want:
                rec = next((r for r in recs if r["rev_num"] == int(want.group(1))), None)
                if rec is None:
                    have = [f"Rev {r['rev'] or r['rev_num']}" for r in recs]
                    return self._result("ambiguous", D.rev_question(k, have), need="a revision that exists")
                items.append(self._named(rec, recs))
            else:
                items.append(T.latest(recs))
        floor = _dt.datetime.min.replace(tzinfo=DUBAI)

        def activity(r):
            stamps = [_dt.datetime.combine(d, _dt.time.min, DUBAI)
                      for d in (_date(r["sent"]), _date(r["returned"])) if d]
            stamps += [e["dt"] for e in (r["ev"]["sub"], r["ev"]["ret"]) if e and e["dt"] is not None]
            return max(stamps, default=floor)
        items.sort(key=lambda r: r["key"])
        items.sort(key=activity, reverse=True)
        ctx["list_label"] = label
        text = D.update(items, len(items), label, ctx["gmail"], self.consultant, self._vocab(ctx["rows"]))
        extra = {}
        if len(items) == 1:
            one = items[0]
            ctx["shown"] = {"key": one["key"], "rev": one["rev_num"], "label": label}
            recs = self._merge(one["key"], ctx)
            extra["facts"] = D.facts(one, self._timeline(one["key"], ctx).get(one["rev_num"], []),
                                     [r for r in recs if r["rev_num"] < one["rev_num"]], ctx["gmail"],
                                     self.consultant)
        return self._result("found" if len(items) == 1 else "multiple", text, ctx=ctx, mode="update",
                            matches=[self._public(r) for r in items[:D.MAX_UPDATE]], count=len(items), **extra)

    @staticmethod
    def _public(rec: dict) -> dict:
        """Structured match for the model: plain words only, no raw codes, no email text."""
        out = {"ref": rec["ref"], "rev": rec["rev"], "title": rec["title"],
               "submitted": rec["sent"] or None, "returned": rec["returned"] or None,
               "status": D.status_words(rec), "source": rec["source"]}
        if rec.get("withdrawn"):
            out["withdrawn"] = rec["withdrawn"]
        return out

    @staticmethod
    def _result(status: str, display: str, ctx: dict | None = None, need: str | None = None,
                tool: str = "dc_lookup", **extra) -> dict:
        out = {"tool": tool, "status": status, "display": display}
        if need:
            out["clarify"] = f"Ask the user for {need}."
        if ctx is not None:
            g = ctx["gmail"]
            last = g.get("last_sync")
            out["email_data"] = {"used": bool(g.get("fresh")),
                                 "last_updated": D.fmt_date(last.astimezone(DUBAI).date()) if last else None}
        out.update(extra)
        out["note"] = _note(status, bool(extra.get("closest")), "facts" in extra)
        return out


def _note(status: str, has_closest: bool, has_facts: bool) -> str:
    """How the model should use this result (see the responder prompt)."""
    if status == "not_found" and has_closest:
        return ("If an entry in `closest` plausibly matches what the user asked (the same thing in other words), "
                "call dc_lookup again with its `ref` before replying (at most 2 extra calls). Otherwise send "
                "the display text exactly as written.")
    if status == "ambiguous":
        return "Ask the user the one short question in `display`."
    if has_facts:
        return ("General question about this item: send the display text exactly as written. Specific question "
                "(a date, status, who, revision): answer it from `facts` only; say 'not logged' for anything "
                "missing.")
    return "Send the display text exactly as written."


