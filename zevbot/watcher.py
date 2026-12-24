"""The file watcher: "inform me when the comment sheet comes" (owner, live 24 Nov).

The bot sent a full submittal and said "Comment sheet not found ... Ask again later". The owner swipe-replied "Please
inform me when the comment sheet comes" and the chat model said it cannot set up alerts. It can, and now does.

What it does (owner / admin only; every message is a bold-heading card from the house style)
  register   "inform me when the comment sheet comes", "let me know when it arrives", "notify me when SD-LAN-0054
             comment sheet is in", "watch for it", Arabic "بلغني لما يوصل". The reference, revision and kind come from the
             text, else from the "not found" card that was swip-replied to, else from the last "not found" card of
             that chat (the pilot tells `note_card` about every card it sends). One "Watching" card confirms.
  cancel     "stop watching 0054", "cancel the alert", "stop all alerts"
  list       "what are you watching"
  check      zevbot.watcher.FileWatcher.tick() runs from Pilot.tick() (every 5 min while the bot runs, and once at start):
             a round is due at start, every `file_watch.check_minutes` (30), and right after a sync changed the
             transmittal cache, the Gmail index or the autosync state file. A round reads the SAME places the
             "comment sheet not found" path reads: the cover sheet cache (Pilot._tx_want decides what counts as
             found), then, only when it is still missing, the office server (TX.find_on_server, small budget, at most
             a few references per round) and the Gmail index (TX.index_mail: only when it SHOWS a return mail is the
             exact mail fetched, at most once per watch per 2 h). The cache itself is filled by the scheduled
             autosync round (python -m zevbot.dc.autosync), so a watch adds no new heavy scan.
  notify     when found: ONE bold-heading card as the caption of the PDF ("🔔 Comment sheet arrived" / Ref / Title /
             Status / Returned) through the Outbox (class request, origin "watch"), so pacing, rate limits, the daily cap,
             the kill switch and the panel's reply modes apply. A watch request is an explicit order (Pilot._is_command),
             so in Commands only the confirmation AND the arrival are delivered, however long after the order the file
             comes: the arrival items (the file, and the plain-text card when no file can go) carry the outbox origin
             "watch", the only origin Pilot._outbound_gate passes in Commands only. Nothing is contact-wide and there is
             no time window: every other reply to that contact stays held. Only Silent holds the arrival (checked BEFORE
             anything is queued, so it is not counted as a refused reply; the watch stays active and goes out when the mode
             allows it). After the file is queued the watch is done: notified once (the outbox key is idempotent, too).
  expiry     a watch ends after `file_watch.expire_days` (30). Nothing is sent: the quieter of the two options (a
             "Stopped watching" line nobody asked for is a message the owner did not want). The list never shows it.

Store: <state dir>/file_watches.json (outside Git). Per watch: a hashed sender key (the same hash the other stores use),
the reference, revision, kind, language, created / expires / ended times and a status (active, done, cancelled, expired,
failed). No phone number, no name. Atomic writes, a damaged file reads as empty. De-duplicated per sender, reference,
revision and kind; capped per sender (`file_watch.max_per_sender`, 20).

Config (`file_watch`, all optional): enabled (true), expire_days (30), check_minutes (30), max_per_sender (20),
server_search (true), max_server_lookups (4 references per round).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from zevbot import coversheet as CS
from zevbot import filereq as FR
from zevbot import housestyle as HS
from zevbot import profile as P
from zevbot import replymodes as RM
from zevbot import transmittals as TX

DEFAULTS = {"enabled": True, "expire_days": 30, "check_minutes": 30, "max_per_sender": 20, "server_search": True,
            "max_server_lookups": 4}
W_COMMENT, W_COMMENTED, W_FULL, W_RETURNED = "comment_sheet", "commented", "full", "returned"
WATCH_KINDS = (W_COMMENT, W_COMMENTED, W_FULL, W_RETURNED)
ICON_WATCH, ICON_STOP = "\U0001F514", "\U0001F515"             # 🔔 🔕
CONTEXT_S = 6 * 3600              # a "not found" card still gives its reference to a plain "let me know" this long
KEEP_ENDED_S = 14 * 24 * 3600     # ended watches are forgotten after two weeks
MIN_GAP_S = 60                    # a sync signal never starts rounds closer than this
MAIL_RETRY_S = 2 * 3600           # the exact mail of one watch is fetched at most this often
MAX_NOTIFY_PER_ROUND = 5          # the rest waits for the next tick (the outbox paces them anyway)
MAX_FAILS = 3                     # a watch whose file could not be delivered this many times is "failed" (and says so once)
MAX_WAITS = 144                   # tries stopped by the cap or a bridge outage (3 days of rounds) before they count as failures
# the outbox reasons that only mean "not now": nothing reached the bridge
_NOT_NOW = ("daily_cap", "bridge_connected", "linked_account", "connection_refused", "deferred_queue_full",
            "http_503", "http_429")
LIVE = ("active", "notifying")    # statuses that are not ended
CLAIM_S = 600                     # a claim older than this (a crash between claim and outcome) is an active watch again
PRONOUN_CONTEXT_S = 600           # "let me know when it arrives" (no ref, no kind) reads the last card only this fresh
MAIL_PER_ROUND, MAIL_PER_DAY, MAIL_EMPTY_MAX = 1, 6, 3     # exact Gmail fetches: per round, per day, empty ones per item
FAILED_SHOWN_S = 7 * 24 * 3600    # a failed watch stays in the panel list this long

TEXT = {
    "en": {
        "h_watching": "Watching", "h_already": "Already watching", "h_cap": "Too many watches", "h_which": "Which file?",
        "h_refused": "Owner and admins only", "h_stopped": "Stopped watching", "h_nothing": "Nothing to stop",
        "h_list": "Watch list ({n})", "h_none": "Not watching anything", "h_which_stop": "Which one to stop?",
        "l_ref": "Ref", "l_kind": "Kind", "l_note": "Note", "l_checks": "Checks", "l_title": "Title",
        "n_watch": "I'll message you here once it is on the office server or in Gmail.",
        "n_checks": "Every 30 min while the PC is on.",
        "f_watching": "Say “stop watching {num}” to cancel.",
        "n_cap": "{n} watches is the limit. Stop one first.", "f_cap": "Say “what are you watching” to see them.",
        "n_which": "Reply to the not-found card, or send the reference.",
        "n_which_kind": "Say which: comment sheet, commented copy or full submittal.",
        "f_which_kind": "e.g. “inform me when the comment sheet comes”.",
        "f_which": "e.g. “watch SD-LAN-0054 comment sheet”.",
        "n_refused": "File alerts are for the owner and admins only.", "f_refused": "Ask the owner or an admin.",
        "n_nothing": "No active watch matches.", "f_nothing": "Say “what are you watching” to see them.",
        "f_which_stop": "Say “stop watching 0054”, or “stop all alerts”.", "f_list": "Say “stop watching 0054” to cancel one.",
        "n_none": "Nothing is on the watch list.", "f_none": "Reply “let me know when it comes” to a not-found card.",
        "n_nofile": "It is ready, but I could not attach it here.", "f_nofile": "Ask me to send it.",
        "kind": {W_COMMENT: "Comment sheet", W_COMMENTED: "Commented copy", W_FULL: "Full submittal",
                 W_RETURNED: "Any returned file"},
        "arrived": {W_COMMENT: "Comment sheet arrived", W_COMMENTED: "Commented copy arrived",
                    W_FULL: "Full submittal arrived", W_RETURNED: "Returned file arrived"},
        "days": "{n} d", "hours": "{n} h", "mins": "{n} min",
        "via_package": "(in the returned package)", "as_returned": "(as returned)",
        "h_undelivered": "Could not deliver", "n_undelivered": "The file arrived but I could not send it here.",
        "f_undelivered": "Ask me to send it.",
    },
    "ar": {
        "h_watching": "المراقبة شغالة", "h_already": "أراقبه من قبل", "h_cap": "مراقبات كثيرة", "h_which": "أي ملف؟",
        "h_refused": "للمالك والمشرفين فقط", "h_stopped": "تم إيقاف المراقبة", "h_nothing": "لا شيء لإيقافه",
        "h_list": "قائمة المراقبة ({n})", "h_none": "لا أراقب شيئاً", "h_which_stop": "أي مراقبة أوقف؟",
        "l_ref": "المرجع", "l_kind": "النوع", "l_note": "ملاحظة", "l_checks": "الفحص", "l_title": "العنوان",
        "n_watch": "سأرسل لك هنا رسالة عندما يصل إلى سيرفر المكتب أو Gmail.",
        "n_checks": "كل 30 دقيقة طالما الجهاز شغال.",
        "f_watching": "اكتب «وقف مراقبة {num}» للإلغاء.",
        "n_cap": "الحد الأقصى {n} مراقبة. أوقف واحدة أولاً.", "f_cap": "اكتب «شو تراقب» لعرضها.",
        "n_which": "رد على بطاقة «لم يوجد» أو أرسل المرجع.",
        "n_which_kind": "اكتب أي ملف: ورقة الملاحظات أو النسخة المعلقة أو التقديم الكامل.",
        "f_which_kind": "مثال: «بلغني لما توصل ورقة الملاحظات».",
        "f_which": "مثال: «راقب SD-LAN-0054 ورقة الملاحظات».",
        "n_refused": "تنبيهات الملفات للمالك والمشرفين فقط.", "f_refused": "اطلب من المالك أو أحد المشرفين.",
        "n_nothing": "لا توجد مراقبة مطابقة.", "f_nothing": "اكتب «شو تراقب» لعرضها.",
        "f_which_stop": "اكتب «وقف مراقبة 0054» أو «وقف كل التنبيهات».", "f_list": "اكتب «وقف مراقبة 0054» لإلغاء واحدة.",
        "n_none": "لا توجد مراقبات.", "f_none": "رد «بلغني لما يوصل» على بطاقة «لم يوجد».",
        "n_nofile": "وصل الملف لكن تعذر إرفاقه هنا.", "f_nofile": "اطلب مني إرساله.",
        "kind": {W_COMMENT: "ورقة الملاحظات", W_COMMENTED: "النسخة المعلقة", W_FULL: "التقديم الكامل",
                 W_RETURNED: "أي ملف مُرجَع"},
        "arrived": {W_COMMENT: "وصلت ورقة الملاحظات", W_COMMENTED: "وصلت النسخة المعلقة",
                    W_FULL: "وصل التقديم الكامل", W_RETURNED: "وصل الملف المُرجَع"},
        "days": "{n} يوم", "hours": "{n} ساعة", "mins": "{n} دقيقة",
        "via_package": "(داخل الملف المُرجَع)", "as_returned": "(كما أُرجع)",
        "h_undelivered": "تعذر التسليم", "n_undelivered": "وصل الملف لكن تعذر إرساله هنا.",
        "f_undelivered": "اطلب مني إرساله.",
    },
}


def settings(cfg: dict) -> dict:
    raw = cfg.get("file_watch") if isinstance(cfg.get("file_watch"), dict) else {}
    s = dict(DEFAULTS)

    def num(key, lo, hi, cast=int):
        try:
            s[key] = max(lo, min(cast(raw.get(key, DEFAULTS[key])), hi))
        except (TypeError, ValueError):
            s[key] = DEFAULTS[key]
    num("expire_days", 1, 365, float)
    num("check_minutes", 5, 24 * 60, float)
    num("max_per_sender", 1, 200)
    num("max_server_lookups", 0, 20)
    s["enabled"] = raw.get("enabled", True) is not False
    s["server_search"] = raw.get("server_search", True) is not False
    return s


# ---------------------------------------------------------------- reading the words
@dataclass(frozen=True)
class WatchAsk:
    act: str                         # add | cancel | list
    lang: str
    spec: tuple | None = None        # (type, discipline | None, number) named in the words
    num: int | None = None           # a bare number ("stop watching 0054")
    rev: int | None = None
    kind: str = ""                   # "" = the words name none
    many: bool = False               # two references named: never a guess
    everything: bool = False         # "stop all alerts"
    strong: bool = False             # a reference or a kind was named: a watch request for sure (not small talk)
    named: bool = False              # the words name watching / alerts / notifying
    watchword: bool = False          # the words say watch / alert (a lone "watch for it" is then a watch request)


_EN_TRIGGER = re.compile(
    r"\b(?:let|lemme)\s+(?:me|us)\s+know\b|\b(?:inform|tell|notify|alert|ping|message|text|update|remind|advise|warn|"
    r"whatsapp)\s+(?:me|us)\b|\bgive\s+(?:me|us)\s+(?:a\s+)?(?:shout|heads?[\s-]*up|alert|notification)\b", re.I)
_EN_SEND = re.compile(r"\b(?:send|forward|share)\s+(?:it|them|that|this|me)\b", re.I)   # "send me X when it comes"
_EN_WATCH = re.compile(
    r"\bwatch\s+(?:out\s+)?for\b|\bkeep\s+(?:an\s+)?eye\s+(?:out\s+)?(?:on|for)\b|\bkeep\s+(?:watching|checking|looking)\b"
    r"|\bset\s+(?:up\s+)?(?:an?\s+)?(?:alert|watch|notification|reminder)\s+(?:for|on)\b"
    r"|\b(?:please\s+)?watch\s+(?:it|them|this|that)\b|\bstart\s+watching\b", re.I)
# the arrival of a file: verbs of coming (these also read after "if"), and states ("is ready"; never after "if": that is a
# status question, "tell me if SD-LAN-0054 is ready?" goes to the lookup)
_EN_COME = r"(?:comes?|arriv(?:e|es|ing)|lands?|shows?\s+up|reach(?:es)?|appears?|returns?)"
_EN_STATE = (r"(?:(?:\s+is|'s|’s|\s+are|\s+gets?)\s+(?:in|here|back|ready|available|received|uploaded|returned|sent|there|"
             r"out|saved)|available|ready|received|uploaded)")
_EN_WHEN = re.compile(r"\b(?:when(?:ever)?|once|as\s+soon\s+as|the\s+moment|the\s+minute|the\s+second)\b.*?(?:" +
                      _EN_COME + "|" + _EN_STATE + r")\b|\bif\b.*?" + _EN_COME + r"\b", re.I)
_EN_WHEN_NOW = re.compile(r"\b(?:when(?:ever)?|once|as\s+soon\s+as)\b.*?(?:" + _EN_COME + "|" + _EN_STATE + r")\b", re.I)
_EN_PAST = re.compile(r"\b(?:was|were|had|did|has|have|been|got|came|arrived|yesterday|last|ago|earlier)\b", re.I)
_EN_QUESTION = re.compile(r"\bwhen\s+(?:will|would|is|are|does|do|can|could|should)\b", re.I)   # "when will it come?"
_EN_NEG = re.compile(r"\b(?:don'?t|do\s+not|dont|no\s+need|never|not\s+needed|without)\b", re.I)
# something that is not a file (a gate pass, a truck, a worker): never ours unless a reference is named
_EN_OTHER = re.compile(r"\b(?:gate\s*pass(?:es)?|pass(?:es)?|trucks?|lorry|lorries|drivers?|vehicles?|labou?rers?|workers?|"
                       r"deliver(?:y|ies)|material\s+exit|permit)\b", re.I)
_AR_OTHER = re.compile(r"(?:^|\s)(?:ال)?(?:جيت\s*باس|باس|تصريح|بوابه|شاحنه|سائق|عمال|عامل|توصيل|مركبه|تاكسي)(?=\s|$)")
_CONSULTANT_ALT = "|".join(re.escape(w) for w in P.get_strs("project.consultant_words"))   # profile: the consultant's name(s)
_WATCH_NOUN = r"(?:watch(?:es|ing|list)?|alerts?|notifications?|reminders?)"
_EN_CANCEL = re.compile(
    r"\b(?:stop|cancel|remove|delete|clear|drop|forget|end|disable|quit|abort)\s+(?:(?:all|every|the|my|that|this|these|those|"
    r"any|it|file|\w+\s+sheet|comment|commented|full|returned)\s+){0,4}" + _WATCH_NOUN + r"\b"
    r"|\b(?:turn|switch)\s+off\s+(?:(?:all|the|my)\s+)*" + _WATCH_NOUN + r"\b|\bunwatch\b"
    r"|\b(?:don'?t|do\s+not|dont)\s+(?:watch|notify|alert)\b.*\b(?:anymore|any\s+more|again|longer)\b"
    r"|\bno\s+(?:need|more)\s+(?:to\s+)?" + _WATCH_NOUN + r"\b", re.I)
_EN_LIST = re.compile(
    r"^(?:please\s+)?(?:what\s+(?:are|r)\s+you\s+(?:watching|monitoring)(?:\s+for)?|what\s+am\s+i\s+watching|"
    r"(?:list|show|display)(?:\s+me)?\s+(?:(?:all|my|the|active|current)\s+){1,2}(?:watch(?:es|list)|alerts?)|"
    r"(?:my|active|current)\s+(?:watch(?:es|list)|alerts?)|what(?:'s|\s+is)?\s+(?:on\s+)?(?:my\s+|the\s+)?"
    r"(?:watch\s*list|alerts?))(?:\s+(?:please|now|for\s+me))?$", re.I)
_EN_SUBJECT = re.compile(r"\b(?:it|them|this|that|file|files|document|documents|doc|sheet|sheets|comment|comments|copy|"
                         r"copies|submittal|submittals|transmittal|return|reply|response|answer|cover|package|drawing|"
                         + _CONSULTANT_ALT + r"|consultant|engineer|rev|revision|cs)\b", re.I)
_EN_NAMED = re.compile(r"\b(?:watch\w*|alerts?|notif\w*)\b", re.I)             # the words name watching / alerts
_EN_WATCHWORD = re.compile(r"\b(?:watch\w*|alerts?)\b", re.I)
_AR_TRIGGER = re.compile(r"(?:ا?بلغ|ا?خبر|ا?علم|نبه|ذكر)(?:ني|نا)|(?:ا?عطني|ا?عطنا)\s+خبر")      # tell me
_AR_SEND = re.compile(r"(?:^|\s)(?:ارسل|ابعث)(?:ه|ها|ي|لي|لنا)?\s*(?:لي|لنا)?(?=\s|$)")        # send me (needs a file noun)
_AR_FILE = re.compile(r"(?:^|\s)(?:ال)?(?:ملف|ورقه|كومنت|تعليقات|ملاحظات|نسخه|تقديم|رد|مخطط|شيت|كوفر)\w*(?=\s|$)")
_AR_WATCH = re.compile(r"(?:^|\s)(?:راقب|تراقب|راقبي|تابع)(?:ني|\s)")
_AR_ARRIVE = (r"(?:يوصل\w*|توصل\w*|وصل\w*|يجي|تجي|ييجي|جا|جاء|جات|ينزل|تنزل|يرجع|ترجع|يرد|ترد|يتوفر|تتوفر|"
              r"يظهر|تظهر|استلم\w*|يستلم\w*)")
_AR_STATE = r"(?:جاهز\w*|يصير|تصير|يطلع|تطلع)"
_AR_WHEN = re.compile(r"(?:^|\s)(?:لما|عندما|حين|لين|اول\s*ما|متى\s*ما|بمجرد|فور)\s*(?:\S+\s+){0,6}?(?:" + _AR_ARRIVE + "|" +
                      _AR_STATE + r")")
_AR_IF = re.compile(r"(?:^|\s)اذا\s*(?:\S+\s+){0,6}?" + _AR_ARRIVE)                         # "if it arrives": no states
_AR_CANCEL = re.compile(r"(?:وقف\w*|الغ\w*|شيل\w*|امسح\w*|بطل\w*|كنسل\w*)\s+(?:\S+\s+){0,2}?(?:ال)?"
                        r"(?:مراقب\w*|تنبيه\w*|اشعار\w*)|(?:^|\s)لا\s*(?:تراقب|تتابع)")
_AR_LIST = re.compile(r"^(?:شو|ايش|وش|ماذا|ما\s+هي?)\s+(?:انت\s+)?(?:تراقب|تتابع)\w*$|"
                      r"^(?:اعرض|وريني|اظهر|عرض)\s+(?:لي\s+)?(?:ال)?(?:تنبيهات|مراقب\w*)$|"
                      r"^(?:ما\s+هي?\s+)?(?:ال)?(?:تنبيهات|مراقبات)\s*(?:الحاليه|النشطه)?$")
_AR_ALL = re.compile(r"(?:^|\s)(?:كل|جميع)(?:\s|$)|(?:ال)?كل\b")
_AR_NAMED = re.compile(r"مراقب|راقب|تراقب|تنبيه|اشعار|بلغ|نبه")
_AR_WATCHWORD = re.compile(r"مراقب|راقب|تراقب|تنبيه")

_ALL_WORDS = re.compile(r"\b(?:all|every|everything)\b", re.I)
_SHEET_WORD = re.compile(r"\bcomments?\b|\bcs\b|كومنت|(?:ال)?تعليقات|(?:ال)?ملاحظات|ورق[هة]\s+(?:ال)?ملاحظات", re.I)
_FULL_WORD = re.compile(r"\b(?:full|whole|complete|entire)\s+(?:submittal|submission|package|set|cop(?:y|ies))\b"
                        r"|(?:ال)?تقديم\s+(?:ال)?كامل|(?:ال)?ملف\s+(?:ال)?كامل|(?:ال)?نسخ[هة]\s+(?:ال)?كامل[هة]?", re.I)
_COMMENTED_WORD = re.compile(
    r"\b(?:commented|receiving|received|stamped|marked[\s-]*up)\s+(?:cop(?:y|ies)|cover(?:\s+(?:sheet|page))?)\b"
    r"|\bcommented\b|\bwith\s+(?:the\s+)?comments\b|\breceiving\s+cop(?:y|ies)\b"
    r"|(?:ال)?نسخ[هة]\s+(?:ال)?(?:استلام|مستلم\w*|معلق\w*|مختوم\w*)|(?:^|\s)(?:ال)?(?:معلق|مختوم)[هة]?(?=\s|$)", re.I)
_RETURNED_WORD = re.compile(r"\b(?:returned|returns?|reply|response|answer|feedback|any\s+(?:file|document|copy|reply)|"
                            r"anything)\b|(?:^|\s)(?:ال)?رد(?=\s|$)", re.I)
# "رجع / يرجع / ترجع / مرتجع" (comes back, returned) is a kind only beside a file noun or a reference: "خبرني لما ترجع" names none
_AR_BACK = re.compile(r"(?:^|\s)(?:ال)?(?:[يت]?رجع\w*|مرتجع\w*)(?=\s|$)")


def _norm(text: str) -> tuple[str, str]:
    t = " ".join(str(text or "").replace("*", " ").replace("“", '"').replace("”", '"').split())
    lang = FR.lang_of(t)
    return (FR._norm_ar(t) if lang == "ar" else t), lang


def kind_of(t: str, has_ref: bool = False) -> str:
    """The kind the words name ('' when none): a comment sheet, the full submittal, the commented / receiving copy, or
    any returned file. The comment sheet wins, then the full submittal, then the commented copy."""
    if TX._SHEET.search(t) or _SHEET_WORD.search(t):
        return W_COMMENT
    if _FULL_WORD.search(t):
        return W_FULL
    if _COMMENTED_WORD.search(t):
        return W_COMMENTED
    if _RETURNED_WORD.search(t):
        return W_RETURNED
    if _AR_BACK.search(t) and (has_ref or _AR_FILE.search(t)):
        return W_RETURNED
    return ""


def parse(text: str) -> WatchAsk | None:
    """A watch request (add / cancel / list) or None (anything else: the other handlers and the chat read it).
    Narrow on purpose (Opus review, 24 Nov): a cancel needs the verb NEXT TO a watch / alert word ("stop watching 0054",
    "cancel the alert"; never "cancel it, the truck is waiting"), a list is the whole sentence, an add needs an arrival
    clause (when / once / as soon as ...; "if" only with a verb of coming, never "tell me if X is ready", which is a status
    question) and a file as its subject (a reference, a kind word, or it / the file ...). Gate passes, trucks, workers
    are never files. Arabic needs an arrival verb; a bare "تابع" is nothing."""
    t, lang = _norm(text)
    if not t or len(t) > 260:
        return None
    t = re.sub(r"[،؛؟!?,;:.“”\"()]+", " ", t)
    t = " ".join(t.split())
    if not t:
        return None
    specs = TX._find_specs(t)
    keys = {s[2] for s in specs}
    spec = specs[0][2] if len(keys) == 1 else None
    many = len(keys) > 1
    tokenless = re.sub(r"(?<![A-Za-z0-9])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+){2,}", " ", t)
    rev = next((r for *_x, r in specs if r is not None), None)
    m = TX._REV_NUM.search(tokenless)
    if m:
        rev = int(next(g for g in m.groups() if g))
    nums = re.findall(r"(?<![A-Za-z0-9])0*(\d{1,4})(?![A-Za-z0-9])", TX._REV_NUM.sub(" ", tokenless))
    num = int(nums[0]) if (spec is None and len(nums) == 1 and not many) else (spec[2] if spec else None)
    kind = kind_of(t, bool(spec or many))
    ar = lang == "ar"
    everything = bool(_AR_ALL.search(t)) if ar else bool(_ALL_WORDS.search(t))
    named = bool((_AR_NAMED if ar else _EN_NAMED).search(t))
    watchword = bool((_AR_WATCHWORD if ar else _EN_WATCHWORD).search(t))

    def mk(act: str, strong: bool = False) -> WatchAsk:
        return WatchAsk(act, lang, spec, num, rev, kind, many, everything, strong or bool(spec or kind), named, watchword)
    if (ar and _AR_CANCEL.search(t)) or (not ar and _EN_CANCEL.search(t)):
        return mk("cancel", strong=True)
    if (ar and _AR_LIST.search(t)) or (not ar and _EN_LIST.search(t)):
        return mk("list", strong=True)
    if not ar and _EN_NEG.search(t):
        return None                                  # "no need to inform me", "don't tell me": never a request
    if spec is None and not many and (_AR_OTHER.search(t) if ar else _EN_OTHER.search(t)):
        return None                                  # a gate pass, a truck, a worker: not a file
    if ar:
        file_noun = bool(spec or many or kind or _AR_FILE.search(t))
        when, cond = _AR_WHEN.search(t), _AR_IF.search(t)
        asks = bool((_AR_WATCH.search(t) and (file_noun or when or cond))
                    or (_AR_TRIGGER.search(t) and (when or cond))
                    or (_AR_SEND.search(t) and file_noun and when))
        subject = True                               # Arabic leaves the subject out ("لما يوصل")
    else:
        w1, w2 = _EN_WHEN.search(t), _EN_WHEN_NOW.search(t)
        asks = bool(_EN_WATCH.search(t) or (_EN_TRIGGER.search(t) and w1 and not _EN_PAST.search(w1.group(0)))
                    or (_EN_SEND.search(t) and w2 and not _EN_PAST.search(w2.group(0))))
        if asks and not _EN_WATCH.search(t) and _EN_QUESTION.search(t):
            asks = False
        subject = bool(spec or many or kind or _EN_SUBJECT.search(t))
    if not asks or not subject:
        return None
    return mk("add")


# ---------------------------------------------------------------- reading the bot's own cards
_REV_IN_CARD = re.compile(r"(?:\bRev|مراجعة|ريف)\s*(\d{1,2})\b", re.I)


def card_rev(text: str) -> int | None:
    m = _REV_IN_CARD.search(FR._norm_ar(str(text or "")) if FR.lang_of(text) == "ar" else str(text or ""))
    return int(m.group(1)) if m else None


def sheet_gap_in(text: str) -> bool:
    """Does this message of ours carry the row 'Comment sheet: not in yet (checked the office server and Gmail)' (TX.sheet_gap_row)?
    Since the one-message rule the missing sheet rides on the caption of the file that WAS sent, never on a card of its own.
    The rows that say the sheet is inside the returned package, or apart from it, are not gaps."""
    for ln in str(text or "").replace("*", "").splitlines():
        for lang, t in TX.TEXT.items():
            m = re.match(r"^\S{1,4}\s+" + re.escape(t["l_sheet"]) + r":\s*(.+)$", ln.strip())
            if m:
                v = m.group(1).strip().lower()
                if v.startswith(t["sheet_not_in"].lower()) or v.startswith(t["cs_refers"].lower()):
                    return True
    return False


def missing_kind(text: str) -> str | None:
    """The watch kind a 'not found' / 'not available yet' card of ours is about ('comment_sheet', 'commented', 'full',
    'returned'; '' for a kind nobody waits for, e.g. a fresh cover), or None when the message is not such a card. A file
    caption (or a page-count card) with the comment-sheet gap row is about the comment sheet. The 'Not available locally'
    page-count card is none of these: it names no kind and no sheet, so it is no watch context (a swipe-reply to it asks
    which kind)."""
    lines = [ln for ln in str(text or "").replace("*", "").splitlines() if ln.strip()]
    if not lines:
        return None
    if sheet_gap_in(text):
        return W_COMMENT
    head = re.sub(r"^[^\w؀-ۿ]+", "", lines[0]).strip().lower()
    for t in TX.TEXT.values():
        for hk in ("h_not_found", "h_not_yet"):
            pre, _s, post = t[hk].partition("{kind}")
            m = re.fullmatch(re.escape(pre.lower()) + r"(.+?)" + re.escape(post.lower()), head)
            if not m:
                continue
            word = m.group(1).strip()
            for k, v in t["kind_miss"].items():
                if v.lower() == word:
                    return {TX.COMMENT: W_COMMENT, CS.COMMENTED: W_COMMENTED, TX.FULL: W_FULL, TX.FULL_RETURNED: W_FULL,
                            TX.ALL: W_RETURNED}.get(k, "")
    return None


def _sha(path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


# ---------------------------------------------------------------- the store
class WatchStore:
    """<state dir>/file_watches.json: {"watches": {id: record}, "last": {sender key: the last not-found card}}.
    Read from disk on every call (a restart, another process or a test sees the same file); a damaged file is empty."""

    def __init__(self, path, clock=time.time, log=None):
        self.path, self.clock, self.log = Path(path), clock, log
        self._lock = threading.RLock()

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        w, last, mail = d.get("watches"), d.get("last"), d.get("mail")
        return {"watches": w if isinstance(w, dict) else {}, "last": last if isinstance(last, dict) else {},
                "mail": mail if isinstance(mail, dict) else {}}

    def _save(self, d: dict) -> None:
        now = self.clock()
        d["watches"] = {k: v for k, v in d["watches"].items() if isinstance(v, dict) and (
            v.get("status") in LIVE or now - float(v.get("ended") or now) <= KEEP_ENDED_S)}
        d["last"] = {k: v for k, v in d["last"].items() if isinstance(v, dict) and now - float(v.get("ts") or 0) <= CONTEXT_S}
        FR.write_state(self.path, json.dumps(d, ensure_ascii=False), self.log)

    @staticmethod
    def wid(skey: str, ref, rev: int, kind: str) -> str:
        return hashlib.sha1(f"{skey}|{tuple(ref)}|{rev}|{kind}".encode("utf-8")).hexdigest()[:16]

    def add(self, skey: str, ref: tuple, rev: int, kind: str, lang: str, label: str, expire_days: float,
            cap: int) -> tuple[str, dict | None]:
        """-> ("new" | "dup" | "cap", the record)."""
        with self._lock:
            d = self._load()
            wid = self.wid(skey, ref, rev, kind)
            old = d["watches"].get(wid)
            if old and old.get("status") in LIVE:
                return "dup", old
            if sum(1 for v in d["watches"].values() if v.get("skey") == skey and v.get("status") in LIVE) >= cap:
                return "cap", None
            now = self.clock()
            rec = {"id": wid, "skey": skey, "ref": list(ref), "rev": rev, "kind": kind, "lang": lang, "label": label[:80],
                   "created": now, "expires": now + expire_days * 86400, "status": "active", "ended": None,
                   "fails": 0, "mail_try": 0}
            d["watches"][wid] = rec
            self._save(d)
            return "new", rec

    def _is_active(self, v: dict) -> bool:
        if v.get("status") == "active":
            return True
        return (v.get("status") == "notifying" and not v.get("pending")
                and self.clock() - float(v.get("claimed") or 0) > CLAIM_S)

    def pending(self) -> list[dict]:
        """Watches claimed for a notification whose file is still held by the outbox (a deferred item): confirmed or given
        back on a later round, never resent while the item is queued."""
        with self._lock:
            ws = [v for v in self._load()["watches"].values() if v.get("status") == "notifying" and v.get("pending")]
        return sorted(ws, key=lambda v: v.get("created") or 0)

    def active(self, skey: str | None = None) -> list[dict]:
        with self._lock:
            ws = [v for v in self._load()["watches"].values() if self._is_active(v)
                  and (skey is None or v.get("skey") == skey)]
        return sorted(ws, key=lambda v: v.get("created") or 0)

    def failed(self) -> list[dict]:
        """Watches that ended 'failed' lately (for the panel list)."""
        now = self.clock()
        with self._lock:
            ws = [v for v in self._load()["watches"].values()
                  if v.get("status") == "failed" and now - float(v.get("ended") or now) <= FAILED_SHOWN_S]
        return sorted(ws, key=lambda v: v.get("created") or 0)

    def update(self, wid: str, **kw) -> None:
        with self._lock:
            d = self._load()
            if wid in d["watches"]:
                d["watches"][wid].update(kw)
                self._save(d)

    def end(self, wid: str, status: str) -> bool:
        """End a live watch. Never overwrites an ended one: a 'cancelled' stays cancelled. -> whether it ended now."""
        with self._lock:
            d = self._load()
            v = d["watches"].get(wid)
            if not v or v.get("status") not in LIVE:
                return False
            v.update(status=status, ended=self.clock())
            self._save(d)
            return True

    def claim(self, wid: str) -> bool:
        """Take an active watch for a notification (under the lock, from the stored status): False when it was cancelled,
        expired or taken meanwhile."""
        with self._lock:
            d = self._load()
            v = d["watches"].get(wid)
            if not v or not self._is_active(v):
                return False
            v.update(status="notifying", claimed=self.clock(), pending=[])
            self._save(d)
            return True

    def release(self, wid: str, **kw) -> None:
        """Give a claimed watch back (held, or the delivery failed): active again, unless it ended meanwhile."""
        with self._lock:
            d = self._load()
            v = d["watches"].get(wid)
            if v and v.get("status") == "notifying":
                v.update(status="active", claimed=None, pending=[], **kw)
                self._save(d)

    def expire_due(self) -> list[dict]:
        now = self.clock()
        out = []
        with self._lock:
            d = self._load()
            for v in d["watches"].values():
                if (self._is_active(v) or (v.get("status") == "notifying" and v.get("pending"))) \
                        and float(v.get("expires") or 0) <= now:
                    v.update(status="expired", ended=now)
                    out.append(dict(v))
            if out:
                self._save(d)
        return out

    def note_missing(self, skey: str, ref: tuple, rev: int | None, kind: str) -> None:
        with self._lock:
            d = self._load()
            d["last"][skey] = {"ref": list(ref), "rev": rev if isinstance(rev, int) else None, "kind": kind or "",
                               "ts": self.clock()}
            self._save(d)

    def clear_missing(self, skey: str) -> None:
        """Another card (a served file, a caption) replaced the 'not found' one: it is no context any more."""
        with self._lock:
            d = self._load()
            if skey in d["last"]:
                del d["last"][skey]
                self._save(d)

    def last_missing(self, skey: str, max_age: float = CONTEXT_S) -> dict | None:
        with self._lock:
            e = self._load()["last"].get(skey)
        if isinstance(e, dict) and isinstance(e.get("ref"), list) and len(e["ref"]) == 3 \
                and 0 <= self.clock() - float(e.get("ts") or 0) <= max_age:
            return e
        return None

    # ---- the exact Gmail fetch budget (per day, per item)
    def _day(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self.clock()))

    def mail_allowed(self, ref, rev) -> bool:
        with self._lock:
            m = self._load()["mail"]
            n = int(m.get("n") or 0) if m.get("day") == self._day() else 0
            empty = int(((m.get("per") or {}).get(f"{tuple(ref)}|{rev}") or {}).get("empty") or 0)
        return n < MAIL_PER_DAY and empty < MAIL_EMPTY_MAX

    def mail_used(self, ref, rev, found: bool) -> None:
        """One exact fetch was made; `found`: it brought the file (a fetch that found nothing counts against the item)."""
        with self._lock:
            d = self._load()
            m = d["mail"]
            if m.get("day") != self._day():
                m["day"], m["n"] = self._day(), 0
            m["n"] = int(m.get("n") or 0) + 1
            per = m.setdefault("per", {})
            e = per.setdefault(f"{tuple(ref)}|{rev}", {"empty": 0})
            e["empty"] = 0 if found else int(e.get("empty") or 0) + 1
            if len(per) > 200:
                m["per"] = dict(list(per.items())[-100:])
            self._save(d)

    def counts(self) -> dict:
        with self._lock:
            ws = list(self._load()["watches"].values())
        out: dict = {}
        for v in ws:
            out[v.get("status")] = out.get(v.get("status"), 0) + 1
        return out


# ---------------------------------------------------------------- the cards
def _card(lang: str, head_key: str, rows=(), items=(), foot_key: str = "", icon: str = ICON_WATCH,
          max_chars: int = HS.MAX_CHARS, **fmt) -> str:
    t = TEXT[lang]
    return TX._house_card(icon, t[head_key].format(**fmt), rows, items, t[foot_key].format(**fmt) if foot_key else "",
                          max_chars)


def watching_text(lang: str, label: str, rev: int, kind: str, num: int, head: str = "h_watching") -> str:
    t = TEXT[lang]
    return _card(lang, head, [(HS.ICON_REF, t["l_ref"], f"{label} {TX.TEXT[lang]['rev_word']} {rev}"),
                              (TX.QUIET, t["l_kind"], t["kind"][kind]), (TX.QUIET, t["l_note"], t["n_watch"]),
                              (TX.QUIET, t["l_checks"], t["n_checks"])], foot_key="f_watching", num=f"{num:04d}")


def note_text(lang: str, head_key: str, note_key: str, foot_key: str, icon: str = ICON_WATCH, **fmt) -> str:
    t = TEXT[lang]
    return _card(lang, head_key, [(TX.QUIET, t["l_note"], t[note_key].format(**fmt))], foot_key=foot_key, icon=icon, **fmt)


def age_text(lang: str, seconds: float) -> str:
    t = TEXT[lang]
    s = max(0.0, seconds)
    if s >= 86400:
        return t["days"].format(n=int(s // 86400))
    if s >= 3600:
        return t["hours"].format(n=int(s // 3600))
    return t["mins"].format(n=max(1, int(s // 60)))


def list_text(lang: str, watches: list[dict], now: float, max_chars: int = HS.MAX_CHARS, which: bool = False) -> str:
    t = TEXT[lang]
    if not watches:
        return note_text(lang, "h_none", "n_none", "f_none")
    items = [HS.item(i, TX.key_of(tuple(w["ref"])), f"{TX.TEXT[lang]['rev_word']} {w['rev']} · {t['kind'][w['kind']]} · "
                     f"{age_text(lang, now - float(w.get('created') or now))}") for i, w in enumerate(watches, 1)]
    return _card(lang, "h_which_stop" if which else "h_list", items=items,
                 foot_key="f_which_stop" if which else "f_list", max_chars=max_chars, n=len(watches))


def arrived_text(lang: str, kind: str, label: str, rev: int, rec: dict | None, nofile: bool = False,
                 max_chars: int = HS.MAX_CHARS, via: str = "") -> str:
    """'🔔 Comment sheet arrived': Ref, Title, Status, Returned (the log's own facts, as every cover sheet caption)."""
    t = TEXT[lang]
    rows = TX.rec_rows(lang, label, rev, rec, kind=TX.COMMENT)
    if nofile:
        rows = rows + [(TX.QUIET, t["l_note"], t["n_nofile"])]
    foot = t["f_nofile"] if nofile else ""
    head = t["arrived"][kind] + (" " + t[via] if via else "")      # names what is really sent: "(returned package)"
    return TX._house_card(ICON_WATCH, head, rows, (), foot, max_chars)


# ---------------------------------------------------------------- the watcher
class FileWatcher:
    """One per Pilot. `answer` (a message) and `tick` (the round) are the only two entry points the pilot calls."""

    def __init__(self, pilot, threaded: bool = True):
        self.p = pilot
        self.cfg = pilot.cfg
        self.s = settings(self.cfg)
        self._quiet_skipped = set()                      # watches whose last round skipped the share
        self.store = WatchStore(pilot.state.path.parent / "file_watches.json", clock=pilot.clock, log=pilot.log)
        self.threaded = threaded
        self._lock = threading.Lock()                 # one round at a time
        self._mail_sem = threading.Semaphore(1)       # one claude -p of the watcher at a time
        self._last_check: float | None = None
        self._last_sig = None
        self._more = False
        self._mail_round = 0
        self._last_light: float | None = None
        self._thread: threading.Thread | None = None
        self.sync_state = None                        # the autosync state file (tests point it elsewhere)

    # ---- the pilot's hooks
    def note_card(self, hkey: str, text: str, ref, rev) -> None:
        """Every cover sheet card the pilot sends: a 'not found' one is the context of a later 'let me know'."""
        try:
            kind = missing_kind(text)
            if kind is not None and ref and len(ref) == 3:
                self.store.note_missing(hkey, tuple(ref), rev, kind)
            elif kind is None:
                self.store.clear_missing(hkey)            # a served file / another card replaced the 'not found' one
        except Exception as ex:                       # never a path or data in the log
            self.p.log(f"watcher: context not kept {type(ex).__name__}")

    def active(self) -> bool:
        return self.s["enabled"]

    def _cache(self):
        s = TX.settings(self.cfg)
        return TX.Cache(s["dir"]) if (s["enabled"] and s["dir"] is not None) else None

    # ---- messages
    def answer(self, sender: str, role, events: list[dict], origin_ts: float) -> set:
        """Watch requests (register / cancel / list) of this job, answered from code. -> the event ids taken."""
        p = self.p
        if not self.s["enabled"] or any(e["kind"] == "media" for e in events):
            return set()
        done: set = set()
        hkey, priv = p.state.hid(sender), FR.is_privileged(role)
        skey = p._sender_key(sender) if p._gatepass_role(role) else ""
        if skey and (p.flow.open_request(skey) is not None or p.flow.store.peek_ask(skey) is not None):
            return set()                              # an open gate pass request owns the words
        for e in events:
            text = (e["text"] or "").strip()
            ask = parse(text) if text else None
            if ask is None:
                continue
            key = "watch:" + p.state.hid(f"{sender}|{e['message_id']}")
            if not priv:
                if not (ask.act == "add" and ask.spec is not None and ask.named):
                    continue                          # nothing is taken from a site user's chat: it falls through, silently
                p.log(f"pilot: watch refused role={FR.RL.normalize_role(role)}")
                p._refuse_once(sender, hkey, note_text(ask.lang, "h_refused", "n_refused", "f_refused", icon="\U0001F512"),
                               key, origin_ts)
                done.add(e["eid"])
                continue
            quote = p._quote_of(sender, e["message_id"])
            try:
                if ask.act == "list":
                    msg = list_text(ask.lang, self.store.active(hkey), p.clock(), p.outbox.max_chars)
                elif ask.act == "cancel":
                    msg = self._cancel(hkey, ask, quote)
                else:
                    msg = self._register(sender, hkey, ask, quote)
                    if msg is None:
                        continue                      # a bare "let me know when it is ready": not ours, the chat reads it
            except Exception as ex:                   # never a path or data in the log
                p.log(f"pilot: watch error {type(ex).__name__}")
                continue
            p._style_check("transmittal", msg)
            p._send_text(sender, msg, key, origin_ts, "transmittal")
            done.add(e["eid"])
            if ask.act == "add" and msg.startswith(f"{ICON_WATCH} *{TEXT[ask.lang]['h_watching']}*"):
                self._after_register(hkey)
        return done

    def _resolve(self, hkey: str, ask: WatchAsk, quote: dict | None) -> dict | None:
        """{"ref", "rev", "kind"} from the words, else the card swipe-replied to, else the last 'not found' card; None when
        nothing names a reference."""
        p = self.p
        ref, rev, kind, ctx = None, ask.rev, ask.kind, {}
        if quote is not None and quote["is_from_me"]:
            qref = TX.single_ref(quote["text"])
            if qref is not None:
                ctx = {"ref": qref, "rev": card_rev(quote["text"]), "kind": missing_kind(quote["text"]) or ""}
        if not ctx:                                   # the last 'not found' card: 10 min for a bare pronoun, 6 h when a kind is named
            last = self.store.last_missing(hkey, CONTEXT_S if ask.kind else PRONOUN_CONTEXT_S)
            if last is not None:
                ctx = {"ref": tuple(last["ref"]), "rev": last.get("rev"), "kind": last.get("kind") or "", "card": True}
        if ask.spec is not None:
            disc = ask.spec[1]
            if disc is not None:
                ref = (ask.spec[0], disc, ask.spec[2])
            else:
                cands = TX.ref_candidates(self.cfg, ask.spec[0], ask.spec[2])
                if not cands:
                    return {"unknown": f"{ask.spec[0]}-{ask.spec[2]:04d}"}
                if len(cands) > 1:
                    return None
                ref = cands[0]
        elif ask.many:
            return None
        else:
            ref = ctx.get("ref")
        if ref is None:
            return None
        same = bool(ctx) and tuple(ctx["ref"]) == tuple(ref)
        if rev is None and same:
            rev = ctx.get("rev")
        if not kind and same:
            kind = ctx.get("kind") or ""
            if not kind:
                return {"ask_kind": True}             # the card was about a kind nobody waits for (a fresh cover): ask, never guess
        return {"ref": tuple(ref), "rev": rev, "kind": kind or W_RETURNED}

    def _register(self, sender: str, hkey: str, ask: WatchAsk, quote: dict | None) -> str | None:
        p, lang = self.p, ask.lang
        got = self._resolve(hkey, ask, quote)
        if got is None:
            if not (ask.strong or ask.watchword):
                return None                           # no file named, no fresh card, no "watch" word: not a watch request
            return note_text(lang, "h_which", "n_which", "f_which", icon=TX.ICON_SEARCH)
        if "ask_kind" in got:
            return note_text(lang, "h_which", "n_which_kind", "f_which_kind", icon=TX.ICON_SEARCH)
        if "unknown" in got:
            return TX.unknown_text(lang, got["unknown"])
        ref, kind = got["ref"], got["kind"]
        logged = TX.log_revs(self.cfg, ref)
        if not logged:
            return TX.unknown_text(lang, TX.key_of(ref)) if TX._log_readable(self.cfg) else TX.no_log_text(lang)
        revs = sorted(logged)
        rev = got["rev"] if got["rev"] is not None else max(revs)
        if rev not in logged:
            return TX.no_rev_text(lang, logged[max(revs)]["ref"], rev, revs)
        label = logged[rev].get("ref") or TX.key_of(ref)
        status, rec = self.store.add(hkey, ref, rev, kind, lang, label, self.s["expire_days"], self.s["max_per_sender"])
        if status == "cap":
            return note_text(lang, "h_cap", "n_cap", "f_cap", n=self.s["max_per_sender"])
        p.log(f"pilot: watch {'registered' if status == 'new' else 'repeated'} kind={kind}")
        p._mem(sender, ref_key=TX.key_of(ref), rev=rev, kind=TEXT["en"]["kind"][kind].lower(),
               state=f"watching for the {TEXT['en']['kind'][kind].lower()} (a message follows here when it arrives)",
               ref_full=label)
        return watching_text(lang, label, rev, kind, ref[2], "h_already" if status == "dup" else "h_watching")

    def _after_register(self, hkey: str) -> None:
        """The file may already be there (it arrived between the card and the words): one cache-only look, no wait."""
        try:
            self.check(only_skey=hkey, sources=False)
        except Exception as ex:
            self.p.log(f"watcher: first look failed {type(ex).__name__}")

    def _cancel(self, hkey: str, ask: WatchAsk, quote: dict | None) -> str:
        lang = ask.lang
        mine = self.store.active(hkey)
        pick = mine
        if not ask.everything:
            ref = None
            if quote is not None and quote["is_from_me"]:
                ref = TX.single_ref(quote["text"])
            if ask.spec is not None:
                pick = [w for w in mine if w["ref"][0] == ask.spec[0] and w["ref"][2] == ask.spec[2]
                        and (ask.spec[1] is None or w["ref"][1] == ask.spec[1])]
            elif ask.num is not None:
                pick = [w for w in mine if w["ref"][2] == ask.num]
            elif ref is not None:
                pick = [w for w in mine if tuple(w["ref"]) == tuple(ref)]
            elif len(mine) > 1:
                return list_text(lang, mine, self.p.clock(), self.p.outbox.max_chars, which=True)
            if ask.rev is not None:
                pick = [w for w in pick if w["rev"] == ask.rev]
            if ask.kind:
                pick = [w for w in pick if w["kind"] == ask.kind]
        if not pick:
            return note_text(lang, "h_nothing", "n_nothing", "f_nothing", icon=ICON_STOP)
        for w in pick:
            self.store.end(w["id"], "cancelled")
        self.p.log(f"pilot: watch cancelled n={len(pick)}")
        t = TEXT[lang]
        if len(pick) == 1:
            w = pick[0]
            rows = [(HS.ICON_REF, t["l_ref"], f"{w.get('label') or TX.key_of(tuple(w['ref']))} "
                                                f"{TX.TEXT[lang]['rev_word']} {w['rev']}"),
                    (TX.QUIET, t["l_kind"], t["kind"][w["kind"]])]
            return _card(lang, "h_stopped", rows, icon=ICON_STOP)
        items = [HS.item(i, TX.key_of(tuple(w["ref"])), f"{TX.TEXT[lang]['rev_word']} {w['rev']} · {t['kind'][w['kind']]}")
                 for i, w in enumerate(pick, 1)]
        return _card(lang, "h_stopped", items=items, icon=ICON_STOP)

    # ---- the rounds
    def _signature(self):
        """What a sync changes: the cover sheet cache index, the Gmail index and the autosync state file (their
        modification times; nothing is read)."""
        paths = []
        s = TX.settings(self.cfg)
        if s["dir"] is not None:
            paths.append(Path(s["dir"]) / "index.sqlite")
        gi = (self.cfg.get("paths") or {}).get("gmail_index") if isinstance(self.cfg.get("paths"), dict) else None
        if isinstance(gi, str) and gi.strip():
            from zevbot.config import resolve_repo_path
            paths.append(Path(resolve_repo_path(gi)))
        if self.sync_state is None:
            from zevbot.config import REPO
            paths.append(Path(REPO) / "state" / "dc_autosync.json")
        else:
            paths.append(Path(self.sync_state))
        sig = []
        for q in paths:
            try:
                sig.append(q.stat().st_mtime_ns)
            except OSError:
                sig.append(None)
        return tuple(sig)

    def due(self) -> bool:
        return self.due_full() or self.due_pending()

    def due_pending(self) -> bool:
        """A held file is confirmed (or given back and resent) every few minutes: a LIGHT round, no lookups at all."""
        if not self.s["enabled"] or self._last_check is None:
            return False
        last = max(self._last_check, self._last_light or 0.0)
        return self.p.clock() - last >= MIN_GAP_S and bool(self.store.pending())

    def due_full(self) -> bool:
        """The full round: at start, every check_minutes, after a sync, or when a round left work over."""
        if not self.s["enabled"]:
            return False
        now = self.p.clock()
        if self._last_check is None:
            return True                               # after a start: the PC was off, look at once
        gap = now - self._last_check
        if self._more and gap >= MIN_GAP_S:
            return True
        if gap >= self.s["check_minutes"] * 60:
            return True
        return gap >= MIN_GAP_S and self._signature() != self._last_sig   # a sync just changed what is looked at

    def tick(self) -> list:
        """Pilot.tick(): start a round when one is due. The round runs in its own thread (the server look-up may take
        a minute; the heartbeat must not wait for it). -> [] (nothing is sent from here: the outbox does)."""
        try:
            full = self.due_full()
            light = not full and self.due_pending()
            if not (full or light) or not (self.store.active() or self.store.pending()):
                if self.s["enabled"] and self._last_check is None:
                    self._last_check, self._last_sig = self.p.clock(), self._signature()
                return []
            if not self.threaded:
                self.check(light=light)
                return []
            if self._thread is not None and self._thread.is_alive():
                return []
            self._thread = threading.Thread(target=self._guarded_check, args=(light,), name="zevbot-file-watch",
                                            daemon=True)
            self._thread.start()
        except Exception as ex:
            self.p.log(f"watcher: tick error {type(ex).__name__}")
        return []

    def wait(self, timeout: float = 30.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _guarded_check(self, light: bool = False) -> None:
        try:
            self.check(light=light)
        except Exception as ex:                       # no content in the log
            self.p.log(f"watcher: round error {type(ex).__name__}")

    def check(self, only_skey: str | None = None, sources: bool = True, light: bool = False) -> dict:
        """One round over the active watches (or one chat's, cache only). -> counts.
        light: only what a held file needs (confirm the pending ones, resend one that was given back, end what expired):
        cache reads only, never the office server or Gmail, and the 30-minute clock is not restarted."""
        from zevbot.outbox import kill_switch_active
        out = {"checked": 0, "found": 0, "sent": 0, "held": 0, "failed": 0, "expired": 0, "pending": 0}
        if not self.s["enabled"] or kill_switch_active(self.p.stop_file):
            return out
        if not self._lock.acquire(blocking=False):
            return out
        try:
            if light:
                sources, self._last_light = False, self.p.clock()
            elif only_skey is None:
                self._last_check, self._last_sig, self._more = self.p.clock(), self._signature(), False
            self._confirm_pending(out)                # a held file first: it may have gone out, or be gone
            if only_skey is None:
                out["expired"] = len(self.store.expire_due())     # then what is past its time (pending ones too)
            cache = self._cache()
            if cache is None:
                return out
            looked: set = set()
            servers = 0
            self._mail_round = 0
            # round-robin: the watch whose server look-up is the oldest goes first (a long list never starves the last ones)
            for w in sorted(self.store.active(only_skey), key=lambda v: (v.get("srv_at") or 0, v.get("created") or 0)):
                out["checked"] += 1
                sender = self.p.senders.get(w["skey"])
                if sender is None or not FR.is_privileged(self.p.role_fn(sender, self.cfg)):
                    self.store.end(w["id"], "cancelled")           # the sender or the role is gone: no message
                    continue
                hit = self._lookup(w, cache)
                if hit is None and sources:
                    servers += self._refresh(w, cache, looked, servers)
                    hit = self._lookup(w, cache)
                if hit is None:
                    continue
                out["found"] += 1
                if out["sent"] >= MAX_NOTIFY_PER_ROUND:
                    self._more = True
                    continue
                res = self._notify(w, sender, cache, hit)
                if res in out:
                    out[res] += 1
            return out
        finally:
            self._lock.release()

    def _ask_kind(self, kind: str) -> str:
        return {W_COMMENT: TX.COMMENT, W_COMMENTED: CS.COMMENTED, W_FULL: TX.FULL, W_RETURNED: TX.ALL}[kind]

    def _lookup(self, w: dict, cache) -> dict | None:
        """The same decision as the 'not found' path: the cache, and Pilot._tx_want says what a request of this kind
        sends. -> {"rec", "have", "send"} or None while nothing is there to send."""
        ref, rev, lang = tuple(w["ref"]), w["rev"], w.get("lang") or "en"
        logged = TX.log_revs(self.cfg, ref)
        rec = logged.get(rev)
        if rec is None:
            return None
        cache.drop_stale(ref, self.cfg)               # never send a sheet whose source is gone or changed
        have = cache.sheets(ref).get(rev, {})
        want, send = self.p._tx_want(TX.TxAsk(lang, ref, rev, self._ask_kind(w["kind"])), rec, have)
        if w["kind"] == W_RETURNED:                   # any returned file: the returned copies only (never a fresh cover)
            send = [k for k in send if k == CS.COMMENTED or k in TX.COMMENT_KINDS or k == TX.FULL_RETURNED]
        if w["kind"] == W_FULL and TX.is_returned(rec):
            # the full submittal of a RETURNED item is the returned package; the as-submitted copy that went out long ago is
            # not an arrival (only something new is announced)
            send = [k for k in send if k != TX.FULL]
            if TX.FULL_RETURNED not in send:
                return None
        send = [k for k in send if k in have]
        return {"rec": rec, "have": have, "send": send} if send else None

    _quiet_skipped: set = set()
    INDEX_FRESH_S = 2 * 3600                          # a crawl older than this is no proof that nothing arrived

    def _index_quiet(self, ref: tuple, rev, w: dict) -> bool:
        """True only when the file index can say that nothing arrived: it is complete, the share answered at its last crawl,
        that crawl is under INDEX_FRESH_S old and no row of this reference first appeared after the watch was made. Any
        doubt (no index, unreadable, a new row): False, and the look-up runs (index first, then the live walk).
        "Fresh" is the time of the last COMPLETE re-stat of every known folder (a budget-cut crawl round proves nothing about
        the watched folder), and a watch that was skipped last round is never skipped again."""
        if w["id"] in self._quiet_skipped:
            self._quiet_skipped.discard(w["id"])
            return False
        try:
            from zevbot import fileindex as FI
            fs = FI.settings(self.cfg)
            if not fs["enabled"] or fs["db"] is None or not Path(fs["db"]).exists():
                return False
            n = FI.arrivals(ref, rev, float(w.get("created") or 0), db=fs["db"])
            if n is None or n > 0:
                return False
            return FI.is_fresh(FI.freshness(db=fs["db"]), self.p.clock(), self.INDEX_FRESH_S)
        except Exception as ex:                       # never a path or a name in the log
            self.p.log(f"watcher: index look error {type(ex).__name__}")
            return False

    def _refresh(self, w: dict, cache, looked: set, servers_done: int) -> int:
        """Look where the 'not found' path looks, once per reference per round, with small budgets: the office server
        (find_on_server), then the Gmail index (an exact fetch only when the index SHOWS a return mail, at most one per
        round, six per day and three empty ones per item: after that the autosync round is the only fetcher). -> the number
        of server look-ups made (the round keeps a few of them)."""
        ref, rev = tuple(w["ref"]), w["rev"]
        made = 0
        s = TX.settings(self.cfg)
        roots = s["server_roots"] + s["local_roots"]
        if self.s["server_search"] and (ref, "srv") not in looked and self._index_quiet(ref, rev, w):
            # the file index completed a full re-stat recently and has seen nothing new for this reference since the watch
            # began: no share I/O this round, but never two rounds in a row (the next one always looks)
            looked.add((ref, "srv"))
            self._quiet_skipped.add(w["id"])
            self.store.update(w["id"], srv_at=self.p.clock())
            self.p.log("watcher: server look-up skipped (index quiet)")
        elif self.s["server_search"] and any(os.path.isdir(r) for r in roots):
            if (ref, "srv") in looked:
                self.store.update(w["id"], srv_at=self.p.clock())
            elif servers_done < self.s["max_server_lookups"]:
                looked.add((ref, "srv"))
                made = 1
                self.store.update(w["id"], srv_at=self.p.clock())
                try:
                    TX.find_on_server(cache, self.cfg, ref, log=self.p.log, budget_s=15.0, scan_budget_s=30.0, rev=rev,
                                      done=lambda: self._lookup(w, cache) is not None)
                except Exception as ex:
                    self.p.log(f"watcher: server look-up error {type(ex).__name__}")
        if (ref, rev, "mail") in looked:
            return made
        looked.add((ref, rev, "mail"))
        try:
            shown = TX.index_mail(self.cfg, ref, rev, "return")
        except Exception:
            shown = None
        if shown:                                     # the index SHOWS a return mail for this ref and revision
            cache.queue_fetch(ref, rev)               # the background mail fetch of the autosync round also takes it
            if (s["gmail_fetch"] and self._mail_round < MAIL_PER_ROUND and self.store.mail_allowed(ref, rev)
                    and self.p.clock() - float(w.get("mail_try") or 0) >= MAIL_RETRY_S
                    and self._mail_sem.acquire(blocking=False)):
                self._mail_round += 1
                self.store.update(w["id"], mail_try=self.p.clock())
                try:
                    TX.fetch_one(cache, self.cfg, self.p._tx_mail_fetcher(), ref, rev)
                except Exception as ex:
                    self.p.log(f"watcher: mail fetch error {type(ex).__name__}")
                finally:
                    self._mail_sem.release()
                self.store.mail_used(ref, rev, self._lookup(w, cache) is not None)
        return made

    def _gated(self, sender: str) -> bool:
        """Silent: nothing is sent (the watch stays and goes out when the mode allows it). Commands only does NOT hold it:
        a watch is an explicit order (Pilot._is_command), so its arrival is the answer to that order, whenever it comes
        (the arrival items carry the outbox origin "watch", which the gate passes). Checked BEFORE anything is queued, so a
        held notification is not counted as a refused reply."""
        return self.p.reply_modes.mode(sender) == RM.SILENT

    # delivered; or "unknown": the bridge was asked and may have delivered it, so it is NEVER resent (a duplicate file is
    # worse than a doubtful one; the outbox already says "manual review"). A "deferred" file is not persisted over a restart,
    # so it is not "done" either: the watch stays claimed and is confirmed on a later round (_confirm_pending).
    GOOD = ("sent", "dry_run", "unknown", "sending")
    HELD = ("reply_mode_held", "kill_switch")         # the mode or the kill switch says wait: the watch stays, no failure counted

    def _state(self, key: str, flushed: list) -> tuple[str, str]:
        """What became of one queued item: (status, reason). From the flush result, else the outbox's own record."""
        for it in flushed:
            if it.get("key") == key:
                return str(it.get("status") or ""), str(it.get("reason") or "")
        row, held = self.p.outbox.item_state(key)
        if held:
            return "deferred", ""
        return (str(row["status"]), str(row.get("reason") or "")) if row else ("unknown", "")

    def _notify(self, w: dict, sender: str, cache, hit: dict) -> str:
        """Queue the file with its 'arrived' card and mark the watch done ONLY when the outbox says it was sent or is held
        for pacing. A blocked or failed delivery gives the watch back (three failures: 'failed', shown in the panel, and
        one short card when the outbox allows it). -> sent | held | failed | skip."""
        if self._gated(sender):
            return "held"
        if not self.store.claim(w["id"]):
            return "skip"                             # cancelled, expired or taken since the round read it
        try:
            outcome, reason = self._send(w, sender, cache, hit)
        except Exception as ex:                       # never a path or data in the log
            self.p.log(f"watcher: notify error {type(ex).__name__}")
            outcome, reason = "fail", "error"
        if outcome == "ok":
            self.store.end(w["id"], "done")           # never over a 'cancelled': end() only ends a live watch
            return "sent"
        if outcome == "pending":
            self.store.update(w["id"], pending=list(reason), claimed=self.p.clock())   # stays claimed; no resend
            return "pending"
        if outcome == "held":
            self.store.release(w["id"])
            return "held"
        if outcome == "wait":
            return self._wait(w, sender, reason)
        return self._failed(w, sender, reason)

    def _wait(self, w: dict, sender: str, reason: str) -> str:
        """The cap or a bridge outage: the watch stays for the next round, with a new outbox key. Past MAX_WAITS each
        further try counts as a failure, so it ends."""
        waits = int(w.get("waits") or 0) + 1
        if waits > MAX_WAITS:
            return self._failed(w, sender, reason)
        self.store.release(w["id"], waits=waits, tries=int(w.get("tries") or 0) + 1)
        return "held"

    def _send(self, w: dict, sender: str, cache, hit: dict) -> tuple[str, str]:
        p, lang, kind = self.p, w.get("lang") or "en", w["kind"]
        ref, rev, rec, have, send = tuple(w["ref"]), w["rev"], hit["rec"], hit["have"], hit["send"]
        outbox = p.outbox
        rules = outbox.files["classes"]["request"]
        root = [Path(os.path.realpath(cache.root))]
        folder = outbox.recipient_folder(sender)
        label = rec.get("ref") or w.get("label") or TX.key_of(ref)
        maxc = outbox.max_chars
        stamp = (f"{int(float(w.get('created') or 0))}.{int(w.get('fails') or 0)}."        # a retry after a failure, or after
                 f"{int(w.get('tries') or 0)}")                                              # a vanished item, is a new key
        good = []
        for k in send:
            ok, why, size = FR.guard(have[k]["path"], root, [], frozenset({"pdf"}), rules["max_bytes"])
            if ok and why != "too_large" and have[k].get("sha256") and _sha(have[k]["path"]) == have[k]["sha256"] \
                    and folder is not None:
                good.append((k, size))
        names = [k for k, _s in good] or list(send)
        via = ("via_package" if kind == W_COMMENT and set(names) == {TX.FULL_RETURNED}
               else "as_returned" if kind == W_FULL and TX.FULL_RETURNED in names else "")
        keys: list[str] = []
        if not good:                                  # arrived, but no file can go: one card, and it is done
            card = arrived_text(lang, kind, label, rev, rec, nofile=True, max_chars=maxc, via=via)
            p._style_check("transmittal", card)
            key = f"watch:{w['id']}:{stamp}:card"
            item = outbox.enqueue(sender, card, key, p.clock(), klass="reply", origin="watch")
            if item["status"] != "queued" and item.get("reason") != "duplicate_key":
                return ("held" if item.get("reason") in self.HELD else "fail"), str(item.get("reason") or "")
            keys.append(key)
        for i, (k, size) in enumerate(good):
            part = (i + 1, len(good), have[k].get("pages") or 1) if k in TX.COMMENT_KINDS else None
            cap = arrived_text(lang, kind, label, rev, rec, max_chars=maxc, via=via) if i == 0 else \
                TX.caption(k, rec, ref, rev, lang, maxc, part, brief=True)
            p._style_check("transmittal", cap)
            copy = FR.copy_for_send(Path(have[k]["path"]), folder, f"w{w['id'][:8]}{k[:2]}{k[-1]}", max_bytes=size,
                                    name=TX.file_name(k, rec, ref, rev))
            key = f"watch:{w['id']}:{stamp}:{k}"
            item = outbox.enqueue_file(sender, copy, key, p.clock(), klass="request", origin="watch", caption=cap)
            if item["status"] == "queued" or item.get("reason") == "duplicate_key":
                keys.append(key)
            else:
                p.log(f"pilot: watch file refused:{item.get('reason')}")
                if not keys:
                    return ("held" if item.get("reason") in self.HELD else "fail"), str(item.get("reason") or "")
        flushed = outbox.flush()
        states = [self._state(key, flushed) for key in keys]
        held_keys = [key for key, (st, _r) in zip(keys, states) if st == "deferred"]
        if held_keys:                                 # held by pacing / the rate limit: the same keys are confirmed later
            return "pending", held_keys
        if any(st in self.GOOD for st, _r in states):
            p.log(f"pilot: watch notified kind={kind} files={len(keys)}")
            p._mem(sender, ref_key=TX.key_of(ref), rev=rev, state="delivered: the file that was watched", ref_full=label)
            return "ok", ""
        if any(r in self.HELD for _st, r in states):
            return "held", ""
        outcome = "wait" if all(r.split(":")[0] in _NOT_NOW for _st, r in states) else "fail"
        return outcome, ";".join(f"{st}:{r}" for st, r in states)[:80]

    def _confirm_pending(self, out: dict) -> None:
        """A file the outbox held (a deferred item) is confirmed here, on a later round, from the outbox's own record:
          still queued in this process        -> wait (the same key: nothing is queued again)
          sent / dry run / unknown            -> done
          a deferred row nobody holds any more (the bot restarted: held files are not saved) -> given back WITHOUT a failure,
                                                with a new key, so the next round sends it again
          blocked / failed / expired          -> a failure (three of them end the watch as failed)."""
        for w in self.store.pending():
            sender = self.p.senders.get(w["skey"])
            if sender is None:
                self.store.end(w["id"], "cancelled")
                continue
            res = []
            for key in w.get("pending") or []:
                row, held = self.p.outbox.item_state(key)
                if held:
                    res.append("wait")
                elif row is None or row["status"] in ("deferred", "queued"):
                    res.append("gone")                # nobody holds it and it never reached the bridge: sent again, new key
                elif row["status"] in ("sent", "dry_run", "unknown", "sending"):   # "sending" may have been delivered: never resent
                    res.append("ok")
                else:
                    res.append(f"bad:{row['status']}:{row.get('reason') or ''}")
            if "wait" in res:
                out["pending"] += 1
                continue
            if "ok" in res:
                self.store.end(w["id"], "done")
                self.p.log(f"pilot: watch notified kind={w['kind']} (confirmed after a hold)")
                self.p._mem(sender, ref_key=TX.key_of(tuple(w["ref"])), rev=w["rev"],
                            state="delivered: the file that was watched", ref_full=w.get("label") or "")
                out["sent"] += 1
            elif "gone" in res:
                self.store.release(w["id"], tries=int(w.get("tries") or 0) + 1)
            elif all(r.split(":")[2] in _NOT_NOW for r in res):          # "bad:<status>:<reason>"
                out["failed" if self._wait(w, sender, res[0]) == "failed" else "held"] += 1
            else:
                self._failed(w, sender, next((r for r in res if r.startswith("bad")), "bad"))
                out["failed"] += 1

    def _failed(self, w: dict, sender: str, reason: str) -> str:
        """The delivery did not happen (blocked by the daily cap or the transport, a refused file ...). The watch is given
        back; after MAX_FAILS it ends 'failed' (visible in the panel) and ONE short card says so when the outbox allows it."""
        fails = int(w.get("fails") or 0) + 1
        self.p.log(f"pilot: watch delivery failed n={fails} reason={reason.split(':')[-1][:30]}")
        if fails < MAX_FAILS:
            self.store.release(w["id"], fails=fails)
            return "failed"
        self.store.update(w["id"], fails=fails)
        if self.store.end(w["id"], "failed"):
            try:
                lang = w.get("lang") or "en"
                card = note_text(lang, "h_undelivered", "n_undelivered", "f_undelivered", icon="⚠️")
                self.p._style_check("transmittal", card)
                self.p.outbox.enqueue(sender, card, f"watch:{w['id']}:{int(float(w.get('created') or 0))}:fail",
                                      self.p.clock(), klass="reply", origin="watch")
                self.p.outbox.flush()
            except Exception as ex:
                self.p.log(f"watcher: failure card not sent {type(ex).__name__}")
        return "failed"

    # ---- the panel
    def summary(self) -> list[dict]:
        """Active and lately failed watches for the panel: reference, kind, status and age only (no sender, no number)."""
        now = self.p.clock()
        return [{"ref": TX.key_of(tuple(w["ref"])), "rev": w["rev"], "kind": w["kind"], "status": w["status"],
                 "age_days": round((now - float(w.get("created") or now)) / 86400, 1)}
                for w in self.store.active() + self.store.failed()]
