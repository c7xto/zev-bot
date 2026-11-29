"""WhatsApp questions about submittals (Phase 2), in English and Arabic: parse the question, render the answer.

Pure functions over the results of zevbot.dc.submittals.SubmittalTracker (no I/O except AskMemory). Every sentence
states only what the result holds; an unknown stays unknown. Style as zevbot.dc.answers: the verdict first, a compact
list (8 lines), "Send LIST for all N" when there is more; refs, codes and dates stay Latin in Arabic.

Questions (parse -> Ask):
  pending   "what's pending with the consultant", "pending with the consultant over 14 days", "overdue submittals",
            "ايش المعلق عند الاستشاري اكثر من 14 يوم"
  returned  "what came back today / this week", "any returns yesterday"
  rejected  "what was rejected this week"
  approved  "what was approved this week"
A question with a document reference, a yes/no question and anything without the cues is NOT parsed (None): the
existing dc_lookup path answers those.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from zevbot import housestyle as HS
from zevbot import profile as P
from zevbot.dc import display as D

MAX_LINES = 8
LIST_LINES = 25                       # LIST: as many as fit the message cap, never more than this
LIST_OFFER_MIN = MAX_LINES
TTL_S = 900.0

_AR = re.compile(r"[؀-ۿ]")
_TASHKEEL = re.compile(r"[ً-ْـ]")
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def is_arabic(text: str) -> bool:
    return bool(_AR.search(text or ""))


def _norm_ar(t: str) -> str:
    """Arabic spelling variants folded so one pattern matches them: alef forms, ya / alef maqsura, ta marbuta."""
    t = _TASHKEEL.sub("", t).translate(_AR_DIGITS)
    return t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")


# ---------------------------------------------------------------- parsing
@dataclass(frozen=True)
class Ask:
    kind: str                    # pending | returned | rejected | approved | submitted | overview
    lang: str                    # en | ar
    min_days: int = 0            # pending: older than this many days (0 = every open item)
    start: str = ""              # returned / rejected / approved / submitted: ISO window
    end: str = ""
    period: str = ""             # today | yesterday | this_week | last_week | days:N | this_month | since:YYYY-MM-DD
    types: str = ""              # overview: "SD,MAT" (empty = every submittal type)

    def to_json(self) -> dict:
        return {k: getattr(self, k) for k in ("kind", "lang", "min_days", "start", "end", "period", "types")}

    @staticmethod
    def from_json(d: dict) -> "Ask | None":
        try:
            return Ask(str(d["kind"]), str(d["lang"]), int(d.get("min_days") or 0), str(d.get("start") or ""),
                       str(d.get("end") or ""), str(d.get("period") or ""), str(d.get("types") or ""))
        except (KeyError, TypeError, ValueError):
            return None


# English cues. A list question names no topic: after the cue words below are removed, NOTHING may be left
# ("what was approved this week" is a list question; "was the MS ever approved by the consultant", "driver returned
# yesterday with the scaffolding", "I am with the consultant now" are not). Fable review of f69aa81.
_DOC_EN = r"(?:submittals?|submissions?|documents?|docs|drawings?|rfis?|ncrs?|mirs?|wirs?|prequal\w*)"
# the consultant's names come from the profile: a regex fragment (English), plain words (OK list, "sent to ..."), Arabic words
_CONSULTANT_RX = P.get_str("project.consultant_rx_en")
_CONSULTANT_ALT = "|".join(P.rx_literal(w) for w in P.get_strs("project.consultant_words"))
_REGISTER_ALT = "|".join(P.rx_literal(w) for w in P.get_strs("project.register_words_en"))   # the project word in "status of the <x>"
_CONSULTANT_EN = r"(?:the\s+)?(?:consultants?|" + _CONSULTANT_RX + ")"
_PENDING_WORDS_EN = (r"(?:pending|outstanding|overdue|delayed|still\s+open|"
                     r"not\s+(?:yet\s+)?(?:returned|replied|reviewed|back|responded))")
_EN_PENDING = [
    re.compile(rf"\b{_PENDING_WORDS_EN}\b.{{0,40}}\b(?:with|at|from|by)\s+{_CONSULTANT_EN}\b", re.I),
    re.compile(rf"\b(?:consultants?|{_CONSULTANT_RX})\b.{{0,40}}\b{_PENDING_WORDS_EN}\b", re.I),
    re.compile(rf"\b{_DOC_EN}\b.{{0,30}}\b(?:with|at)\s+{_CONSULTANT_EN}\b", re.I),
    re.compile(rf"\boverdue\s+{_DOC_EN}\b", re.I),
    re.compile(rf"\b(?:pending|outstanding|open)\s+{_DOC_EN}\b.{{0,30}}(?:over|older than|more than|>)\s*\d", re.I),
]
_EN_DAYS = re.compile(
    r"(?:>\s*=?|\b(?:more\s+than|over|older\s+than|longer\s+than|exceeding|beyond|above|for\s+more\s+than))\s*"
    r"(\d{1,3}|an?|one|two|three|four)\s*(days?|d\b|weeks?|wks?|months?)"
    r"|\b(\d{1,3})\s*\+\s*(days?|weeks?)|\b(\d{1,3})\s*(days?|weeks?)\s*(?:or\s+more|plus)", re.I)
_WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4}
_UNIT = {"d": 1, "day": 1, "days": 1, "w": 7, "wk": 7, "wks": 7, "week": 7, "weeks": 7, "month": 30, "months": 30}

_EN_PERIOD = [
    (re.compile(r"\btoday\b|\bthis\s+morning\b|\bso\s+far\b", re.I), "today"),
    (re.compile(r"\byesterday\b", re.I), "yesterday"),
    (re.compile(r"\bin\s+the\s+last\s+week\b|\bpast\s+week\b|\blast\s+7\s+days\b", re.I), "days7"),
    (re.compile(r"\blast\s+week\b|\bprevious\s+week\b", re.I), "last_week"),
    (re.compile(r"\bthis\s+week\b|\bthis\s+wk\b", re.I), "this_week"),
    (re.compile(r"\bthis\s+month\b", re.I), "this_month"),
    (re.compile(r"\b(?:last|past|previous)\s+(\d{1,3})\s+days?\b", re.I), "days"),
]
_EN_RETURNED = re.compile(r"\b(?:returned|returns?|replies|replied|responses?|responded|reverted)\b"
                          r"|\b(?:came|come|comes|coming|got|get|gets)\s+back\b", re.I)
_EN_REJECTED = re.compile(r"\b(?:rejected|rejections?|not\s+approved|declined|disapproved)\b", re.I)
_EN_APPROVED = re.compile(r"\b(?:approved|approvals?|accepted)\b", re.I)
_EN_YESNO = re.compile(r"^\W*(?:is|are|was|were|did|do|does|has|have|had)\b(?!\s+(?:anything|any|something)\b)", re.I)
# a return / rejection / approval question must look like a list request: a wh-word or "any(thing)" first, or name
# documents / the consultant. "approved today" or "returned today" alone is a status line, not a question.
_EN_LIST_SHAPE = re.compile(r"^\W*(?:what|whats|which|any|anything|how\s+many|list|show|give|tell)\b"
                            r"|^\W*(?:did|has|have|was|were)\s+(?:anything|any)\b", re.I)
_EN_NOUN = re.compile(rf"\b{_DOC_EN}\b|\b(?:consultants?|{_CONSULTANT_RX})\b", re.I)
_EN_OK = frozenset("""
what whats which any anything something everything did does do has have had is are was were been be being the a an of to
for from by with at in on this that these those all me us show list give tell please pls kindly how many much one
ones two three four there still yet not no so far got get gets came come comes coming back just finally more than over
older longer exceeding beyond above or plus and days day d weeks week wk wks months month last past previous today
yesterday morning now pending outstanding overdue delayed open returned returns return replies replied reply responses
response responded reverted rejected rejection rejections declined disapproved approved approval approvals accepted
consultant consultants submittal submittals submission submissions document documents docs drawing drawings
rfi rfis ncr ncrs mir mirs wir wirs prequalification prequalifications prequal reviewed review under s
""".split()) \
    | frozenset(P.get_strs("project.consultant_words_en"))

# Arabic cues (spelling folded by _norm_ar first). The same leftover rule applies.
_AR_CONSULTANT = (r"(?:الاستشاري|الاستشاريين|استشاري|المستشار|"
                  + "|".join(P.rx_literal(w) for w in P.get_strs("project.consultant_words_ar")) + ")")
_AR_PENDING_WORDS = (r"(?:معلق|المعلق|معلقه|المعلقه|متاخر|المتاخر|متاخره|المتاخره|بدون رد|ما ردوا|ما رد|لم يرد|لم ترجع|"
                     r"ما رجع|ما رجعت|لم يرجع)")
_AR_QWORD = r"(?:ايش|شو|وش|ايه|ماذا|كم|اي)"
_AR_PENDING = [
    re.compile(rf"{_AR_PENDING_WORDS}.{{0,40}}{_AR_CONSULTANT}"),
    re.compile(rf"{_AR_CONSULTANT}.{{0,40}}{_AR_PENDING_WORDS}"),
    re.compile(r"(?:المتاخره|المتاخر|معلقه|المعلقه|المعلق)\s+(?:اكثر|اقدم)"),
    re.compile(rf"(?<!\S){_AR_QWORD}(?!\S).{{0,20}}(?:عند|لدى)\s+{_AR_CONSULTANT}"),
]
_AR_DAYS = re.compile(r"(?:اكثر\s+من|اقدم\s+من|فوق|تتجاوز|اكتر\s+من|>)\s*(\d{1,3}|اسبوعين|اسبوع|شهر|شهرين)\s*"
                      r"(يوم|ايام|اسبوع|اسابيع|شهر|شهور)?")
_AR_PERIOD = [
    (re.compile(r"الاسبوع\s+(?:الماضي|اللي\s+فات|السابق|الفايت)|الاسبوع\s+الي\s+فات"), "last_week"),
    (re.compile(r"(?:هذا|هاذا|هذه)\s*(?:ال)?اسبوع|هالاسبوع"), "this_week"),
    (re.compile(r"(?:هذا|هذه)\s*(?:ال)?شهر|هالشهر"), "this_month"),
    (re.compile(r"(?:البارحه|امس|مبارح|الامس)"), "yesterday"),
    (re.compile(r"(?:اليوم|هاليوم)"), "today"),
    (re.compile(r"(?:اخر|خلال)\s*(\d{1,3})\s*(?:يوم|ايام)"), "days"),
]
_W = r"(?<![؀-ۿ])"               # an Arabic word starts here (no Arabic letter just before it)
_AR_RETURNED = re.compile(_W + r"(?:رجع|رجعت|رجعوا|ارجعوا|رجعوه|ردوا|رد|ردود|مرتجع|ارجاع)(?![؀-ۿ])|وصل\s*رد|وصلنا\s*رد")
_AR_REJECTED = re.compile(_W + r"(?:مرفوض|المرفوض|مرفوضه|المرفوضه|رفض|رفضوا|رفضوه|انرفض|انرفضت)(?![؀-ۿ])|غير\s+معتمد")
_AR_APPROVED = re.compile(_W + r"(?:معتمد|المعتمد|معتمده|المعتمده|اعتمد|اعتمدوا|اعتمدوه|انعتمد)(?![؀-ۿ])")
_AR_YESNO = re.compile(r"^\W*هل(?![؀-ۿ])")
_AR_ANY = re.compile(_W + r"(?:شي|شيء|اي|ايش|فيه|في)(?![؀-ۿ])")   # "هل رجع شي اليوم" asks for a list
_AR_LIST_SHAPE = re.compile(_W + _AR_QWORD + r"(?![؀-ۿ])|" + _W + r"(?:اللي|الي)(?![؀-ۿ])|" + _AR_CONSULTANT
                            + r"|المستندات|مستندات|التقديمات|السبمتل")
_AR_OK = frozenset(_norm_ar(w) for w in """
ايش شو وش ايه اي ما ماذا كم هل في فيه شي شيء اللي الي الذي التي عند لدى مع من على الى عن اليوم هاليوم امس البارحه الامس
مبارح هذا هذه هاذا هالاسبوع الاسبوع اسبوع اسبوعين الشهر شهر شهرين هالشهر الماضي فات الفايت السابق اخر خلال يوم ايام اكثر اكتر
اقدم فوق تتجاوز الاستشاري الاستشاريين استشاري المستشار المعلق المعلقه معلق معلقه المتاخر المتاخره متاخر متاخره
بدون لم لسا لسه زال مازال باقي يرجع ترجع يرد ترد يردوا رجع رجعت رجعوا ارجعوا رجعوه ردوا رد ردود الرد وصل وصلنا وصلت مرتجع
المرتجع ارجاع مرفوض المرفوض المرفوضه مرفوضه رفض رفضوا انرفض انرفضت رفضوه معتمد المعتمد المعتمده معتمده اعتمد اعتمدوا اعتمدوه
انعتمد غير المستندات مستندات المستند مستند التقديمات تقديمات السبمتل سبمتل كل الكل كلها جميع اعرض عطني ابي ابغي ابغى قائمه
القائمه لي لنا
""".split() + list(P.get_strs("project.consultant_words_ar")))


# Overview ("overall status / summary / where do we stand on the park") and period submissions ("what was submitted
# this week / today / this month / since 1 Nov"): director questions (director test #3, #4). Both are checked FIRST
# but step aside whenever the text also carries another kind's cue (pending, returned, rejected, approved, a period
# for an overview), a type the tracker does not cover (NCR / MIR / WIR), a future tense or a plain statement
# (Fable review of the D-B lane).
_EN_OVERVIEW_STRONG = re.compile(r"\b(?:overall|overview|summary|summari[sz]e|big\s+picture|dashboard)\b"
                                 r"|\bstatus\s+of\s+(?:all\s+(?:the\s+)?|the\s+)?(?:" + _REGISTER_ALT + r"|project)\b"
                                 r"|\bstatus\s+of\s+all\s+(?:the\s+)?submittals\b", re.I)
# "how are we doing" / "where do we stand" are small talk unless the register is named
_EN_OVERVIEW_WEAK = re.compile(r"\bwhere\s+do\s+we\s+stand\b|\bhow\s+are\s+we\s+doing\b", re.I)
_EN_REGISTER = re.compile(r"\b(?:" + _REGISTER_ALT + r"|project|submittals?|submissions?|documents?|register|shop\s+drawings?|"
                          r"materials?|method\s+statements?|rfis?)\b", re.I)
_EN_TYPE_WORDS = [(re.compile(r"\bshop\s+drawings?\b|\bdrawings?\b|\bsds?\b", re.I), "SD"),
                  (re.compile(r"\bmaterials?\b|\bmats?\b", re.I), "MAT"),
                  (re.compile(r"\bmethod\s+statements?\b|\bms\b", re.I), "MS"),
                  (re.compile(r"\btechnical(?:\s+submittals?)?\b|\btecs?\b", re.I), "TEC"),
                  (re.compile(r"\bpre[-\s]?qual\w*\b|\bprqs?\b", re.I), "PRQ"),
                  (re.compile(r"\brfis?\b", re.I), "RFI"),
                  (re.compile(r"\bsamples?\b", re.I), "SAM")]
_EN_UNTRACKED = re.compile(r"\b(?:ncrs?|mirs?|wirs?|sors?|wfis?|inspections?|non-?conformanc\w*)\b", re.I)
_EN_OVERVIEW_OK = _EN_OK | frozenset("""
overall overview summary summarise summarize big picture dashboard where we stand how doing project status current
currently our total totals state site shop materials material method statements statement technical tec tecs sd
sds mat mats ms prq prqs pre qual samples sample give quick going things register
""".split()) \
    | frozenset(P.get_strs("project.site_words_en")) | frozenset(P.get_strs("project.register_words_en"))
_EN_SUBMITTED = re.compile(r"\b(?:submitted|submit|sent\s+to\s+(?:the\s+)?(?:consultants?|" + _CONSULTANT_ALT + r"))\b", re.I)
# "what to submit today", "what do we have to submit this week", "to be submitted": a plan, not a fact in the log
_EN_FUTURE = re.compile(r"\b(?:to|will|shall|need|needs|should|must|going|have\s+to|has\s+to|planned|plan|due)\s+"
                        r"(?:be\s+)?submit", re.I)
_EN_PENDING_CUE = re.compile(rf"\b{_PENDING_WORDS_EN}\b|\bstill\s+(?:with|at)\b|\b(?:with|at)\s+{_CONSULTANT_EN}\b",
                             re.I)
_EN_SINCE = re.compile(r"\bsince\s+(?:(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
                       r"(?:\s+(\d{4}|\d{2}))?|(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{4}|\d{2}))?)(?![/.\-]?\d)", re.I)
_EN_SINCE_PERIOD = re.compile(r"\bsince\s+(yesterday|last\s+week|the\s+start\s+of\s+(?:the\s+)?(?:week|month)|"
                              r"monday|this\s+week|this\s+month|the\s+1st)\b", re.I)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
                                      1)}
# "what was NOT submitted" asks the opposite: never answered with what was submitted (Fable round 2)
_EN_NEGATION = re.compile(r"\b(?:not|never|no|yet\s+to)\b|n't\b", re.I)
_AR_NEGATION = re.compile(_W + r"(?:ما|لم|مش|مو|ماتم|بعد\s+ما)(?![؀-ۿ])")
# a "submitted" question needs a real question shape: a wh-word or any(thing) first. A document noun alone is not one
# ("we submitted the drawings today", "please submit the drawings today"), and bare "submit" needs "did":
# "what did we submit" is the past, "what do we submit today" is a plan.
_EN_SUBMIT_PRESENT = re.compile(r"\bsubmit\b", re.I)
_EN_SUBMIT_PAST = re.compile(r"\b(?:submitted|sent)\b|\bdid\b[^?]*\bsubmit\b", re.I)
_AR_SUB_SHAPE = re.compile(_W + r"(?:ايش|شو|وش|ايه|ماذا|كم|اي|اللي|الي|شي|شيء|هل)(?![؀-ۿ])")
_AR_SINCE_PERIOD = re.compile(r"(?:منذ|من)\s+(امس|الامس|البارح|الاسبوع\s+الماضي|الاسبوع\s+اللي\s+فات|بدايه\s+الاسبوع"
                              r"|بدايه\s+الشهر|اول\s+الشهر)(?![؀-ۿ])")
_AR_SINCE_WORD = {"امس": "yesterday", "الامس": "yesterday", "البارح": "yesterday"}
_EN_SUBMITTED_OK = _EN_OK | frozenset("""
submitted submit sent we since jan january feb february mar march apr april may jun june jul july aug august sep sept
september oct october nov november dec december st nd rd th shop materials material method statements statement
technical samples sample monday start
""".split())

_AR_OVERVIEW_STRONG = re.compile(r"الوضع\s+العام|ملخص|الصوره\s+العامه|نظره\s+عامه|الحاله\s+العامه")
_AR_OVERVIEW_WEAK = re.compile(r"وين\s+وصلنا|كيف\s+الوضع|ايش\s+الوضع|شو\s+الوضع|وش\s+الوضع")
_AR_REGISTER = re.compile(r"المشروع|الحديقه|البارك|المستندات|التقديمات|مخطط|مواد|استفسار|السبمتل")
_AR_TYPE_WORDS = [(re.compile(r"مخطط|شوب\s*دروينج"), "SD"), (re.compile(r"مواد"), "MAT"),
                  (re.compile(r"طرق\s+التنفيذ|طريقه\s+العمل|ميثود"), "MS"), (re.compile(r"استفسار|rfi", re.I), "RFI")]
_AR_UNTRACKED = re.compile(r"عدم\s+مطابقه|طلب\s+فحص|طلبات\s+الفحص|ncr|mir|wir", re.I)
_AR_OVERVIEW_OK = _AR_OK | frozenset(_norm_ar(w) for w in """
الوضع العام ملخص الصوره العامه نظره عامه وين وصلنا كيف الحاله المشروع الحديقه البارك حق تبع للمستندات للتقديمات
المخططات مخططات المخطط مخطط شوب دروينج المواد مواد طرق التنفيذ طريقه العمل ميثود الاستفسارات استفسارات استفسار
عطني ابي اعطني الحين حاليا للمخططات للمواد للاستفسارات لطرق
""".split())
_AR_SUBMITTED = re.compile(_W + r"(?:انقدم|انقدمت|تقدم|قدمنا|قدمناه|قدمناها|المقدم|المقدمه|مقدم|مقدمه|ارسلنا|انرسل|انرسلت|سلمنا"
                           r"|المرسل|المرسله)(?![؀-ۿ])|تم\s+تقديم|تم\s+ارسال")
_AR_FUTURE = re.compile(r"(?:لازم|يجب|بنقدم|راح\s+نقدم|نبي\s+نقدم|سنقدم|المفروض)")
_AR_PENDING_CUE = re.compile(_AR_PENDING_WORDS + r"|(?:عند|لدى)\s+" + _AR_CONSULTANT)
_AR_SINCE = re.compile(r"(?:منذ|من\s+تاريخ|من\s+يوم)\s*(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{4}|\d{2}))?(?![/.\-]?\d)")
_AR_SUBMITTED_OK = _AR_OK | frozenset(_norm_ar(w) for w in """
انقدم انقدمت تقدم قدمنا قدمناه قدمناها المقدم المقدمه مقدم مقدمه ارسلنا انرسل انرسلت سلمنا المرسل المرسله تم تقديم ارسال
منذ تاريخ يوم المخططات مخططات المخطط مخطط المواد مواد ماده الماده استفسار استفسارات الاستفسارات
تقديمه تقديمها تقديمهم ارساله ارسالها للمخططات للمواد امس الامس البارح الاسبوع الماضي فات بدايه الشهر اول
""".split())


def _leftover_en(t: str, ok=None) -> bool:
    """True when the text names something beyond the cue words (a topic, a person, a truck): not a list question."""
    ok = _EN_OK if ok is None else ok
    return any(w not in ok for w in re.findall(r"[a-z]+", t.lower()))


def _leftover_ar(t: str, ok=None, ok_en=None) -> bool:
    ok = _AR_OK if ok is None else ok
    t = re.sub(r"[،؛؟٪٫٬]", " ", t)                 # Arabic punctuation sits inside the Arabic block: not a word
    for w in re.findall(r"[؀-ۿ]+", t):
        if w not in ok and not (w.startswith("و") and len(w) > 2 and w[1:] in ok):
            return True
    return _leftover_en(re.sub(r"[؀-ۿ]+", " ", t), ok_en)


def _days_from(num: str, unit: str | None) -> int:
    n = _WORDNUM.get(num.lower()) if num and not num.isdigit() else int(num)
    mult = _UNIT.get((unit or "days").lower().rstrip("."), 1)
    return max(0, (n or 0) * mult)


def _period_window(period: str, n: int, today: _dt.date) -> tuple[_dt.date, _dt.date]:
    """The Dubai working-week convention: a week starts on Monday. 'last N days' = the N days up to and including
    today."""
    if period == "today":
        return today, today
    if period == "yesterday":
        y = today - _dt.timedelta(days=1)
        return y, y
    monday = today - _dt.timedelta(days=today.weekday())
    if period == "this_week":
        return monday, today
    if period == "last_week":
        return monday - _dt.timedelta(days=7), monday - _dt.timedelta(days=1)
    if period == "this_month":
        return today.replace(day=1), today
    return today - _dt.timedelta(days=max(n, 1) - 1), today


def parse(text: str, today: _dt.date) -> Ask | None:
    """The question as an Ask, or None when it is not one of the submittal-list questions (the existing lookup
    answers it): a document reference, a yes/no question, a topic word, no list cue."""
    t = " ".join((text or "").split())
    if not t or len(t) > 220:
        return None
    from zevbot.dc.numbers import extract_numbers
    from zevbot.dc.refs import parse_refs
    if parse_refs(t) or extract_numbers(t):   # a reference, or an item number ("submittal 12 returned today?")
        return None                           # is a question about one item: dc_lookup answers it (zevbot.dc.numbers)
    types_en = _types_in(t, _EN_TYPE_WORDS)   # read before "material submittals" is folded into "submittals"
    t = re.sub(r"\bmaterial\s+(?=submittals?\b)", "", t, flags=re.I)    # "material submittals" = submittals
    return _parse_ar(_norm_ar(t), today) if is_arabic(t) else _parse_en(t, today, types_en)


def _window(kind: str, lang: str, period: str, n: int, today: _dt.date, **kw) -> Ask:
    s, e = _period_window(period, n, today)
    return Ask(kind, lang, 0, s.isoformat(), e.isoformat(), period if period != "days" else f"days:{n}", **kw)


def _past(d: _dt.date, written_year: bool, today: _dt.date) -> _dt.date | None:
    """A "since" date: no year written and after today = last year's; a written year in the future = no answer;
    29 Feb of a year that has none = no answer (never a crash)."""
    if d > today and not written_year:
        try:
            d = d.replace(year=d.year - 1)        # "since 20 Dec" asked in January: last December
        except ValueError:
            return None
    return d if d <= today else None


def _since(m, today: _dt.date) -> _dt.date | None:
    """The date of a "since <date>" match (day + month name [+ year], or d/m[/y]); None when not a real past date."""
    try:
        if m.group(1):
            year = m.group(3)
            y = int(year) if year else today.year
            d = _dt.date(y + 2000 if y < 100 else y, _MONTHS[m.group(2).lower()[:3]], int(m.group(1)))
        else:
            year = m.group(6)
            y = int(year) if year else today.year
            d = _dt.date(y + 2000 if y < 100 else y, int(m.group(5)), int(m.group(4)))
    except (ValueError, KeyError):
        return None
    return _past(d, bool(year), today)


def _since_period(word: str, today: _dt.date) -> _dt.date:
    """'since yesterday' = from yesterday up to today (not yesterday only); 'since last week' = from last Monday."""
    w = " ".join(word.lower().split())
    monday = today - _dt.timedelta(days=today.weekday())
    if w == "yesterday":
        return today - _dt.timedelta(days=1)
    if w == "last week":
        return monday - _dt.timedelta(days=7)
    if w in ("monday", "this week") or w.endswith("week"):
        return monday
    return today.replace(day=1)                   # this month, the start of the month, the 1st


def _types_in(t: str, table) -> str:
    return ",".join(dict.fromkeys(code for rx, code in table if rx.search(t)))


def _submitted_ask(lang: str, t: str, today: _dt.date, types: str, periods, since_rx) -> Ask | None:
    """The window of a "submitted" question: since <date>, since <period word>, or a period."""
    mp = (_EN_SINCE_PERIOD if lang == "en" else _AR_SINCE_PERIOD).search(t)
    if mp:
        w = mp.group(1)
        if lang == "ar":
            w = _AR_SINCE_WORD.get(w) or ("last week" if "الماضي" in w or "فات" in w
                                          else "this week" if "الاسبوع" in w else "this month")
        d = _since_period(w, today)
        return Ask("submitted", lang, 0, d.isoformat(), today.isoformat(), f"since:{d.isoformat()}", types)
    m = since_rx.search(t)
    if m:
        if lang == "en":
            d = _since(m, today)
        else:
            try:
                y = int(m.group(3)) if m.group(3) else today.year
                d = _past(_dt.date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1))), bool(m.group(3)),
                          today)
            except ValueError:
                d = None
        return Ask("submitted", lang, 0, d.isoformat(), today.isoformat(), f"since:{d.isoformat()}", types) if d \
            else None
    for rx, p in periods:
        m2 = rx.search(t)
        if m2:
            n = int(m2.group(1)) if p == "days" else 7 if p == "days7" else 0
            return _window("submitted", lang, "days" if p == "days7" else p, n, today, types=types)
    return None


def _submitted_or_overview_en(t: str, today: _dt.date, types: str = "") -> Ask | None:
    """Director questions: the overview and "submitted in a period". The same rules as the other kinds (no yes/no
    question, no topic word left over, a list shape), and each steps aside when another kind's cue is present."""
    if _EN_YESNO.match(t) or _EN_UNTRACKED.search(t):
        return None
    other_kind = (_EN_REJECTED.search(t) or _EN_RETURNED.search(t) or _EN_APPROVED.search(t)
                  or _EN_PENDING_CUE.search(t) or _EN_SUBMITTED.search(t))
    has_period = any(rx.search(t) for rx, _p in _EN_PERIOD) or _EN_SINCE.search(t) or _EN_SINCE_PERIOD.search(t)
    overview = _EN_OVERVIEW_STRONG.search(t) or (_EN_OVERVIEW_WEAK.search(t) and _EN_REGISTER.search(t))
    if overview and not other_kind and not has_period and not _EN_DAYS.search(t) and not _EN_NEGATION.search(t) \
            and not _leftover_en(t, _EN_OVERVIEW_OK):
        return Ask("overview", "en", types=types)
    if not _EN_SUBMITTED.search(t) or _EN_FUTURE.search(t) or _EN_PENDING_CUE.search(t) or _EN_NEGATION.search(t):
        return None
    if _EN_SUBMIT_PRESENT.search(t) and not _EN_SUBMIT_PAST.search(t):
        return None                               # "what do we submit today" is a plan
    if _EN_REJECTED.search(t) or _EN_RETURNED.search(t) or re.search(r"\bapproved\b", t, re.I):
        return None
    if _leftover_en(t, _EN_SUBMITTED_OK) or not _EN_LIST_SHAPE.search(t):
        return None                               # "we submitted the drawings today" is a statement, not a question
    return _submitted_ask("en", t, today, types, _EN_PERIOD, _EN_SINCE)


def _parse_en(t: str, today: _dt.date, types: str = "") -> Ask | None:
    director = _submitted_or_overview_en(t, today, types)
    if director is not None:
        return director
    if _EN_YESNO.match(t) or _leftover_en(t):
        return None
    period, n = next(((p, int(m.group(1)) if p == "days" else 7 if p == "days7" else 0)
                      for rx, p in _EN_PERIOD for m in [rx.search(t)] if m), (None, 0))
    if period == "days7":
        period = "days"
    if period and (_EN_LIST_SHAPE.search(t) or _EN_NOUN.search(t)):
        for kind, rx in (("rejected", _EN_REJECTED), ("approved", _EN_APPROVED), ("returned", _EN_RETURNED)):
            if rx.search(t):
                return _window(kind, "en", period, n, today)
    if any(rx.search(t) for rx in _EN_PENDING):
        m = _EN_DAYS.search(t)
        days = 0
        if m:
            days = _days_from(m.group(1), m.group(2)) if m.group(1) else _days_from(m.group(3) or m.group(5),
                                                                                    m.group(4) or m.group(6))
        return Ask("pending", "en", days)
    return None


def _submitted_or_overview_ar(t: str, today: _dt.date) -> Ask | None:
    if (_AR_YESNO.match(t) and not _AR_ANY.search(t)) or _AR_UNTRACKED.search(t):
        return None
    bare = re.sub(r"(?<![؀-ۿ])و(?=[؀-ۿ]{2,})", "", t)    # "والمعتمد" is "and approved": the cue still counts
    other_kind = (_AR_REJECTED.search(bare) or _AR_RETURNED.search(bare) or _AR_APPROVED.search(bare)
                  or _AR_PENDING_CUE.search(bare) or _AR_SUBMITTED.search(bare))
    has_period = any(rx.search(t) for rx, _p in _AR_PERIOD) or _AR_SINCE.search(t) or _AR_SINCE_PERIOD.search(t)
    types = _types_in(t, _AR_TYPE_WORDS + _EN_TYPE_WORDS)    # "ملخص materials" names a type too
    negated = _AR_NEGATION.search(t) or _EN_NEGATION.search(re.sub(r"[؀-ۿ]+", " ", t))
    overview = _AR_OVERVIEW_STRONG.search(t) or (_AR_OVERVIEW_WEAK.search(t) and _AR_REGISTER.search(t))
    if overview and not other_kind and not has_period and not negated and not _AR_DAYS.search(t) \
            and not _EN_DAYS.search(t) and not _leftover_ar(t, _AR_OVERVIEW_OK, _EN_OVERVIEW_OK):
        return Ask("overview", "ar", types=types)
    if not _AR_SUBMITTED.search(bare) or _AR_FUTURE.search(t) or _AR_PENDING_CUE.search(bare) or negated:
        return None
    if _AR_REJECTED.search(bare) or _AR_RETURNED.search(bare) or _AR_APPROVED.search(bare):
        return None
    if _leftover_ar(t, _AR_SUBMITTED_OK, _EN_SUBMITTED_OK):
        return None
    if not _AR_SUB_SHAPE.search(bare):
        return None                               # "قدمنا المستندات اليوم" is a statement, not a question
    return _submitted_ask("ar", t, today, types, _AR_PERIOD, _AR_SINCE)


def _parse_ar(t: str, today: _dt.date) -> Ask | None:
    director = _submitted_or_overview_ar(t, today)
    if director is not None:
        return director
    if (_AR_YESNO.match(t) and not _AR_ANY.search(t)) or _leftover_ar(t):
        return None
    period, n = None, 0
    for rx, p in _AR_PERIOD:
        m = rx.search(t)
        if m:
            period, n = p, (int(m.group(1)) if p == "days" else 0)
            break
    if period and (_AR_LIST_SHAPE.search(t) or _AR_ANY.search(t) or _EN_NOUN.search(t)):
        for kind, rx in (("rejected", _AR_REJECTED), ("approved", _AR_APPROVED), ("returned", _AR_RETURNED)):
            if rx.search(t):
                return _window(kind, "ar", period, n, today)
    if any(rx.search(t) for rx in _AR_PENDING):
        m = _AR_DAYS.search(t)
        days = 0
        if m:
            g, unit = m.group(1), m.group(2)
            words = {"اسبوعين": 14, "اسبوع": 7, "شهر": 30, "شهرين": 60}
            days = words[g] if g in words else _days_from(g, {"ايام": "days", "يوم": "days", "اسبوع": "weeks",
                                                               "اسابيع": "weeks", "شهر": "months",
                                                               "شهور": "months"}.get(unit or "", "days"))
        return Ask("pending", "ar", days)
    return None


# ---------------------------------------------------------------- phrases (cards: zevbot/housestyle.py)
EN = {
    "l_note": "Note", "l_summary": "Summary", "l_mail": "Mail", "l_source": "Source", "l_counted": "Counted",
    "foot_status": "Send a reference for the full status.",
    "foot_overview": "Ask for one type or status, e.g. 'shop drawings under review'.",
    "plus_more": "+{k} more",
    "pend_head": "{n} item{s} with {who}{span}",
    "pend_none": "Nothing with {who}{span}",
    "span": " over {d} days",
    "pend_val": "{rev}{title} — {days} days (since {since})",
    "pend_more": "Oldest {shown} of {n} shown. Send LIST for all {n}.",
    "pend_more_full": "Oldest {shown} of {n} shown (the message is full). Narrow it: pending over 30 days.",
    "ahead": "{k} more {verb} returned or replaced by email; MASTER LOGS not updated",
    "look": ("look", "looks"),
    "upcoming": "{n} more {are} dated {when} (upcoming).",
    "are": ("is", "are"),
    "unclear_only": "{n} more {have} a status the log does not explain.",
    "have": ("has", "have"),
    "p_since": "since {d}",
    "code": " (Code {c})",
    "app_split": " ({parts})",
    "also_c": "{n} more came back Code C (revise & resubmit).",
    "sub_head": "{n} submitted {period}",
    "sub_none": "Nothing submitted {period}",
    "sub_val": "{rev}{title} — {date}, {state}",
    "sub_state_open": "under review",
    "st_open": "under review",
    "st_unclear": "a status the log does not explain",
    "st_superseded": "Rev {rev} logged since",
    "st_mail_ahead": "looks returned by email, MASTER LOGS not updated",
    "after_today": "after today",
    "ov_head1": "{total} submittal in MASTER LOGS",
    "ov_head": "{total} submittals in MASTER LOGS",
    "ov_counted": "latest revision of each{scope}",
    "ov_responded": "responded {n}",
    "sub_src": "MASTER LOGS submission dates.",
    "ov_scope": ", {types}",
    "ov_app": "Approved", "ov_c": "Code C, revise & resubmit", "ov_d": "Code D, not approved",
    "ov_with": "With {who}", "ov_with_val": "{n} ({over} over 14 days)",
    "ov_ahead": "Email ahead of MASTER LOGS",
    "ov_ahead_val": "{n} more look returned by email; MASTER LOGS not updated yet",
    "ov_r": "RFIs responded", "ov_other": "Also",
    "ov_nodate": "{n} not submitted yet (no date in the log)",
    "ov_upcoming": "{n} dated after today",
    "ov_returned_nd": "{n} returned, decision not recorded",
    "ov_w": "{n} withdrawn", "ov_hold": "{n} on hold", "ov_fi": "{n} for information", "ov_na": "{n} not applicable",
    "ov_unclear": "{n} with a status the log does not explain",
    "ov_bytype": "By type",
    "ov_open": "{n} open",
    "ov_none": "No submittals of that type in MASTER LOGS",
    "ret_head": "{n} came back {period}",
    "ret_none": "Nothing came back {period}",
    "rej_head": "{n} rejected {period}",
    "rej_none": "No rejected submittals {period}",
    "app_head": "{n} approved {period}",
    "app_none": "No approved submittals {period}",
    "also": "{n} came back: {breakdown}",
    "ret_val": "{rev}{title} — {status} ({date}){src}",
    "src_mail": " (email; MASTER LOGS not updated)",
    "undecided": "{n} came back with the decision not in the mail index. Not counted as {kind}.",
    "more_list": "Send LIST for all {n}.",
    "more_cut": "{n} more not shown.",
    "p_today": "today", "p_yesterday": "yesterday", "p_this_week": "this week", "p_last_week": "last week",
    "p_this_month": "this month", "p_days": "in the last {n} days",
    "need_mail": "Email data is needed for this and is not fresh, so only MASTER LOGS returns are shown.",
    "fresh_ok": "checked up to {t}",
    "fresh_stale": "Email data last updated {d}; this answer uses MASTER LOGS only.",
    "fresh_missing": "Email data is not available; this answer uses MASTER LOGS only.",
    "unavailable": "I can't read the Document Control logs right now. Please try again later.",
    "list_none": "There is no list to show. Ask the question again.",
}
AR = {
    "l_note": "ملاحظة", "l_summary": "الملخص", "l_mail": "البريد", "l_source": "المصدر", "l_counted": "المحسوب",
    "foot_status": "أرسل رقم المرجع للحالة الكاملة.",
    "foot_overview": "اطلب نوعاً أو حالة واحدة، مثلاً 'shop drawings under review'.",
    "plus_more": "+{k} أخرى",
    "pend_head": "{n} عنصر عند {who}{span}",
    "pend_none": "لا يوجد شيء عند {who}{span}",
    "span": " لأكثر من {d} يوم",
    "pend_val": "{rev}{title} — {days} يوم (منذ {since})",
    "pend_more": "عرض أقدم {shown} من {n}. اكتب LIST لعرض الكل ({n}).",
    "pend_more_full": "عرض أقدم {shown} من {n} (الرسالة ممتلئة). حدّد أكثر: المعلق لأكثر من 30 يوم.",
    "ahead": "{k} إضافية يبدو أنها رجعت أو استُبدلت حسب البريد؛ MASTER LOGS لم يُحدَّث",
    "look": ("", ""),
    "upcoming": "{n} أخرى بتاريخ {when} (قادمة).",
    "are": ("", ""),
    "unclear_only": "{n} أخرى بحالة لا يوضحها السجل.",
    "have": ("", ""),
    "p_since": "منذ {d}",
    "code": " (Code {c})",
    "app_split": " ({parts})",
    "also_c": "و{n} رجعت Code C (مراجعة وإعادة تقديم).",
    "sub_head": "{n} مقدم {period}",
    "sub_none": "لم يُقدَّم شيء {period}",
    "sub_val": "{rev}{title} — {date}، {state}",
    "sub_state_open": "قيد المراجعة",
    "st_open": "قيد المراجعة",
    "st_unclear": "حالة لا يوضحها السجل",
    "st_superseded": "سُجّلت بعدها Rev {rev}",
    "st_mail_ahead": "يبدو أنها رجعت حسب البريد، MASTER LOGS لم يُحدَّث",
    "after_today": "بعد اليوم",
    "ov_head1": "{total} مستند في MASTER LOGS",
    "ov_head": "{total} مستند في MASTER LOGS",
    "ov_counted": "آخر مراجعة لكل مستند{scope}",
    "ov_responded": "تم الرد {n}",
    "sub_src": "تواريخ التقديم في MASTER LOGS.",
    "ov_scope": "، {types}",
    "ov_app": "معتمد", "ov_c": "Code C، مراجعة وإعادة تقديم", "ov_d": "Code D، غير معتمد",
    "ov_with": "عند {who}", "ov_with_val": "{n} ({over} أكثر من 14 يوم)",
    "ov_ahead": "البريد أسبق من MASTER LOGS",
    "ov_ahead_val": "{n} إضافية يبدو أنها رجعت حسب البريد؛ MASTER LOGS لم يُحدَّث بعد",
    "ov_r": "استفسارات تم الرد عليها", "ov_other": "أيضاً",
    "ov_nodate": "{n} لم تُقدَّم بعد (بدون تاريخ في السجل)",
    "ov_upcoming": "{n} بتاريخ بعد اليوم",
    "ov_returned_nd": "{n} رجعت والقرار غير مسجل",
    "ov_w": "{n} مسحوب", "ov_hold": "{n} معلق", "ov_fi": "{n} للعلم", "ov_na": "{n} لا ينطبق",
    "ov_unclear": "{n} بحالة لا يوضحها السجل",
    "ov_bytype": "حسب النوع",
    "ov_open": "{n} مفتوح",
    "ov_none": "لا توجد مستندات من هذا النوع في MASTER LOGS",
    "ret_head": "{n} رجعت {period}",
    "ret_none": "لم يرجع شيء {period}",
    "rej_head": "{n} مرفوض {period}",
    "rej_none": "لا يوجد مرفوض {period}",
    "app_head": "{n} معتمد {period}",
    "app_none": "لا يوجد معتمد {period}",
    "also": "رجع {n}: {breakdown}",
    "ret_val": "{rev}{title} — {status} ({date}){src}",
    "src_mail": " (من البريد؛ MASTER LOGS لم يُحدَّث)",
    "undecided": "{n} رجعت والقرار غير موجود في فهرس البريد. غير محسوبة كـ{kind}.",
    "more_list": "اكتب LIST لعرض الكل ({n}).",
    "more_cut": "{n} أخرى غير معروضة.",
    "p_today": "اليوم", "p_yesterday": "أمس", "p_this_week": "هذا الأسبوع", "p_last_week": "الأسبوع الماضي",
    "p_this_month": "هذا الشهر", "p_days": "خلال آخر {n} يوم",
    "need_mail": "هذا يحتاج بيانات البريد وهي غير محدّثة، لذلك تظهر فقط المرتجعات المسجلة في MASTER LOGS.",
    "fresh_ok": "تم الفحص حتى {t}",
    "fresh_stale": "بيانات البريد آخر تحديث {d}؛ هذه الإجابة من MASTER LOGS فقط.",
    "fresh_missing": "بيانات البريد غير متوفرة؛ هذه الإجابة من MASTER LOGS فقط.",
    "unavailable": "لا أستطيع قراءة سجلات مراقبة المستندات الآن. حاول لاحقاً.",
    "list_none": "لا توجد قائمة لعرضها. اسأل السؤال مرة أخرى.",
}
STATUS_AR = {
    "Approved": "معتمد", "Approved as noted": "معتمد مع ملاحظات", "Revise & resubmit": "مراجعة وإعادة تقديم",
    "Not approved": "غير معتمد", "Under review": "قيد المراجعة", "Withdrawn": "مسحوب",
    "For information only": "للعلم فقط", "Responded": "تم الرد", "On hold": "معلق",
    "Not applicable": "لا ينطبق", "Returned, decision not recorded yet": "رجع، القرار غير مسجل بعد",
    "Not recorded yet": "غير مسجل بعد", "Not clear from the log": "غير واضح من السجل",
}
KIND_AR = {"rejected": "مرفوض", "approved": "معتمد"}
TYPE_LABEL = {"en": {"SD": "Shop drawings", "MAT": "Materials", "MS": "Method statements", "TEC": "Technical",
                     "PRQ": "Prequalification", "RFI": "RFIs", "SAM": "Samples"},
              "ar": {"SD": "المخططات", "MAT": "المواد", "MS": "طرق التنفيذ", "TEC": "التقنية", "PRQ": "التأهيل",
                     "RFI": "الاستفسارات", "SAM": "العينات"}}
TYPE_SINGULAR_EN = {"SD": "shop drawing", "MAT": "material", "MS": "method statement", "TEC": "technical",
                    "PRQ": "prequalification", "RFI": "RFI", "SAM": "sample"}
TYPE_PLURAL_EN = {"SD": "shop drawings", "MAT": "materials", "MS": "method statements", "TEC": "technical",
                  "PRQ": "prequalification", "RFI": "RFIs", "SAM": "samples"}
KIND_EN = {"rejected": "rejected", "approved": "approved"}


def _t(lang: str) -> dict:
    return AR if lang == "ar" else EN


def _words(status: str, lang: str) -> str:
    return STATUS_AR.get(status, status) if lang == "ar" else status.lower()


def _title(title: str, n: int = 0) -> str:
    """' · Full Title' (cleaned, never cut: a list shows fewer items instead)."""
    t = D.clean_title(title)
    return f" · {t}" if t else ""


def _rev(rev, n: int) -> str:
    r = str(rev or "").strip()
    return f"Rev {int(r):02d}" if r.isdigit() else f"Rev {r}" if r else f"Rev {int(n):02d}"


def period_text(ask: Ask, lang: str) -> str:
    p = ask.period or ""
    t = _t(lang)
    if p.startswith("days:"):
        return t["p_days"].format(n=p.split(":", 1)[1])
    if p.startswith("since:"):
        try:
            iso = p.split(":", 1)[1]
            label = D.fmt_date(iso)
            this_year = ask.end[:4] if ask.end else str(_dt.date.today().year)
            return t["p_since"].format(d=label[:-5] if iso[:4] == this_year else label)
        except (TypeError, ValueError):
            return p
    return t.get("p_" + p, p)


def fresh_line(info: dict | None, lang: str) -> str | None:
    """The data-age value: 'checked up to 12 Nov 21:20', or the stale / missing sentence (shown on the Mail row)."""
    if not info:
        return None
    t = _t(lang)
    if info.get("state") == "fresh":
        return t["fresh_ok"].format(t=info.get("at") or "") if info.get("at") else None
    if info.get("state") == "stale":
        return t["fresh_stale"].format(d=info.get("at") or "")
    return t["fresh_missing"]


def _row(t: dict, kind: str, value: str, icon: str = HS.ICON_NOTE) -> str:
    return HS.row(icon, t["l_" + kind], value)


def _mail_row(res: dict, t: dict, lang: str) -> list[str]:
    fl = fresh_line(res.get("freshness"), lang)
    return [_row(t, "mail", fl)] if fl else []


def _names(keys: list[str], t: dict) -> list[str]:
    """Up to 3 references, one bullet each, then '+N more' (never side by side on one line)."""
    out = [HS.bullet("", k) for k in keys[:3]]
    if len(keys) > 3:
        out.append(HS.bullet("", t["plus_more"].format(k=len(keys) - 3)))
    return out


def _compose(icon: str, head: str, rows: list[str], body: list[str], foot_for, limit: int, max_lines: int) -> str:
    """The card: heading, rows, the item lines (as many as fit, blank line after the rows), the italic footer.
    foot_for(k) is the footer when k items are shown."""
    k = min(len(body), max_lines)
    while True:
        parts = [f"{icon} *{head}*", *rows]
        if k:
            parts += ["", *body[:k]]
        parts += ["", f"_{foot_for(k)}_"]
        text = "\n".join(parts)
        if len(text) <= limit or k == 0:
            return text
        k -= 1


# ---------------------------------------------------------------- renderers
def render_pending(res: dict, lang: str = "en", full: bool = False, limit: int = D.MAX_CHARS) -> str:
    """res: the dict of SubmittalTracker.pending() (items = all of them when called with limit=None)."""
    t = _t(lang)
    items, counts = res.get("items") or [], res.get("counts") or {}
    n = res.get("count", len(items))
    today = _dt.date.fromisoformat(res["today"]) if res.get("today") else _dt.date.today()
    span = t["span"].format(d=res["min_days"]) if res.get("min_days") else ""
    who = res.get("consultant") or D.DEFAULT_CONSULTANT
    head = t["pend_none"].format(who=who, span=span) if not items else \
        t["pend_head"].format(n=n, s="" if n == 1 else "s", who=who, span=span)
    body = [HS.bullet(i["key"], t["pend_val"].format(rev=_rev(i.get("rev"), i.get("rev_num", 0)),
                                                       title=_title(i["title"]), days=i["days"],
                                                       since=D._short_date(i["sent"], today))) for i in items]
    rows = []
    ahead = res.get("mail_ahead") or []
    if ahead:
        k = len(ahead)
        rows.append(_row(t, "note", t["ahead"].format(k=k, verb=t["look"][0 if k != 1 else 1])))
        rows += _names([a.get("key") or a.get("ref", "") for a in ahead], t)
    # director wording (#12): empty reserved rows (no submission date) are not mentioned; rows dated after today are
    # "N more are dated 16 Nov (upcoming)"; a status the log does not explain is said plainly
    if counts.get("upcoming"):
        rows.append(_row(t, "note", _upcoming_line(t, res.get("upcoming") or [], today)))
    if counts.get("unclear"):
        k = counts["unclear"]
        rows.append(_row(t, "note", t["unclear_only"].format(n=k, have=t["have"][k != 1])))
    rows += _mail_row(res, t, lang)
    more = t["pend_more_full" if full else "pend_more"]
    return _compose(HS.ICON_PENDING, head, rows, body,
                    lambda k: more.format(shown=k, n=n) if k < n else t["foot_status"], limit,
                    LIST_LINES if full else MAX_LINES)


def _upcoming_line(t: dict, dates: list[str], today: _dt.date) -> str:
    """'8 more are dated 16 Nov (upcoming).' A date more than 30 days ahead is never shown as a date range (it is
    usually a typing slip): then 'dated after today'."""
    k = len(dates)
    far = any(_dt.date.fromisoformat(d) > today + _dt.timedelta(days=30) for d in dates if d)
    when = t["after_today"] if far else _dates_text(dates, today)
    return t["upcoming"].format(n=k, are=t["are"][k != 1], when=when)


def _dates_text(dates: list[str], today: _dt.date) -> str:
    """'16 Nov' or '16-18 Nov' / '30 Nov - 2 Dec' for a list of ISO dates."""
    ds = sorted({d for d in dates if d})
    if not ds:
        return ""
    a, b = D._short_date(ds[0], today), D._short_date(ds[-1], today)
    if a == b:
        return a
    if ds[0][:7] == ds[-1][:7]:
        return f"{a.split()[0]}-{b}"
    return f"{a} - {b}"


def _code_tag(code: str, lang: str, inline: bool = False) -> str:
    """' (Code B)' beside the words for the consultant's legend letters A-D (director wording), else ''. inline:
    ', Code B' for a line that already ends in a bracketed date."""
    if code not in ("A", "B", "C", "D"):
        return ""
    return (("، " if lang == "ar" else ", ") + f"Code {code}") if inline else _t(lang)["code"].format(c=code)


_STATUS_CODE = {"Approved": "A", "Approved as noted": "B", "Revise & resubmit": "C", "Not approved": "D"}


def _breakdown_parts(items: list[dict], lang: str) -> list[str]:
    counts: dict[str, int] = {}
    for i in items:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    return [f"{v} {_words(k, lang)}{_code_tag(_STATUS_CODE.get(k, ''), lang)}"
            for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]


def _breakdown(items: list[dict], lang: str) -> str:
    return ", ".join(_breakdown_parts(items, lang))


def _summary_rows(t: dict, parts: list[str], lead: str = "") -> list[str]:
    """The summary as one row when it fits a line, else a group row with one bullet per part."""
    one = " ".join(x for x in (lead, ", ".join(parts)) if x)
    if len(one) <= 110:
        return [_row(t, "summary", one, HS.ICON_COUNT)]
    return [_row(t, "summary", lead.rstrip(": ").strip(), HS.ICON_COUNT)] + [HS.bullet("", p) for p in parts]


def render_returns(res: dict, ask: Ask, lang: str = "en", full: bool = False, limit: int = D.MAX_CHARS) -> str:
    """res: SubmittalTracker.returns(); ask.kind picks the verdict wording (returned / rejected / approved)."""
    t = _t(lang)
    items, allr = res.get("items") or [], res.get("all_returned") or []
    n = len(items)
    period = period_text(ask, lang)
    today = _dt.date.fromisoformat(res["today"]) if res.get("today") else _dt.date.today()
    rows = []
    if ask.kind == "returned":
        icon = HS.ICON_RETURNED
        head = t["ret_head"].format(n=n, period=period) if n else t["ret_none"].format(period=period)
        if n:
            rows += _summary_rows(t, _breakdown_parts(items, lang))
    else:
        key, icon = ("rej", "❌") if ask.kind == "rejected" else ("app", "✅")
        head = t[key + "_head"].format(n=n, period=period) if n else t[key + "_none"].format(period=period)
        if not n and allr:
            rows += _summary_rows(t, _breakdown_parts(allr, lang), t["also"].format(n=len(allr), breakdown="").rstrip())
        if n and ask.kind == "approved":
            split = {c: sum(1 for i in items if i.get("code") == c) for c in ("B", "A")}
            parts = ", ".join(f"{v} Code {c}" for c, v in split.items() if v)
            if parts:
                rows.append(_row(t, "summary", parts, HS.ICON_COUNT))
    body = []
    for i in items:
        d = D._short_date(i["returned"], today)
        body.append(HS.bullet(i["key"], t["ret_val"].format(
            rev=_rev(i.get("rev"), i.get("rev_num", 0)), title=_title(i["title"]),
            status=_words(i["status"], lang) + _code_tag(i.get("code") or "", lang, inline=True), date=d,
            src=t["src_mail"] if i.get("source") == "mail" else "")))
    c_back = sum(1 for i in allr if i.get("code") == "C")
    if ask.kind == "rejected" and n and c_back:
        rows.append(_row(t, "note", t["also_c"].format(n=c_back)))
    und = res.get("undecided") or []
    if und and ask.kind != "returned":
        kind = (KIND_AR if lang == "ar" else KIND_EN)[ask.kind]
        rows.append(_row(t, "note", t["undecided"].format(n=len(und), kind=kind)))
        rows += _names([u["key"] for u in und], t)
    rows += _mail_row(res, t, lang)
    if full:
        foot = lambda k: t["more_cut"].format(n=n - k) if k < n else t["foot_status"]   # noqa: E731
    else:
        foot = lambda k: t["more_list"].format(n=n) if k < n else t["foot_status"]      # noqa: E731
    return _compose(icon, head, rows, body, foot, limit, LIST_LINES if full else MAX_LINES)


def _fmt_n(n: int) -> str:
    return f"{n:,}"


def render_overview(res: dict, lang: str = "en", limit: int = D.MAX_CHARS) -> str:
    """res: SubmittalTracker.overview(). Verdict-style bullets for a director, then one bullet per type."""
    t = _t(lang)
    total, b = res.get("total") or 0, res.get("buckets") or {}
    labels = TYPE_LABEL["ar" if lang == "ar" else "en"]
    if not total:
        return HS.card(HS.ICON_COUNT, t["ov_none"], footer=t["foot_overview"])
    scope = t["ov_scope"].format(types=", ".join(labels.get(x, x) for x in res.get("types") or [])) \
        if res.get("types") else ""
    head = t["ov_head" if total != 1 else "ov_head1"].format(total=_fmt_n(total))
    rows = [HS.row(HS.ICON_GROUP, t["l_counted"], t["ov_counted"].format(scope=scope))]
    app = b.get("A", 0) + b.get("B", 0)
    split = ", ".join(f"{_fmt_n(b[c])} Code {c}" for c in ("B", "A") if b.get(c))
    lines = [HS.bullet(t["ov_app"], f"{_fmt_n(app)}" + (f" ({split})" if split else ""))]
    if b.get("C"):
        lines.append(HS.bullet(t["ov_c"], _fmt_n(b["C"])))
    if b.get("D"):
        lines.append(HS.bullet(t["ov_d"], _fmt_n(b["D"])))
    lines.append(HS.bullet(t["ov_with"].format(who=res.get("consultant") or D.DEFAULT_CONSULTANT),
                           t["ov_with_val"].format(n=res.get("with_consultant", 0), over=res.get("over14", 0))))
    if res.get("mail_ahead"):
        lines.append(HS.bullet(t["ov_ahead"], t["ov_ahead_val"].format(n=res["mail_ahead"])))
    if b.get("R"):
        lines.append(HS.bullet(t["ov_r"], _fmt_n(b["R"])))
    other = [t[key].format(n=b[k]) for k, key in (("W", "ov_w"), ("HOLD", "ov_hold"), ("FI", "ov_fi"), ("NA", "ov_na"),
                                                 ("returned_no_decision", "ov_returned_nd"), ("unclear", "ov_unclear"),
                                                 ("upcoming", "ov_upcoming"), ("no_date", "ov_nodate")) if b.get(k)]
    if other:
        lines.append(HS.bullet(t["ov_other"], ", ".join(other)))
    per = []
    order = [x for x in ("SD", "MAT", "MS", "TEC", "PRQ", "SAM", "RFI") if x in (res.get("by_type") or {})]
    for x in order:
        v = res["by_type"][x]
        parts = [f"Code {c} {v[c]}" for c in ("B", "A", "C", "D") if v.get(c)]
        if v.get("R"):
            parts.append(t["ov_responded"].format(n=v["R"]))
        if v.get("open"):
            parts.append(t["ov_open"].format(n=v["open"]))
        per.append(HS.bullet(f"{labels.get(x, x)} ({v['n']})", ", ".join(parts)))
    tail = _mail_row(res, t, lang)
    foot = t["foot_overview"]

    def build(with_types: bool) -> str:
        parts = [f"{HS.ICON_COUNT} *{head}*", *rows, *lines]
        if with_types:
            parts += [HS.row(HS.ICON_GROUP, t["ov_bytype"]), *per]
        return "\n".join(parts + tail + ["", f"_{foot}_"])
    text = build(len(order) > 1)
    if len(text) > limit and len(order) > 1:
        text = build(False)
    return D.cap(text, limit)


def _revision_words(i: dict, lang: str) -> str:
    """The state of one submitted revision, never a guess: "under review" only for the latest revision with a blank
    or under-review status that the mail does not show returned."""
    t = _t(lang)
    st = i.get("state") or ("decided" if i.get("code") else "open")
    if st in ("decided", "returned_nd", "hold", "na") and i.get("status"):
        return _words(i["status"], lang) + _code_tag(i.get("code") or "", lang, inline=True)
    if st == "superseded":
        return t["st_superseded"].format(rev=f"{int(i.get('newer_rev') or 0):02d}")
    return t.get("st_" + st, t["sub_state_open"])


def render_submissions(res: dict, ask: Ask, lang: str = "en", full: bool = False, limit: int = D.MAX_CHARS) -> str:
    """res: SubmittalTracker.submissions(). Verdict (count + per type) first, the newest submissions, LIST offer."""
    t = _t(lang)
    items = res.get("items") or []
    n = res.get("count", len(items))
    period = period_text(ask, lang)
    today = _dt.date.fromisoformat(res["today"]) if res.get("today") else _dt.date.today()
    per: dict[str, int] = {}
    for i in items:
        per[i["type"]] = per.get(i["type"], 0) + 1

    def label(k, v):
        if lang == "ar":
            return TYPE_LABEL["ar"].get(k, k)
        return (TYPE_SINGULAR_EN if v == 1 else TYPE_PLURAL_EN).get(k, k)
    breakdown = ", ".join(f"{v} {label(k, v)}" for k, v in sorted(per.items(), key=lambda kv: (-kv[1], kv[0])))
    head = t["sub_head"].format(n=n, period=period) if n else t["sub_none"].format(period=period)
    rows = [_row(t, "summary", breakdown, HS.ICON_COUNT)] if n else []
    body = [HS.bullet(i["key"], t["sub_val"].format(rev=_rev(i.get("rev"), i.get("rev_num", 0)),
                                                    title=_title(i["title"]), date=D._short_date(i["sent"], today),
                                                    state=_revision_words(i, lang))) for i in items]
    up = res.get("upcoming") or []
    if up:
        rows.append(_row(t, "note", _upcoming_line(t, up, today)))
    rows.append(_row(t, "source", t["sub_src"]))
    if full:
        foot = lambda k: t["more_cut"].format(n=n - k) if k < n else t["foot_status"]   # noqa: E731
    else:
        foot = lambda k: t["more_list"].format(n=n) if k < n else t["foot_status"]      # noqa: E731
    return _compose(HS.ICON_SUBMITTED, head, rows, body, foot, limit, LIST_LINES if full else MAX_LINES)


def answer(tracker, ask: Ask, full: bool = False, limit: int = D.MAX_CHARS) -> dict | None:
    """Run the tracker for one Ask -> {"text", "status"}; None when the data cannot be read (the caller falls back
    to the model path, which has its own fixed 'cannot read' text)."""
    from zevbot.dc.service import ADMIN
    if ask.kind == "overview":
        res = tracker.overview(ADMIN, ask.types)
        if res.get("status") not in ("found", "none"):
            return None
        return {"text": render_overview(res, ask.lang, limit), "status": res["status"]}
    if ask.kind == "submitted":
        res = tracker.submissions(ADMIN, _dt.date.fromisoformat(ask.start), _dt.date.fromisoformat(ask.end),
                                  types=ask.types)
        if res.get("status") not in ("found", "none"):
            return None
        return {"text": render_submissions(res, ask, ask.lang, full, limit), "status": res["status"]}
    if ask.kind == "pending":
        res = tracker.pending(ADMIN, ask.min_days, limit=None)
        if res.get("status") not in ("found", "none"):
            return None
        return {"text": render_pending(res, ask.lang, full, limit), "status": res["status"]}
    res = tracker.returns(ADMIN, _dt.date.fromisoformat(ask.start), _dt.date.fromisoformat(ask.end), ask.kind)
    if res.get("status") not in ("found", "none"):
        return None
    return {"text": render_returns(res, ask, ask.lang, full, limit), "status": res["status"]}


# ---------------------------------------------------------------- LIST memory
class AskMemory:
    """The last submittal question (or digest) answered to each sender, so a bare LIST can show the full list.
    File-backed (each message may start in a fresh process), keyed by the keyed sender hash, never a number; expires
    after `ttl` seconds. Cleared whenever that sender asks anything else."""

    def __init__(self, path: Path | str | None, ttl: float = TTL_S, clock=time.time):
        self.path = Path(path) if path else None
        self.ttl = float(ttl)
        self.clock = clock
        self._lock = threading.Lock()

    def _read(self) -> dict:
        if not self.path:
            return {}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, d: dict) -> None:
        if not self.path:
            return
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".ask_", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, self.path)
            tmp = None
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def put(self, sender: str, entry: dict) -> None:
        if not sender:
            return
        with self._lock:
            d = {k: v for k, v in self._read().items()
                 if isinstance(v, dict) and self.clock() - float(v.get("ts", 0)) <= float(v.get("ttl", self.ttl))}
            d[sender] = {**entry, "ts": self.clock()}
            self._write(d)

    def get(self, sender: str) -> dict | None:
        with self._lock:
            v = self._read().get(sender)
        if not isinstance(v, dict) or not 0 <= self.clock() - float(v.get("ts", 0)) <= float(v.get("ttl", self.ttl)):
            return None
        return v

    def clear(self, sender: str) -> None:
        with self._lock:
            d = self._read()
            if sender in d:
                d.pop(sender)
                self._write(d)
