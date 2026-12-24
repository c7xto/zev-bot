"""Deterministic reply parsing for the approval flow (no model anywhere).

One-word OK rule (owner, 2026-11-13): a message approves only when the whole message, trimmed and without
trailing . / !, is exactly one of OK_WORDS (ok, okay, yes, approve, approved, تمام, موافق, نعم, اوكي) or 👍,
alone or followed by one pass number ('ok 1016', 'تمام ١٠١٦', 'ok #1016'): the number picks one of several passes.
Anything else is not an approval; the engine answers an attempt at one ONCE with "reply OK" (approval_like).
Rejections are unchanged: no / لا / 👎 / REJECT <n> <reason> / NO <n> / cancel (a "no" without a reason is asked
why). Requesters never use approver-only words (approve, approved, موافق) as their go-ahead.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from zevbot import profile as P

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_TASHKEEL = re.compile("[ً-ٰٟـ]")
_TOKEN = re.compile(r"[^\W_]+", re.U)
NUM_RX = re.compile(r"(?<!\d)\d{1,9}(?!\d)")   # test-phase passes are 1, 2, ...
# a pass label before its number: "GP-1016", "TEST-2", "#1016"
_LABEL_RX = re.compile(r"\b(?:gp|test)-?(?=[0-9]{1,9}\b)|#(?=[0-9]{1,9}\b)", re.I)
# right-to-left / left-to-right marks and zero-width characters: invisible, dropped first. Bidi overrides and
# isolates (U+202A-202E, U+2066-2069) are NOT dropped: they can show 1016 for 6101, so a message with one is rejected.
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\ufeff"))


def _isnum(w: str) -> bool:
    """A pass number: ASCII digits only (clean() maps Arabic-Indic digits; superscripts and circled digits are
    not numbers, so int() never sees them)."""
    return w.isascii() and w.isdecimal()


def norm(w: str) -> str:
    """lower-case, strip Arabic marks/tatweel, unify alef/ya/ta-marbuta, collapse stretched letters."""
    w = _TASHKEEL.sub("", w.lower())
    w = re.sub("[أإآٱ]", "ا", w).replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"(\D)\1{2,}", r"\1", w)          # letters only: pass 1110 is never pass 10


def _n(*words):
    return frozenset(norm(w) for w in words)


def _words(key: str) -> frozenset:
    return _n(*P.get_strs("approvals." + key))


def _phrases(key: str) -> list:
    return [tuple(norm(x) for x in p) for p in P.get_list("approvals." + key)]


# the approval vocabulary is the project's usage (English and Arabic): profile `approvals.*`
REQ_ONLY_YES = _words("req_only_yes")
APP_ONLY_YES = _words("app_only_yes")
STRICT_YES = REQ_ONLY_YES | _words("yes")
LENIENT_YES = STRICT_YES | APP_ONLY_YES | _words("lenient_yes_extra")
REQ_ONLY_NO = _words("req_only_no")
APP_ONLY_NO = _words("app_only_no")
ANY_NO = _words("any_no")
STRICT_NO = REQ_ONLY_NO | ANY_NO
LENIENT_NO = STRICT_NO | APP_ONLY_NO
NO_PHRASES = _phrases("no_phrases")
YES_PHRASES = _phrases("yes_phrases")
BLOCKERS = _words("blockers")
YES_EMOJI = set("\U0001F44D\U0001F44C✅✔☑\U0001F197\U0001F4AF\U0001F91D\U0001F64C\U0001F64F")
NO_EMOJI = set("\U0001F44E❌✖⛔\U0001F6AB")
# words that show a message is an attempt at an approval / go-ahead (only to decide on the 'reply OK' hint)
APPROVAL_VOCAB = LENIENT_YES | REQ_ONLY_YES | APP_ONLY_YES
OVERRIDE_RX = re.compile(r"^\s*override\s+(\d{1,9})\s*$", re.I)


@dataclass(frozen=True)
class Reply:
    kind: str          # 'yes' | 'no'
    word: str          # the normalised OK word ('yes' for 👍) / the first no word
    num: str | None    # pass number ('ok 1016' / 'NO 1016 reason'), None when not given
    reason: str        # rejection reason ('' if none)
    strict: bool       # a requester may use it: True for every OK word and a plain no word; False for 👎 and
                       # the "not ok" phrases (so they never cancel a draft), see requester_ok

    @property
    def requester_ok(self) -> bool:
        """May this reply be a requester's go-ahead / cancel? Strict words only, never approver-only words."""
        only = APP_ONLY_YES if self.kind == "yes" else APP_ONLY_NO
        return self.strict and self.word not in only

    @property
    def approver_ok(self) -> bool:
        only = REQ_ONLY_YES if self.kind == "yes" else REQ_ONLY_NO
        return self.word not in only


def clean(text: str | None) -> str:
    return (text or "").translate(_INVISIBLE).strip().translate(AR_DIGITS)


def override_num(text: str | None) -> str | None:
    m = OVERRIDE_RX.match(clean(text))
    return m.group(1) if m else None


# ---- the one-word OK rule (owner, 2026-11-13: "accept only OK or any word, if other is sent then tell the user
# to say ok") ------------------------------------------------------------------------------------------------
# A message approves only when the WHOLE message, after trimming spaces and trailing . / !, is exactly one of these
# words (any case) or 👍. "ok send it", "yes please", "send 1016", "Sami, ok", "ok?" are not approvals.
OK_WORDS = _words("ok_words")
OK_EMOJI = "\U0001F44D"
_EMOJI_TAILS = dict.fromkeys([0xFE0F] + list(range(0x1F3FB, 0x1F400)))   # variation selector, skin tones
_TRAILING = " \t\r\n.!"
# bidi overrides / isolates / embeddings: they can show 1016 for 6101. Never stripped: the message is rejected.
_BIDI = set("‪‫‬‭‮⁦⁧⁨⁩؜")


def unsafe_chars(text: str | None) -> bool:
    """Control or bidi characters left after the invisible marks are dropped (whitespace aside)."""
    t = (text or "").translate(_INVISIBLE)
    return any(c in _BIDI or (unicodedata.category(c) in ("Cc", "Cf") and c not in "\t\r\n") for c in t)


def ok_reply(text: str | None) -> tuple[str, str | None] | None:
    """(word, pass number or None) when the whole message is exactly one OK word ('👍' for the emoji), or one OK
    word, a space and a pass number ('ok 1016', 'تمام ١٠١٦', 'ok #1016'); else None. Nothing else may appear."""
    if unsafe_chars(text):
        return None
    t = (text or "").translate(_INVISIBLE).strip().rstrip(_TRAILING).translate(AR_DIGITS)
    num = None
    m = re.fullmatch(r"(\S+)\s+#?([0-9]{1,9})", t)
    if m:
        t, num = m.group(1), str(int(m.group(2)))
    if t.translate(_EMOJI_TAILS) == OK_EMOJI:
        return OK_EMOJI, num
    if not re.fullmatch(r"[^\W\d_]+", t):
        return None
    w = norm(t)
    return (w, num) if w in OK_WORDS else None


def ok_word(text: str | None) -> str | None:
    """The approval word when the whole message is exactly one OK word (no number), else None."""
    r = ok_reply(text)
    return r[0] if r and r[1] is None else None


def approval_like(text: str | None, nums=()) -> bool:
    """Does a message that is not an OK look like an attempt at one: an approval / send word, a yes emoji, a labelled
    pass number (GP-1016, TEST-4, #1016) or the bare number of a pass that waits (nums)? Then the engine answers once
    with 'reply OK' instead of passing it to chat. A bare number alone is not enough ('Wood, 7 logs' is an edit)."""
    t = clean(text)
    if any(c in YES_EMOJI for c in t):
        return True
    if _LABEL_RX.search(t):
        return True
    wanted = {str(int(x)) for x in nums if str(x).isdigit()}
    for m in _TOKEN.finditer(t):
        w = m.group(0)
        if (_isnum(w) and len(w) <= 9 and str(int(w)) in wanted) or norm(w) in APPROVAL_VOCAB:
            return True
    return False


def not_a_reason(text: str | None) -> bool:
    """After a 'no' and the why-question: only a bare approval word in the OK form ('send', 'sure!', '✅', 'go')
    is not the rejection reason. Any longer text is the reason ('send correct plate', 'GP-1001 driver missing')."""
    if unsafe_chars(text):
        return False
    t = clean(text).rstrip(_TRAILING).translate(_EMOJI_TAILS)
    if len(t) == 1 and t in YES_EMOJI:
        return True
    return bool(re.fullmatch(r"[^\W\d_]+", t)) and norm(t) in APPROVAL_VOCAB


def command_like(text: str | None) -> bool:
    """Only approval / send words and pass numbers ('APPROVE 4', 'yes GP-1016'): says nothing about a language."""
    t = _LABEL_RX.sub(" ", clean(text))
    toks = [m.group(0) for m in _TOKEN.finditer(t)]
    return bool(toks) and all(_isnum(w) or norm(w) in APPROVAL_VOCAB | _n("all") for w in toks)


def parse(text: str | None) -> Reply | None:
    """-> Reply or None when the message is neither the one-word OK nor a no (normal chat)."""
    ok = ok_reply(text)
    if ok is not None:
        w, num = ok
        return Reply("yes", "yes" if w == OK_EMOJI else w, num, "", True)
    if unsafe_chars(text):
        return None
    return _parse_no(text)


_NUM_FILLER = _n("pass", "gate", "gatepass", "gp", "test", "number", "no", "رقم", "تصريح", "التصريح")


def _pass_num(t: str, toks) -> tuple[str | None, int]:
    """The pass number a 'no' names: only directly after the no word ('no 12', 'reject pass GP-12', 'no, #12'; emoji
    only: '👎 12'). A number anywhere else ('no need, I have 2', 'no issue with GP-12') names no pass, and neither does
    'No. 12' (a reference number). -> (number or None, where it ends)."""
    names = [norm(w) for w, _, _ in toks]
    nos = next((len(p) for p in NO_PHRASES if tuple(names[:len(p)]) == p), 1 if names and names[0] in LENIENT_NO else 0)
    if not (nos or all(_isnum(w) for w in names)):
        return None, 0
    i = nos
    while i < len(toks) and names[i] in _NUM_FILLER:
        i += 1
    if i >= len(toks) or not _isnum(names[i]) or len(names[i]) > 9:
        return None, 0
    if any(not re.fullmatch(r"[\s#,:\-]*" if k == nos else r"[\s#,.:\-]*", t[toks[k - 1][2]:toks[k][1]])
           for k in range(max(nos, 1), i + 1)):
        return None, 0
    return str(int(names[i])), toks[i][2]


# the one test for a text that does not act on a pass (see does_not_act)
_CHAT_RX = re.compile(r"^\s*(?:/|status\b|(?:send|get|give|share|forward|show)\s+(?:me|us)\b|"
                      r"(?:ارسل لي|ابعت لي|ورني|اعطني)(?!\w))", re.I)
_COURTESY_RX = re.compile(r"^\s*(?:no|nope|nah|لا)(?:[\s,.!]*(?:thanks|thank you|thx|worries|شكرا|داعي)\b|"
                          r"\s+(?:need|problem|issues?|مشكلة|مشكله)\b)", re.I)
# 'no objection', 'no, go ahead', 'لا مانع': the words of an approval, never a rejection
_APPROVING_RX = re.compile(
    r"^\s*(?:no|nope|nah)(?:[\s,.!#]*(?:(?:pass|gp-?|test-?)\s*)?\d+)?[\s,.!]*"
    r"(?:objections?|comments?|remarks?|changes?|(?:it'?s\s+)?approved|go ahead|(?:approve|sign)\s+(?:it|this))\b|"
    r"^\s*لا(?:[\s,.!#]*\d+)?[\s,.!]*(?:(?:يوجد\s+)?(?:مانع|[بأ]+س|باس|اعتراض|تعليق|ملاحظات)|كل\s+(?:شي|شيء)\s+تمام)",
    re.I)
_DOTTED_RX = re.compile(r"^\s*(?:no|nope|لا)\s*\.\s*\d", re.I)          # 'No. 12 is ready': number 12
_BUT_RX = re.compile(r"\b(?:but|except|wrong|missing|not|nothing|none|expired|until|first|only)\b|"
                     r"لكن|(?<!\w)بس(?!\w)|غلط|خطأ|ناقص|منتهي", re.I)
_PRAISE_RX = re.compile(r"\b(?:is|are|looks?|it'?s|all)\s+(?:all\s+)?"
                        r"(?:fine|good|ok|okay|correct|great|perfect|approved|ready)\b|"
                        r"^\s*(?:تمام|ممتاز|زين|صحيح)(?!\w)", re.I)
_SMALL_TALK = re.compile(r"^\s*(?:(?:ok\s+)?(?:thanks|thank you)|hi|hello|good (?:morning|evening|night)|شكرا|مرحبا|"
                         r"صباح الخير|مساء الخير|السلام عليكم)\W*$", re.I)


def does_not_act(text: str | None, reason: str | None = None) -> str | None:
    """Every path that could reject asks this. 'chat': a question, a command, a file request or a sign order.
    'polite': thanks, praise or declining an offer. None: it may act (when it also names its pass)."""
    from zevbot import filereq as FR, transmittals as TX, watcher as FW
    from zevbot.approvals import adminsign as AS
    t = clean(text)
    parts = [x for x in (t, clean(reason)) if x]
    if re.search(r"[?؟]\s*$", t) or any(_CHAT_RX.match(x) or AS.parse(x) is not None or FR.parse(x) is not None
                                         or TX.parse(x) is not None or FW.parse(x) is not None for x in parts):
        return "chat"
    r = clean(reason)
    if (_COURTESY_RX.match(t) or _DOTTED_RX.match(t) or any(_APPROVING_RX.match(x) or _SMALL_TALK.match(x) for x in parts)
            or (_PRAISE_RX.search(r) and not _BUT_RX.search(r))):
        return "polite"
    return None


_MORE_RX = re.compile(r"\s*(?:[,،;&+/]\s*|(?:and|or|also|then|plus|with|as\s+well\s+as)\b\s*|(?:و|أو|او|ثم|كمان)\s*)?(?:(?:no|reject|لا|pass|gp-?|test-?)\b\s*)?#?\s*(\d{1,9})(?![\w:.-])", re.I)


def more_nums(reason: str | None) -> tuple[list, bool]:
    """The further pass numbers a 'no' goes on to list ("NO 1168, 1169"): (the numbers at the start of its reason,
    True when the reason is nothing but them)."""
    t, nums, at = clean(reason).rstrip(_TRAILING), [], 0
    while m := _MORE_RX.match(t, at):
        nums.append(str(int(m.group(1))))
        at = m.end()
    return nums, at == len(t)


# a waiting pass named again further on: "REJECT 4 wrong truck, 5 no driver", "... and 5 too", a second "NO 5" line
_AGAIN_RX = re.compile(r"(?:[,،;؛\n&+]|\.(?=\s)|(?<=\s)-(?=\s)|\b(?:and|or|also|then|plus|with|as\s+well\s+as|no|reject)\b|(?<!\w)(?:و|أو|او|ثم|لا))[\s#]*"
                       r"(?:(?:no|reject|لا|pass|gp-?|test-?)\b[\s#]*)?(\d{1,9})(?![\w:./-])", re.I)


def again_nums(reason: str | None, waiting) -> list:
    """The waiting passes (`waiting`) a reason names at the start of a clause; other numbers are quantities or dates."""
    found = (str(int(n)) for n in _AGAIN_RX.findall(clean(reason).rstrip(_TRAILING)))
    return [n for n in found if n in waiting]


def _parse_no(text: str | None) -> Reply | None:
    """Rejections / cancels, unchanged: no / لا / 👎 / REJECT n reason / NO n / cancel."""
    t = clean(text)
    lt = _LABEL_RX.sub(lambda m: " " * len(m.group(0)), t)    # "GP-1016" / "TEST-2" is the pass number
    toks = [(m.group(0), m.start(), m.end()) for m in _TOKEN.finditer(lt)]
    num, num_end = _pass_num(lt, toks)    # labels blanked: "no TEST-2" names 2
    words = [(norm(w), st, en) for w, st, en in toks if not _isnum(w)]
    names = [w for w, _, _ in words]
    ye, ne = any(c in YES_EMOJI for c in t), any(c in NO_EMOJI for c in t)
    if not names:                                           # emoji only (+ maybe a number)
        return Reply("no", "no", num, "", False) if ne and not ye else None
    for ph in YES_PHRASES:                                  # "لا مشكلة" = no problem: never a no
        if tuple(names[:len(ph)]) == ph:
            return None

    def _reason(after: int) -> str:
        return lt[max(after, num_end):].strip(" \t\n,.:;-،؛")     # 'no pass no. 4' has no reason

    for ph in NO_PHRASES:
        if tuple(names[:len(ph)]) == ph:
            return Reply("no", "no", num, _reason(words[len(ph) - 1][2]), False)
    first = names[0]
    if first in LENIENT_NO:
        return Reply("no", first, num, _reason(words[0][2]), first in STRICT_NO)
    return None
