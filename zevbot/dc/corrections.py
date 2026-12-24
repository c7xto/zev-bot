"""Learning from the owner's corrections of a DC answer.

When an OWNER (approvals.owners) answers the bot's last DC answer with a SHORT CORRECTION, the question, the reference,
the bot's claim and the owner's words go to the local corrections table and the review queue
(brain/review_queue.jsonl). A human or a Fable check turns a reviewed entry into a bench case; nothing changes an
answer automatically. The owner gets ONE short reply.

A short correction is the whole message starting with a correction word ("wrong", "incorrect", "not correct", "❌",
"غلط", "خطأ" - Arabic as whole words) whose tail is EMPTY or reads only as a DC value about the answered item: a
revision, a date, a status / code word, "it is / it was / should be ...", or the same reference (an ALLOWLIST: "wrong
date on the delivery note", "wrong, remind me tomorrow", "wrong chat" are not corrections). Never with gate pass words,
a question or a negation. The window is short (5 minutes after the answer) and closes as soon as the owner sends any
other message. The bridge passes no quote-reply context, so a quoted reply follows the same rule. Non-owners are never
learned from. Switch it off with dc.corrections.enabled = false. Everything stays in the local brain folder.
"""
from __future__ import annotations

import re

from zevbot.dc.brainstore import BrainStore

MAX_AGE_S = 5 * 60
MAX_LEN = 160
_WORD = ("(?:no[,.!]?\\s+)?(?:that'?s\\s+|this\\s+is\\s+|it'?s\\s+)?(?:wrong|incorrect|not\\s+correct|not\\s+right)"
         "|[❌✖✗✘❎]"                                          # ❌ ✖ ✗ ✘ ❎
         "|غلط|خطأ|خطا"                   # غلط خطأ خطا
         "|مو صح|مش صح|غير صحيح")
_SHORT = re.compile("^\\s*(?:هذا\\s+|هذي\\s+)?(?:" + _WORD + ")(?!\\w)"
                    "[\\s!.,:;\\-\u2013\u2014\u060c]*(?P<value>.*)$", re.I | re.S)
_GATE = re.compile("\\b(?:gate\\s*pass(?:es)?|pass(?:es)?|plate|driver|truck|vehicle|cancel|edit|approve)\\b"
                   "|بوابة|تصريح|لوحة"
                   "|سائق|شاحنة|إلغاء"
                   "|الغاء", re.I)                     # بوابة تصريح لوحة سائق شاحنة إلغاء الغاء
_QUESTION = re.compile("[?؟]|(?<!\\w)(?:ليش|لماذا|شو|"
                       "ايش|متى|كيف|هل|وين)(?!\\w)")
_NEG = re.compile("\\b(?:nothing|not|no|never|isn'?t|wasn'?t)\\s+(?:\\w+\\s+)?(?:wrong|incorrect)\\b|not\\s+right\\s+now"
                  "|(?<!\\w)(?:مو|مش|ما في)\\s+غلط", re.I)

# the tail grammar: once the VALUES (a revision, a date, a status phrase, "code / status X", the same reference) are
# taken out, only framing words may remain, and a non-empty tail must hold at least one value. Numbers count only
# inside a revision or a date; request words ("status of", "send", "show", "sent") never pass.
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_DAY = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|yesterday|today)"
_VALUES = [
    re.compile(r"\b(?:rev(?:ision)?\.?\s*0*\d{1,3}|r\d{1,3})\b", re.I),                       # Rev 2, Rev.02, Rev02, R2
    re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH + r"\b(?:\s+\d{4})?|\b" + _MONTH +
               r"\s+\d{1,2}(?:st|nd|rd|th)?\b|\b\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}\b|\b" + _DAY + r"\b", re.I),
    re.compile(r"\b(?:code|status)\s+(?:is\s+)?[abcd]\b", re.I),                              # code B, status is B
    re.compile(r"\bapproved(?:\s+(?:as\s+noted|with\s+comments?))?\b|\brevise\s*(?:and|&)\s*resubmit\b|"
               r"\bnot\s+approved\b|\brejected\b|\bunder\s+review\b|\bwithdrawn\b|\bresponded\b|\breturned\b", re.I),
    re.compile("(?:ال)?مراجعة\\s*\\d{1,3}|يوم\\s*\\d{1,2}|"
               "مرفوض|معتمد|مسحوب|"
               "رجعت|انرجع|رجع|عاد"),
    re.compile(r"^\s*(?:the\s+)?rev(?:ision)?\s*$", re.I),                                     # "wrong rev"
]
_FRAME = {"it", "its", "it's", "is", "was", "should", "be", "the", "on", "in", "not", "still", "actually", "this",
          "هو", "هي", "كان", "في", "بتاريخ"}
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_WORDISH = re.compile(r"[A-Za-z][A-Za-z']*|\d+|[ء-ي]+")   # Arabic letters only (not the Arabic comma)


def _tail_ok(value: str, ref_key: str = "") -> bool:
    from zevbot.dc.refs import parse_refs
    v = (value or "").translate(_ARABIC_DIGITS).strip()
    if not re.search(r"\w", v):
        return True                                  # empty, or only punctuation / an emoji
    for p in parse_refs(v):                          # a reference in the tail must be exactly the answered item
        if not ref_key or p["key"].upper() != ref_key.upper():
            return False
    v = re.sub(r"\b[A-Za-z]{2,4}(?:-[A-Za-z0-9]{1,6}){2,}\b", " ", v)     # the (matching) reference itself
    found = False
    for rx in _VALUES:
        v, n = rx.subn(" ", v)
        found = found or n > 0
    if not found:
        return False
    return all(w.lower() in _FRAME for w in _WORDISH.findall(v))


def is_correction(text: str, ref_key: str = "") -> bool:
    t = (text or "").strip()
    if not t or len(t) > MAX_LEN or _GATE.search(t) or _QUESTION.search(t) or _NEG.search(t):
        return False
    if re.fullmatch(r"(?:no[,.!]?\s+)?not\s+right[\s!.]*", t, re.I):
        return False                                 # a bare "not right" is too vague ("not right now", "not right?")
    m = _SHORT.match(t)
    return bool(m) and _tail_ok(m.group("value"), ref_key)


class Corrections:
    def __init__(self, store: BrainStore, owners, sender_key=None, max_age_s: float = MAX_AGE_S):
        self.store = store
        self.owners = {str(o) for o in owners or [] if o}
        self.sender_key = sender_key or (lambda jid: jid)
        self.max_age_s = max_age_s

    def handle(self, sender_jid: str, text: str, lang: str = "en") -> str | None:
        """The one reply when this is an owner's short correction of the last DC answer; None otherwise (the
        message then routes as usual, and any other owner message closes the correction window)."""
        if sender_jid not in self.owners:
            return None
        key = self.sender_key(sender_jid)
        ans = self.store.recall_answer(key, self.max_age_s)
        if ans is None:
            return None                                   # no recent DC answer to correct: not ours to take
        if not is_correction(text, ans.get("ref_key", "")):
            self.store.clear_answer(key)                  # anything else closes the window
            return None
        if not self.store.correction(key, text, ans):
            return None
        self.store.clear_answer(key)                      # one correction per answer
        return {"ar": "تم، سأتحقق منه.",
                "en": "Noted, I'll check it."}["ar" if lang == "ar" else "en"]


REPLY = {"en": "Noted, I'll check it.", "ar": "تم، سأتحقق منه."}
