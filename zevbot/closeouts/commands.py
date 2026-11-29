"""WhatsApp commands of the closeout tracker, English and Arabic. Deterministic: no model.

    add SOR <ref> <short text>        أضف SOR <ref> <نص>        (NCR likewise; ملاحظة = SOR, عدم مطابقة = NCR)
    close <ref>                       أغلق <ref>
    list open                         قائمة المفتوحة

Only owner, admin and the HSE officer (the roles that hold the closeout tool, zevbot/roles.py) may use them; any other sender's
message is left to the normal route. "close <ref>" with a reference this tracker does not hold, and made of digits only, is also
left alone (it may be a gate pass word).

The reply texts are in the message catalogue (zevbot/messages.py, keys closeout.*); the command verbs are the patterns below.
"""
from __future__ import annotations

import re

from zevbot import roles as RL
from zevbot.closeouts import rules as R
from zevbot.closeouts.tracker import MAX_REF, Tracker, norm_ref
from zevbot.messages import msg

_DIG = "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹"
_REF = rf"(?P<ref>(?=[^\s]*[\d{_DIG}])[A-Za-z0-9{_DIG}][\w./-]{{0,{MAX_REF}}})"
_KIND = r"(?P<kind>sor|ncr|ملاحظة|ملاحظه|عدم\s+مطابقة|عدم\s+مطابقه)"
_POLITE = r"(?:\s+(?:please|pls|من\s+فضلك|لو\s+سمحت))?"
# the spec's verbs only: add / close (and their Arabic forms). A reference is a reference, not a bare number: "add SOR 3 workers
# without helmets" is a sentence, not item 3 (an ADD needs a letter, a hyphen, a dot or a slash in it)
_ADD_REF = rf"(?P<ref>(?=[^\s,:]*[\d{_DIG}])[A-Za-z][\w./-]{{0,{MAX_REF}}})"      # starts with a letter: SOR-12, HSE-3, N-7 (not 1.5m, 3/4, 2pm)
_ADD = re.compile(rf"^\s*(?:add|أضف|اضف|إضافة|اضافة)\s+{_KIND}\s+{_ADD_REF}[,:]?(?:\s+(?P<text>.+))?\s*$", re.I | re.S)
_CLOSE = re.compile(rf"^\s*(?:close|أغلق|اغلق|إغلاق|اغلاق)\s+(?:(?:sor|ncr|(?:ال)?ملاحظة|(?:ال)?ملاحظه)\s+)?{_REF}{_POLITE}\s*[.!]*\s*$",
                    re.I)
# "list open [items|closeouts]" only: "open NCRs", "list open SORs" are document-control questions (a list of the logged NCRs)
_LIST = re.compile(r"^\s*(?:(?:list|show)\s+open(?:\s+(?:items|closeouts?))?"
                   r"|(?:(?:ال)?قائمة|اعرض|عرض|اظهر|أظهر)\s+(?:البنود\s+|الملاحظات\s+)?(?:ال)?مفتوح(?:ة|ه|ات)?)\s*[?؟.!]*\s*$", re.I)


def _kind(word: str) -> str:
    w = re.sub(r"\s+", " ", word.strip()).lower()
    return "NCR" if w in ("ncr", "عدم مطابقة", "عدم مطابقه") else "SOR"


def parse(text: str | None) -> dict | None:
    """{'cmd': 'add', 'kind', 'ref', 'text'} | {'cmd': 'close', 'ref'} | {'cmd': 'list'}, else None."""
    t = (text or "").strip()
    if not t or len(t) > 600:
        return None
    m = _ADD.match(t)
    if m and not norm_ref(m.group("ref")).isdigit():
        return {"cmd": "add", "kind": _kind(m.group("kind")), "ref": norm_ref(m.group("ref")),
                "text": (m.group("text") or "").strip()}
    m = _CLOSE.match(t)
    if m:
        return {"cmd": "close", "ref": norm_ref(m.group("ref"))}
    if _LIST.match(t):
        return {"cmd": "list"}
    return None


def may_use(role) -> bool:
    return RL.is_tool_allowed(role, RL.CLOSEOUT_BUILD)


_OURS = re.compile(r"(?i)(sor|ncr|hse)")


def claims(cmd: dict | None) -> bool:
    """True when the desk answers this command for sure: an add or a list always; a CLOSE only for a SOR / NCR / HSE reference
    (anything else - MIR-0045, GP-1014, 2PM, 1014 - is a document-control or gate pass word unless the tracker holds it, and a held
    one is answered at intake). The router claims exactly these: it never takes a message the desk would decline."""
    return cmd is not None and (cmd["cmd"] != "close" or bool(_OURS.match(cmd["ref"])))


def error_text(lang: str = "en") -> str:
    return msg("closeout.error", lang)


# ---------------------------------------------------------------- texts
def _short(text: str, n: int = 40) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def span_text(kind: str, lang: str) -> str:
    """The time an item of this kind gets, from the same hours the rules use (profile closeouts.*): a SOR in working
    days when they are whole days, everything else in hours. The forms one / two / few / many serve Arabic."""
    hours = R.SOR_HOURS if kind == "SOR" else R.NCR_HOURS
    unit, n = ("days", hours // 24) if kind == "SOR" and hours % 24 == 0 else ("hours", hours)
    form = "one" if n == 1 else "two" if n == 2 else "few" if 3 <= n % 100 <= 10 else "many"
    return msg(f"closeout.span.{unit}.{form}", lang, n=n)


def added_text(item: dict, lang: str) -> str:
    text = msg("closeout.added", lang, kind=item["kind"], ref=item["ref"], due=R.due_label(item["due_at"], lang),
               span=span_text(item["kind"], lang))
    return f"{text} {msg('closeout.added_sor_tail', lang)}" if item["kind"] == "SOR" else text


def exists_text(item: dict, lang: str) -> str:
    return msg("closeout.exists", lang, kind=item["kind"], ref=item["ref"], due=R.due_label(item["due_at"], lang))


def closed_text(item: dict, lang: str) -> str:
    return msg("closeout.closed", lang, ref=item["ref"])


def already_closed_text(ref: str, lang: str) -> str:
    return msg("closeout.already_closed", lang, ref=ref)


def unknown_text(ref: str, lang: str) -> str:
    return msg("closeout.unknown", lang, ref=ref)


def bad_ref_text(lang: str) -> str:
    return msg("closeout.bad_ref", lang)


def list_text(items: list[dict], now, lang: str, limit: int = 12) -> str:
    """A compact list, most overdue first: '1. NCR *REF* · due Tue 18 Nov 09:30 · overdue 2 d · short text'."""
    if not items:
        return msg("closeout.list_empty", lang)
    lines = [msg("closeout.list_head", lang, count=len(items))]
    for i, it in enumerate(items[:limit], 1):
        over = R.overdue_by(it, now)
        days = over.days if over.days else None
        flag = ""
        if over.total_seconds() > 0:
            flag = " · " + (msg("closeout.overdue_days", lang, days=days) if days else msg("closeout.overdue", lang))
        txt = _short(it.get("text", ""))
        lines.append(f"{i}. {it['kind']} *{it['ref']}* · {R.due_label(it['due_at'], lang)}{flag}" + (f" · {txt}" if txt else ""))
    if len(items) > limit:
        lines.append(f"+{len(items) - limit} …")
    return "\n".join(lines)


# ---------------------------------------------------------------- the handler
def handle(tracker: Tracker, role, text: str, lang: str = "en", by: str = "", at: float | None = None) -> str | None:
    """The reply to a closeout command from an allowed role, or None when the message is not one (it goes on as before)."""
    if not may_use(role):
        return None
    cmd = parse(text)
    if cmd is None:
        return None
    lang = "ar" if lang == "ar" else "en"
    if cmd["cmd"] == "add":
        status, item = tracker.add(cmd["kind"], cmd["ref"], cmd["text"], by, at)
        if status == "bad_ref":
            return bad_ref_text(lang)
        return added_text(item, lang) if status == "added" else exists_text(item, lang)
    if cmd["cmd"] == "close":
        status, item = tracker.close(cmd["ref"])
        if status == "unknown":
            if not _OURS.match(cmd["ref"]):          # MIR-0045, GP-1014, 2PM, 1014: a DC / gate pass word, not ours
                return None
            return unknown_text(cmd["ref"], lang)
        return closed_text(item, lang) if status == "closed" else already_closed_text(item["ref"], lang)
    items = tracker.open_items()
    return list_text(items, tracker.clock(), lang)
