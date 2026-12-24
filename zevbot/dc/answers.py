"""Smarter DC answers: a verdict first for yes/no questions, counts first for broad questions, data age.

Pure functions over the records the service already builds (no I/O). Every sentence states only what the record
holds; when it does not hold enough the verdict says "Not sure" and why. Phrases exist in English and Arabic: the
language is the language of the question (refs, codes and dates stay Latin in both).

- verdict(kind, recs, today, lang): one line for a yes/no question ("is X submitted?", "is X approved?").
- counts_text(recs, ...): counts per category for a broad question ("which submittals are still under review?").
- full_list_text(recs, ...): the answer to "LIST": every key, grouped by type, as many as fit.
- age_line(...): one short line when the MASTER LOGS copy or the mail index is older than the threshold.
"""
from __future__ import annotations

import datetime as _dt
import re

from zevbot import housestyle as HS
from zevbot import profile as P
from zevbot.dc.refs import NCR_TYPES
from zevbot.dc import display as D

AR_RE = re.compile("[ء-ي]")
LIST_RE = re.compile(r"^\W*(?:list|the list|full list|show (?:me )?(?:the )?(?:full )?list|show all|send (?:me )?(?:the )?list|"
                     r"all of them|all)\W*$|^\W*(?:القائمة|الكل|كلها|اعرض الكل|عرض الكل|اعرض القائمة)\W*$", re.I)
MORE_RE = re.compile(r"^\W*(?:more|next|show more|more please|next page|the rest)\W*$|"
                     r"^\W*(?:المزيد|التالي|كمل|كمّل|الباقي)\W*$", re.I)
DEFAULT_AGE_HOURS = 24.0          # the data-age line appears only when MASTER LOGS / the mail index is older


def is_arabic(text: str) -> bool:
    """Any Arabic letter (used to spot a question shape such as "هل ...")."""
    return bool(AR_RE.search(text or ""))


_AR_ANY = re.compile("[\u0621-\u064A\u0671-\u06D3\u06FA-\u06FF]")
_LATIN_CODE = re.compile(r"https?://\S+|\S*\d\S*|\b[A-Z]{2,}(?:[-_/.][A-Za-z0-9]+)*\b")


def text_lang(text: str) -> str:
    """'ar' when Arabic letters are the majority once references, codes and links are left out (the responder's own
    rule: one stray Arabic letter in an English question is not an Arabic question), else 'en'."""
    t = _LATIN_CODE.sub(" ", text or "")
    ar, la = len(_AR_ANY.findall(t)), len(re.findall(r"[A-Za-z]", t))
    return "ar" if ar and ar >= la else "en"


def is_more_request(text: str) -> bool:
    """A bare 'MORE' (the reply a topic list offers: the next items), in English or Arabic."""
    return bool(MORE_RE.match(text or ""))


def is_list_request(text: str) -> bool:
    """A bare 'LIST' (the reply the counts answer asks for), in English or Arabic."""
    return bool(LIST_RE.match(text or ""))


# ---------------------------------------------------------------- which kind of yes/no question
_WH = re.compile(r"^\W*(which|what|when|who|whom|whose|how|where|why|list|show|give|tell|any)\b", re.I)
_AUX = re.compile(r"^\W*(is|are|was|were|did|do|does|has|have|had)\b", re.I)
# "can you send me X status?", "please give me ...", "send me ...": a request, not a yes/no question
_REQUEST = re.compile(r"^\W*(can|could|would|will|may|might|please|pls|kindly)\b|"
                      r"\b(send|give|show|share|tell)\s+(me|us)\b", re.I)
_KINDS = [  # most specific first
    ("withdrawn", re.compile(r"\bwithdr(?:awn|aw|ew)\b", re.I)),
    ("rejected", re.compile(r"\brejected\b|\bnot\s+approved\b|\bdeclined\b", re.I)),
    ("approved", re.compile(r"\bapprov(?:ed|al|e)\b|\baccepted\b", re.I)),
    ("responded", re.compile(r"\b(?:responded|replied|answered)\b|\bresponse\b", re.I)),
    ("returned", re.compile(r"\breturn(?:ed)?\b|\bback\s+from\b", re.I)),
    ("closed", re.compile(r"\bclosed\b|\bclose(?:d)?\s*out\b", re.I)),
    ("open", re.compile(r"\bstill\s+open\b|\bis\s+\S+\s+open\b|\bopen\b", re.I)),
    ("under_review", re.compile(r"\bunder\s+review\b|\bpending\b|\bwaiting\b", re.I)),
    ("submitted", re.compile(r"\bsubmit(?:ted|s)?\b|\bsent\b|\bsend\b|\bresubmit", re.I)),
]
_AR_KINDS = [
    ("withdrawn", re.compile("سحب|مسحوب|انسحب")),
    ("rejected", re.compile("مرفوض|رفض")),
    ("approved", re.compile("اعتماد|معتمد|اعتمد|موافقه|موافقة|وافق|اعتمدوا")),
    ("returned", re.compile("رجع|رجعت|ارجاع|إرجاع|رجعوا|رجّع")),
    ("responded", re.compile("رد |ردوا|جاوب|اجابه|إجابة")),
    ("closed", re.compile("اغلق|أغلق|مغلق|اقفل")),
    ("under_review", re.compile("قيد المراجعه|قيد المراجعة|تحت المراجعه|تحت المراجعة")),
    ("submitted", re.compile("تقديم|قدم|قدمت|قدّم|تسليم|سلم|ارسال|إرسال|ارسلنا|أرسلنا|اترسل")),
]


_NEG_EN = re.compile(r"\bnot\b|n['\u2019]t\b|\bnever\b|\bno\b(?!\.?\s*#?\d)", re.I)   # "no 12" is a number, not a negation
_NEG_AR = re.compile("(?<![\u0621-\u064A])(?:لم|لا|ليس|مش|مو|ما|غير)(?![\u0621-\u064A])")


def is_negated(text: str) -> bool:
    """"isn't it approved?", "is there no approval ...?", "هل لم يتم اعتماد ...؟": a "Yes" would read as the opposite,
    so such a question gets the plain fact (plain_fact) instead of a Yes / No."""
    t = text or ""
    return bool(_NEG_EN.search(t) or _NEG_AR.search(t))


_POLARITY = [  # (prefix, replacement) checked in order; the rest of the line is the fact
    ("Yes for ", "Submitted: "), ("Yes, ", ""), ("No, ", ""), ("No: ", ""), ("Not yet, ", ""), ("Not yet: ", ""),
    ("Mixed: ", ""),
    ("نعم لـ ", "تم التقديم لـ "), ("نعم، ", ""), ("لا، ", ""), ("لا: ", ""), ("ليس بعد، ", ""), ("ليس بعد: ", ""),
    ("متفاوت: ", ""),
]


def plain_fact(line: str, lang: str = "en") -> str:
    """A verdict line without its Yes / No / Not yet / Mixed lead: 'No, revise & resubmit (12 Nov).' ->
    'Revise & resubmit (12 Nov).'. A 'Not sure: ...' line says why and is kept as it is."""
    for pre, rep in _POLARITY:
        if line.startswith(pre):
            rest = rep + line[len(pre):]
            return rest[:1].upper() + rest[1:] if rest and rest[0].isascii() else rest
    return line


def yes_no_kind(text: str) -> str | None:
    """'submitted' | 'approved' | 'returned' | ... for a yes/no question about one status, else None.
    'which submittals are approved?', 'when was it returned?' and 'what is the status of X' are not yes/no."""
    t = (text or "").strip()
    if not t:
        return None
    if text_lang(t) == "ar":
        if not re.match(r"^\W*هل\b", t) and not re.search(r"(?:معتمد\w*|مقدم\w*|مرفوض\w*|مسحوب\w*)\s*[؟?]\s*$", t):
            return None   # "هل ...؟", or a status word right before the question mark ("رقم 12 معتمد؟")
        return next((k for k, rx in _AR_KINDS if rx.search(t)), None)
    if _WH.match(t) or _REQUEST.search(t) or not (_AUX.match(t) or t.endswith("?")):
        return None
    return next((k for k, rx in _KINDS if rx.search(t)), None)


# ---------------------------------------------------------------- phrases
EN = {
    "sub_ur": "Yes, submitted {sent}, still under review.",
    "sub_ret": "Yes, submitted {sent}, returned {ret}: {status}.",
    "sub_dec": "Yes, submitted {sent}; {status}, return date not logged.",
    "sub_pending": "Yes, submitted {sent}; email shows a return on {ret}, code not logged yet.",
    "sub_open": "Yes, submitted {sent}, not returned yet.",
    "sub_w": "Submitted {sent}, but withdrawn.",
    "sub_unclear": "Yes, submitted {sent}; the log status is not clear.",
    "sub_nodate": "Yes, it has a status ({status}), but the submission date is not logged.",
    "w_nodate": "It was withdrawn; the submission date is not logged.",
    "nodata": "Not sure: nothing is logged for it yet (the log may be behind).",
    "unclear": "Not sure: the log status is not clear.",
    "ap_yes": "Yes, approved {ret}.",
    "ap_noted": "Yes, approved as noted {ret}.",
    "ap_revise": "No, revise & resubmit {ret}.",
    "ap_rej": "No, not approved {ret}.",
    "ap_ur": "Not yet, still under review{since}.",
    "ap_open": "Not yet: submitted {sent}, not returned.",
    "ap_pending": "Not sure: email shows a return on {ret}, but the code is not logged yet.",
    "ap_w": "No, it was withdrawn.",
    "ap_resp": "Not an approval item: responded {ret}.",
    "ap_other": "Not sure: the status is {status}.",
    "rt_yes": "Yes, returned {ret}: {status}.",
    "rt_nodec": "Yes, returned {ret}; code not logged yet.",
    "rt_no": "No, not returned yet (submitted {sent}).",
    "rt_no_nodate": "No, not returned yet.",
    "wd_yes": "Yes, withdrawn {when}.",
    "wd_no": "No, it is not withdrawn (status: {status}).",
    "cl_yes": "Yes, closed {ret}.",
    "cl_no": "No, it is {status}.",
    "op_yes": "Yes, it is {status}.",
    "op_no": "No, it is {status}.",
    "rs_yes": "Yes, responded {ret}.",
    "rs_no": "No, not responded yet (submitted {sent}).",
    "rj_yes": "Yes, not approved {ret}.",
    "rj_no": "No, it is {status}.",
    "ur_yes": "Yes, under review since {sent}.",
    "ur_no": "No, it is {status}.",
    "ur_nostatus": "Not sure: submitted {sent}, but no status is logged.",
    "list_sub_all": "Yes, all {n} are submitted{parts}.",
    "list_sub_some": "Yes for {k} of {n}{parts}{rest}.",
    "list_sub_none": "Not sure: no submission date is logged for these {n}.",
    "list_sub_none_act": "Not sure: no active submission date is logged for these {n}.",
    "list_sub_wd": "No: all {n} were withdrawn.",
    "rest_wd": "{k} withdrawn",
    "rest_nodate": "{k} have no submission date logged",
    "list_ap_all": "Yes, all {n} are approved{parts}.",
    "list_ap_none": "Not yet: none of the {n} is approved{rest}.",
    "list_ap_no": "No: none of the {n} is approved{rest}.",
    "list_ap_unsure": "Not sure: none of the {n} is clearly approved{rest}.",
    "part_unclear": "{k} unclear",
    "part_gone": "{k} withdrawn or cancelled",
    "part_other": "{k} other",
    "list_ap_mixed": "Mixed: {ok} of {n} approved{parts}.",
    "list_rt": "Returned: {k} of {n}; {m} not returned yet.",
    "list_ur": "{k} of {n} are under review.",
    "part_ur": "{k} under review",
    "part_ret": "{k} returned",
    "part_noted": "{k} as noted",
    "part_rev": "{k} revise or not approved",
    "part_wait": "{k} still waiting",
    "counts_head_status": "{n} items are {what}",
    "counts_head_match": "{n} items match",
    "counts_head_type": "{n} {what}",
    "list_offer": "Reply LIST to see all {n}.",
    "list_head": "All {n}, newest first, by type",
    "list_page": "Showing {a}–{b} of {n}. Reply MORE for the next {k}.",
    "list_end": "Send a reference for details, or ask for one type, e.g. 'shop drawings under review'.",
    "by_type": "By type", "note": "Note", "zero_foot": "Send a title word or a reference to search.",
    "age_both": "Note: MASTER LOGS was last saved {logs} ago and email was last checked {mail} ago, so the newest "
                "changes may not show yet.",
    "age_logs": "Note: MASTER LOGS was last saved {logs} ago, so the newest changes may not show yet.",
    "age_mail": "Note: email was last checked {mail} ago, so the newest changes may not show yet.",
    "h": "{n} h", "d": "{n} days", "m": "under 1 h",
}
AR = {
    "sub_ur": "نعم، تم التقديم {sent} وما زال قيد المراجعة.",
    "sub_ret": "نعم، تم التقديم {sent} وعاد {ret}: {status}.",
    "sub_dec": "نعم، تم التقديم {sent}؛ {status}، وتاريخ الإرجاع غير مسجل.",
    "sub_pending": "نعم، تم التقديم {sent}؛ البريد يُظهر إرجاعاً في {ret} لكن القرار غير مسجل بعد.",
    "sub_open": "نعم، تم التقديم {sent} ولم يعد بعد.",
    "sub_w": "تم التقديم {sent} لكنه مسحوب.",
    "sub_unclear": "نعم، تم التقديم {sent}؛ حالة السجل غير واضحة.",
    "sub_nodate": "نعم، له حالة ({status}) لكن تاريخ التقديم غير مسجل.",
    "w_nodate": "تم سحبه؛ تاريخ التقديم غير مسجل.",
    "nodata": "لست متأكداً: لا يوجد شيء مسجل له بعد (قد يكون السجل متأخراً).",
    "unclear": "لست متأكداً: حالة السجل غير واضحة.",
    "ap_yes": "نعم، معتمد {ret}.",
    "ap_noted": "نعم، معتمد مع ملاحظات {ret}.",
    "ap_revise": "لا، مطلوب تعديل وإعادة تقديم {ret}.",
    "ap_rej": "لا، غير معتمد {ret}.",
    "ap_ur": "ليس بعد، ما زال قيد المراجعة{since}.",
    "ap_open": "ليس بعد: تم التقديم {sent} ولم يعد.",
    "ap_pending": "لست متأكداً: البريد يُظهر إرجاعاً في {ret} لكن القرار غير مسجل بعد.",
    "ap_w": "لا، تم سحبه.",
    "ap_resp": "ليس بند اعتماد: تم الرد {ret}.",
    "ap_other": "لست متأكداً: الحالة {status}.",
    "rt_yes": "نعم، عاد {ret}: {status}.",
    "rt_nodec": "نعم، عاد {ret}؛ القرار غير مسجل بعد.",
    "rt_no": "لا، لم يعد بعد (تم التقديم {sent}).",
    "rt_no_nodate": "لا، لم يعد بعد.",
    "wd_yes": "نعم، مسحوب {when}.",
    "wd_no": "لا، غير مسحوب (الحالة: {status}).",
    "cl_yes": "نعم، مغلق {ret}.",
    "cl_no": "لا، الحالة {status}.",
    "op_yes": "نعم، الحالة {status}.",
    "op_no": "لا، الحالة {status}.",
    "rs_yes": "نعم، تم الرد {ret}.",
    "rs_no": "لا، لم يتم الرد بعد (تم التقديم {sent}).",
    "rj_yes": "نعم، غير معتمد {ret}.",
    "rj_no": "لا، الحالة {status}.",
    "ur_yes": "نعم، قيد المراجعة منذ {sent}.",
    "ur_no": "لا، الحالة {status}.",
    "ur_nostatus": "لست متأكداً: تم التقديم {sent} لكن لا توجد حالة مسجلة.",
    "list_sub_all": "نعم، تم تقديم كل الـ {n}{parts}.",
    "list_sub_some": "نعم لـ {k} من {n}{parts}{rest}.",
    "list_sub_none": "لست متأكداً: لا يوجد تاريخ تقديم مسجل لهذه الـ {n}.",
    "list_sub_none_act": "لست متأكداً: لا يوجد تاريخ تقديم فعّال مسجل لهذه الـ {n}.",
    "list_sub_wd": "لا: كل الـ {n} مسحوبة.",
    "rest_wd": "{k} مسحوب",
    "rest_nodate": "{k} بلا تاريخ تقديم مسجل",
    "list_ap_all": "نعم، كل الـ {n} معتمدة{parts}.",
    "list_ap_none": "ليس بعد: لا يوجد معتمد من الـ {n}{rest}.",
    "list_ap_no": "لا: لا يوجد معتمد من الـ {n}{rest}.",
    "list_ap_unsure": "لست متأكداً: لا يوجد معتمد بوضوح من الـ {n}{rest}.",
    "part_unclear": "{k} غير واضحة",
    "part_gone": "{k} مسحوب أو ملغى",
    "part_other": "{k} أخرى",
    "list_ap_mixed": "متفاوت: {ok} من {n} معتمدة{parts}.",
    "list_rt": "عاد {k} من {n}؛ {m} لم يعد بعد.",
    "list_ur": "{k} من {n} قيد المراجعة.",
    "part_ur": "{k} قيد المراجعة",
    "part_ret": "{k} عاد",
    "part_noted": "{k} مع ملاحظات",
    "part_rev": "{k} تعديل أو غير معتمد",
    "part_wait": "{k} بانتظار القرار",
    "counts_head_status": "{n} بنداً {what}",
    "counts_head_match": "{n} بنداً مطابقاً",
    "counts_head_type": "{n} {what}",
    "list_offer": "اكتب LIST لعرض كل الـ {n}.",
    "list_head": "كل الـ {n}، الأحدث أولاً حسب النوع",
    "list_page": "يعرض {a}–{b} من {n}. اكتب MORE لعرض الـ {k} التالية.",
    "list_end": "أرسل رقم المرجع للتفاصيل، أو اطلب نوعاً واحداً، مثلاً 'shop drawings under review'.",
    "by_type": "حسب النوع", "note": "ملاحظة", "zero_foot": "أرسل كلمة من العنوان أو رقم المرجع للبحث.",
    "age_both": "ملاحظة: آخر حفظ لـ MASTER LOGS كان قبل {logs} وآخر فحص للبريد قبل {mail}، لذلك قد لا تظهر أحدث "
                "التغييرات بعد.",
    "age_logs": "ملاحظة: آخر حفظ لـ MASTER LOGS كان قبل {logs}، لذلك قد لا تظهر أحدث التغييرات بعد.",
    "age_mail": "ملاحظة: آخر فحص للبريد كان قبل {mail}، لذلك قد لا تظهر أحدث التغييرات بعد.",
    "h": "{n} ساعة", "d": "{n} أيام", "m": "أقل من ساعة",
}
STATUS_AR = {
    "approved": "معتمد", "approved as noted": "معتمد مع ملاحظات", "revise & resubmit": "مطلوب تعديل وإعادة تقديم",
    "not approved": "غير معتمد", "under review": "قيد المراجعة", "withdrawn": "مسحوب", "responded": "تم الرد",
    "closed": "مغلق", "open": "مفتوح", "for information only": "للعلم فقط", "not required": "غير مطلوب",
    "cancelled": "ملغى", "on hold": "معلق", "not applicable": "لا ينطبق",
    "not recorded yet": "غير مسجلة بعد", "not clear from the log": "غير واضحة في السجل",
    "awaiting decision": "بانتظار القرار", "returned, code not logged yet": "عاد، الرمز غير مسجل بعد",
}
TYPE_NAMES = {"MAT": "Material submittals", "PRQ": "Pre-qualifications", "MS": "Method statements",
              "SD": "Shop drawings", "TEC": "Technical submittals", "SAM": "Samples", "RFI": "RFIs", "CVI": "CVIs",
              "NCR": "NCRs", "SOR": "SORs", "WFI": "WFIs", "WIR": "Inspection requests",
              "MIR": "Material inspection requests"}
TYPE_NAMES_AR = {"MAT": "طلبات مواد", "PRQ": "تأهيل مسبق", "MS": "طرق عمل", "SD": "مخططات تنفيذية",
                 "TEC": "طلبات فنية", "SAM": "عينات", "RFI": "استفسارات RFI", "CVI": "CVI",
                 "NCR": "تقارير عدم مطابقة NCR", "SOR": "تقارير ملاحظات SOR", "WFI": "WFI",
                 "WIR": "طلبات فحص", "MIR": "طلبات فحص مواد"}
# one item: '1 طلب مواد', never '1 طلبات مواد'
TYPE_NAME_AR_ONE = {"MAT": "طلب مواد", "MS": "طريقة عمل", "SD": "مخطط تنفيذي", "TEC": "طلب فني", "SAM": "عينة",
                    "RFI": "استفسار RFI", "NCR": "تقرير عدم مطابقة NCR", "SOR": "تقرير ملاحظات SOR", "WIR": "طلب فحص",
                    "MIR": "طلب فحص مواد"}
TYPE_ORDER = D.TYPE_ORDER
_NR = "awaiting decision"                 # zevbot.dc.display.status_words, lower-cased
_PEND = "returned, code not logged yet"


SEP = {"en": ", ", "ar": "، "}


def _t(lang: str, key: str, **kw) -> str:
    return (AR if lang == "ar" else EN)[key].format(**kw)


def _status(lang: str, words: str) -> str:
    return STATUS_AR.get(words.lower(), words) if lang == "ar" else words.lower()


def _d(rec: dict, field: str, today) -> str:
    return D._short_date(rec.get(field), today) if rec.get(field) else ""


# ---------------------------------------------------------------- verdicts
def _sem(rec: dict) -> str:
    """The record's state as one word: the plain status words, lower-cased."""
    return D.status_words(rec).lower()


_DECIDED = {"approved", "approved as noted", "revise & resubmit", "not approved", "responded", "closed", "open",
            "for information only", "not required", "cancelled", "on hold", "not applicable"}


def single_verdict(kind: str, rec: dict, today: _dt.date, lang: str = "en") -> str | None:
    """One line for one record, or None when the question kind has no verdict."""
    w = _sem(rec)
    sent, ret = _d(rec, "sent", today), _d(rec, "returned", today)
    pending = w == _PEND
    status = _status(lang, w)
    T = lambda key, **kw: _t(lang, key, **kw)  # noqa: E731
    upcoming = D.is_upcoming(rec.get("sent"), today)
    days = D.days_with_consultant(rec, today)
    if lang == "ar":
        sinceph = (f" (بتاريخ {sent}، قادم)" if upcoming else f" ({sent})") if sent else ""
    elif upcoming:
        sinceph = f" (dated {sent}, upcoming)"
    else:
        sinceph = (f" (submitted {sent}" + (f"; {days} days with the consultant, no approval date known" if days else "")
                   + ")") if sent else ""
    if upcoming and not rec.get("returned") and w not in ("withdrawn",) and kind != "withdrawn":
        return f"Not yet: it is dated {sent} (upcoming)." if lang != "ar" else f"ليس بعد: بتاريخ {sent} (قادم)."
    if kind == "submitted":
        if w == "withdrawn":
            return T("sub_w", sent=sent) if sent else T("w_nodate")
        if sent:
            if w == "under review":
                return T("sub_ur", sent=sent)
            if pending:
                return T("sub_pending", sent=sent, ret=ret or "?")
            if w == "not clear from the log":
                return T("sub_unclear", sent=sent)
            if w == _NR:
                if ret:
                    return T("sub_ret", sent=sent, ret=ret,
                             status="code not logged yet" if lang != "ar" else "القرار غير مسجل")
                return T("sub_open", sent=sent)
            return T("sub_ret", sent=sent, ret=ret, status=status) if ret else T("sub_dec", sent=sent, status=status)
        if w in _DECIDED or pending:
            return T("sub_nodate", status=status)
        return T("nodata")
    if kind == "approved":
        if w == "approved":
            return T("ap_yes", ret=ret).replace("  ", " ").replace(" .", ".") if ret else \
                T("ap_yes", ret="").replace(" .", ".")
        if w == "approved as noted":
            return T("ap_noted", ret=ret).replace(" .", ".")
        if w == "revise & resubmit":
            return T("ap_revise", ret=f"({ret})" if ret else "").replace(" .", ".")
        if w == "not approved":
            return T("ap_rej", ret=f"({ret})" if ret else "").replace(" .", ".")
        if w == "under review":
            return T("ap_ur", since=sinceph)
        if w == "withdrawn":
            return T("ap_w")
        if pending:
            return T("ap_pending", ret=ret or "?")
        if w == "responded":
            return T("ap_resp", ret=ret).replace(" .", ".")
        if w == _NR:
            return T("ap_open", sent=sent) if sent else T("nodata")
        if w == "not clear from the log":
            return T("unclear")
        return T("ap_other", status=status)
    if kind == "returned":
        if w == "withdrawn":
            return T("ap_w")
        if pending:
            return T("rt_nodec", ret=ret or "?")
        if ret and w in _DECIDED:
            return T("rt_yes", ret=ret, status=status)
        if ret:
            return T("rt_nodec", ret=ret)
        if w in ("under review", _NR) and sent:
            return T("rt_no", sent=sent)
        if w in ("under review", _NR):
            return T("rt_no_nodate") if w == "under review" else T("nodata")
        return T("unclear") if w == "not clear from the log" else T("nodata")
    if kind == "withdrawn":
        if w == "withdrawn":
            when = _d(rec, "withdrawn", today) or ret
            return T("wd_yes", when=when or ("(date not logged)" if lang != "ar" else "(التاريخ غير مسجل)"))
        return T("wd_no", status=status)
    if kind in ("closed", "open"):
        if w not in _DECIDED and w != "under review":
            return T("nodata") if w == _NR else T("unclear")
        if kind == "closed":
            return T("cl_yes", ret=ret).replace(" .", ".") if w == "closed" else T("cl_no", status=status)
        return T("op_yes", status=status) if w in ("open", "under review") else T("op_no", status=status)
    if kind == "responded":
        if w == "responded":
            return T("rs_yes", ret=ret).replace(" .", ".")
        if w in ("under review", _NR) and sent:
            return T("rs_no", sent=sent)
        return T("nodata") if w == _NR else T("unclear")
    if kind == "rejected":
        if w == "not approved":
            return T("rj_yes", ret=ret).replace(" .", ".")
        if w in _DECIDED or w in ("under review", "withdrawn"):
            return T("rj_no", status=status)
        return T("nodata") if w == _NR else T("unclear")
    if kind == "under_review":
        if w == "under review":
            return T("ur_yes", sent=sent or "?")
        if w in _DECIDED or w == "withdrawn":
            return T("ur_no", status=status)
        if w == _NR:
            return T("ur_nostatus", sent=sent) if sent else T("nodata")
        return T("unclear")
    return None


def list_verdict(kind: str, recs: list[dict], today: _dt.date, lang: str = "en") -> str | None:
    """One line over several records (counts of what the data holds), or None."""
    n = len(recs)
    sw = [_sem(r) for r in recs]
    T = lambda key, **kw: _t(lang, key, **kw)  # noqa: E731
    if kind == "submitted":
        wd = [r for r, w in zip(recs, sw) if w == "withdrawn"]
        sub = [r for r, w in zip(recs, sw) if r.get("sent") and w != "withdrawn"]
        if len(wd) == n:
            return T("list_sub_wd", n=n)
        if not sub:
            return T("list_sub_none_act" if wd else "list_sub_none", n=n)
        ur = sum(1 for r in sub if _sem(r) == "under review")
        rt = sum(1 for r in sub if r.get("returned") or _sem(r).startswith("returned, decision"))
        parts = [T("part_ur", k=ur)] if ur else []
        parts += [T("part_ret", k=rt)] if rt else []
        tail = f" ({SEP[lang].join(parts)})" if parts else ""
        if len(sub) == n:
            return T("list_sub_all", n=n, parts=tail)
        rest = ([T("rest_wd", k=len(wd))] if wd else []) + \
               ([T("rest_nodate", k=n - len(sub) - len(wd))] if n - len(sub) - len(wd) else [])
        semi = "؛ " if lang == "ar" else "; "
        return T("list_sub_some", k=len(sub), n=n, parts=tail, rest=semi + semi.join(rest) if rest else "")
    if kind == "approved":
        ok = sum(1 for w in sw if w in ("approved", "approved as noted"))
        noted = sum(1 for w in sw if w == "approved as noted")
        bad = sum(1 for w in sw if w in ("revise & resubmit", "not approved"))
        gone = sum(1 for w in sw if w in ("withdrawn", "cancelled"))
        wait = sum(1 for w in sw if w in ("under review", _NR) or w == _PEND)
        unclear = sum(1 for w in sw if w == "not clear from the log")      # a status the log does not let us read
        other = n - ok - bad - gone - wait - unclear
        parts = ([T("part_noted", k=noted)] if noted else []) + ([T("part_rev", k=bad)] if bad else []) \
            + ([T("part_gone", k=gone)] if gone else []) + ([T("part_wait", k=wait)] if wait else []) \
            + ([T("part_unclear", k=unclear)] if unclear else []) + ([T("part_other", k=other)] if other else [])
        if ok == n:
            return T("list_ap_all", n=n, parts=f" ({T('part_noted', k=noted)})" if noted else "")
        if ok == 0:
            rest = f" ({SEP[lang].join(parts)})" if parts else ""
            if unclear:  # never a firm No while some status cannot be read
                return T("list_ap_unsure", n=n, rest=rest)
            return T("list_ap_none" if wait else "list_ap_no", n=n, rest=rest)
        return T("list_ap_mixed", ok=ok, n=n, parts=f" ({SEP[lang].join(parts)})" if parts else "")
    if kind == "returned":
        k = sum(1 for r in recs if r.get("returned") or _sem(r).startswith("returned, decision"))
        return T("list_rt", k=k, n=n, m=n - k)
    if kind == "under_review":
        return T("list_ur", k=sum(1 for w in sw if w == "under review"), n=n)
    return None


def verdict(kind: str | None, recs: list[dict], today: _dt.date, lang: str = "en") -> str | None:
    if not kind or not recs:
        return None
    if len(recs) == 1:
        return single_verdict(kind, recs[0], today, lang)
    return list_verdict(kind, recs, today, lang)


# ---------------------------------------------------------------- counts first (broad questions)
CODE_WORDS = dict(P.get_map("status.code_words_en"))
DISC_NAMES = dict(P.get_map("disciplines.names_en"))
DISC_NAMES_AR = dict(P.get_map("disciplines.names_ar"))
CODE_WORDS_AR = dict(P.get_map("status.code_words_ar"))
SUBMITTAL_TYPES = P.get_strs("doctypes.submittal")
INSPECTION_TYPES = P.get_strs("doctypes.inspection")


def code_tag(code: str, ref_type: str = "") -> str:
    """' (Code B)' beside the plain words of a submittal decision; '' otherwise."""
    if code in ("A", "B", "C", "D") and str(ref_type or "").upper() not in ("NCR", "SOR", "WFI", "RFI", "CVI"):
        return f" (Code {code})"
    return ""


def _rec_code(r: dict) -> str:
    from zevbot.dc.codes import status_code
    return "" if r.get("code_pending") else status_code(r.get("status_raw"), r.get("ref_type"))


def _card(head: str, lines: list[str], footer: str, icon: str = HS.ICON_COUNT) -> str:
    return "\n".join([f"{icon} *{head}*", *lines, "", f"_{footer}_"])


def counts_text(recs: list[dict], filters: dict, lang: str = "en", today: _dt.date | None = None) -> str:
    """Counts for a broad question, then the offer of the full list, as a card: a bold heading with the count, one
    bullet per state, an italic footer. With a status filter the codes asked for are shown one by one ("approved" =
    Code B and Code A); a several-type answer then adds the split by type as a group. Inspection requests come last,
    as a count."""
    n = len(recs)
    types = {r.get("ref_type") for r in recs}
    names = TYPE_NAMES_AR if lang == "ar" else TYPE_NAMES
    statuses = sorted(_codes(filters), key=lambda c: "BACD".find(c) if c in "BACD" else 9)
    head_what = _filter_words(filters, lang)
    foot = _t(lang, "list_offer", n=n)
    by_type = [HS.bullet(names.get(t, t), k) for t, k in _by_type(recs)]
    if len(statuses) > 1:                         # "approved" = Code B + Code A, "rejected" = Code C + Code D
        by_c: dict[str, int] = {c: 0 for c in statuses}
        for r in recs:
            c = _rec_code(r)
            if c in by_c:
                by_c[c] += 1
        words = CODE_WORDS_AR if lang == "ar" else CODE_WORDS
        lines = [HS.bullet((words.get(c, c) if lang == "ar" else words.get(c, c).capitalize()) + code_tag(c, "SD"), k)
                 for c, k in by_c.items()]
        if len(types) > 1:
            lines += [HS.row(HS.ICON_GROUP, _t(lang, "by_type"))] + by_type
        if lang == "ar":
            head = f"{n} من {_subject(filters, types, names, lang)} {head_what}"
        else:
            head = f"{n} {_subject(filters, types, names)} {'is' if n == 1 else 'are'} {head_what}"
        return _card(head, lines, foot)
    asked, want = None, filters.get("closed")
    if want and not head_what and {str(t).upper() for t in types} <= NCR_TYPES:   # only these have a Closed status
        asked = sum((_sem(r) == "closed") == (want == "yes") for r in recs)
    if len(types) > 1:
        lines = by_type
        head = _t(lang, "counts_head_status", n=n, what=head_what) if head_what else _t(lang, "counts_head_match", n=n)
    else:
        by_s: dict[tuple, int] = {}
        for r in recs:
            key = (_sem(r), _rec_code(r))
            by_s[key] = by_s.get(key, 0) + 1
        t = next(iter(types), "")
        lines = [HS.bullet((_status(lang, w).capitalize() if lang != "ar" else _status(lang, w)) + code_tag(c, t), k)
                 for (w, c), k in sorted(by_s.items(), key=lambda kv: (-kv[1], kv[0]))]
        head = _t(lang, "counts_head_type", n=n, what=names.get(t, t))
        if lang != "ar" and (head_what or filters.get("discipline")):   # "22 landscape shop drawings are under review"
            head = f"{n} {_subject(filters, types, names)} {'is' if n == 1 else 'are'} {head_what or 'listed'}"
        elif lang == "ar" and (head_what or filters.get("discipline")):
            head = f"{n} من {_subject(filters, types, names, lang)}" + (f" {head_what}" if head_what else "")
    if asked is not None:                         # the heading is the number asked for, not the total
        no = want == "no"
        head = (f"{asked} من {n} {_subject(filters, types, names, lang)} {'غير ' * no}{STATUS_AR['closed']}" if lang == "ar"
                else f"{asked} of {n} {_subject(filters, types, names)} are {'not ' * no}closed")
    return _card(head, lines, foot)


def _by_type(recs: list[dict]) -> list[tuple[str, int]]:
    by: dict[str, int] = {}
    for r in recs:
        by[r["ref_type"]] = by.get(r["ref_type"], 0) + 1
    order = sorted(by, key=lambda t: (t in INSPECTION_TYPES, TYPE_ORDER.index(t) if t in TYPE_ORDER else 99, t))
    return [(t, by[t]) for t in order]


def _subject(filters: dict, types: set, names: dict, lang: str = "en") -> str:
    if lang == "ar":
        if filters.get("ref_type"):
            what = names.get(filters["ref_type"], filters["ref_type"])
        elif filters.get("submittals"):
            what = "المقدمات"
        elif len(types) == 1:
            what = names.get(next(iter(types)), next(iter(types)))
        else:
            what = "البنود"
        disc = DISC_NAMES_AR.get(filters.get("discipline") or "", "")
        return f"{what} {disc}".strip()
    disc = DISC_NAMES.get(filters.get("discipline") or "", "")
    low = lambda w: w if w[:2].isupper() else w[:1].lower() + w[1:]   # noqa: E731  ("NCRs" keeps its case)
    if filters.get("ref_type"):
        what = low(names.get(filters["ref_type"], filters["ref_type"]))
    elif filters.get("submittals"):
        what = "submittals"
    elif len(types) == 1:
        t = next(iter(types))
        what = low(names.get(t, t))
    else:
        what = "items"
    return f"{disc} {what}".strip()


def zero_text(filters: dict, lang: str = "en", label: str = "", of: int = 0) -> str:
    """A filter that matches nothing: a card with the count 0 in its heading and a footer for the next try."""
    names = TYPE_NAMES_AR if lang == "ar" else TYPE_NAMES
    what = _filter_words(filters, lang)
    if of and label and lang != "ar":
        head = f"0 of the {of} items matching '{label}' are {what or 'in that state'}"
    elif of and label:
        head = f"0 من الـ {of} بنداً المطابقة لـ '{label}' {what or 'بهذه الحالة'}"
    elif lang == "ar":
        head = f"0 من {_subject(filters, set(), names, lang)} {what}".strip()
    else:
        head = f"0 {_subject(filters, set(), names)} {'are ' + what if what else 'match'}".replace("  ", " ")
    return _card(head, [], _t(lang, "zero_foot"))


def _codes(filters: dict) -> tuple:
    """The status codes a filter asks for (filters from older callers carry only `status`)."""
    if filters.get("statuses"):
        return tuple(filters["statuses"])
    st = filters.get("status")
    if not st:
        return ()
    return (st,) if st in CODE_WORDS else tuple(st)


def _filter_words(filters: dict, lang: str) -> str:
    codes = sorted(_codes(filters))
    if codes == ["UR"] and filters.get("pending"):         # UR + submitted with no status yet
        return "pending with the consultant" if lang != "ar" else "معلقة لدى الاستشاري"
    if codes:
        if set(codes) == {"A", "B"}:
            words, tag, ar = "approved", " (Code A or B)", "معتمدة (Code A أو B)"
        elif set(codes) == {"C", "D"}:
            words, tag, ar = "rejected or to revise", " (Code C or D)", "مرفوضة أو للتعديل (Code C أو D)"
        else:
            words = " or ".join(CODE_WORDS.get(c, c) for c in codes)
            tag = " (Code " + "/".join(c for c in codes if c in "ABCD") + ")" if any(c in "ABCD" for c in codes) else ""
            ar = " أو ".join(CODE_WORDS_AR.get(c, c) for c in codes) + tag
        return ar if lang == "ar" else words + tag
    if filters.get("open_only"):
        return "still waiting for a decision" if lang != "ar" else "بانتظار القرار"
    return ""


LIST_PAGE_MAX = 30                       # items per LIST page: a list that goes down, a page a phone reads at a glance


def full_list_page(recs: list[dict], limit: int = D.MAX_CHARS, lang: str = "en", offset: int = 0) -> tuple[str, int]:
    """One page of the answer to LIST: every key, one per line, grouped by type, paged with MORE.
    -> (text, number of items shown on this page)."""
    n = len(recs)
    names = TYPE_NAMES_AR if lang == "ar" else TYPE_NAMES
    groups: dict[str, list[str]] = {}
    for r in recs:
        groups.setdefault(r["ref_type"], []).append(r["key"])
    order = sorted(groups, key=lambda t: (TYPE_ORDER.index(t) if t in TYPE_ORDER else 99, t))
    flat = [(t, k) for t in order for k in groups[t]]
    head = f"{HS.ICON_COUNT} *{_t(lang, 'list_head', n=n)}*"
    best = None
    for take in range(min(LIST_PAGE_MAX, n - offset), 0, -1):
        page = flat[offset:offset + take]
        lines, last = [head], None
        for t, k in page:
            if t != last:
                lines.append(HS.row(HS.ICON_GROUP, f"{names.get(t, t)} ({len(groups[t])})"))
                last = t
            lines.append(HS.bullet("", k))
        left = n - offset - take
        foot = _t(lang, "list_page", a=offset + 1, b=offset + take, n=n, k=left) if left else _t(lang, "list_end")
        text = "\n".join(lines + ["", f"_{foot}_"])
        best = (text, take)                                      # the smallest page that was tried
        if len(text) <= limit:
            return text, take
    return best or (head, 0)


def full_list_text(recs: list[dict], limit: int = D.MAX_CHARS, lang: str = "en", offset: int = 0) -> str:
    """Every key, one per line, grouped by type; as many as fit in `limit` (the rest behind MORE)."""
    return full_list_page(recs, limit, lang, offset)[0]


# ---------------------------------------------------------------- data age
def _span(hours: float, lang: str) -> str:
    if hours < 1:
        return _t(lang, "m")
    if hours < 48:
        return _t(lang, "h", n=round(hours))          # nearest hour: no 29.99 -> "29 h"
    return _t(lang, "d", n=round(hours) // 24)


def age_line(logs_age_h: float | None, mail_age_h: float | None, lang: str = "en",
             threshold_h: float = DEFAULT_AGE_HOURS) -> str | None:
    """One short line when the MASTER LOGS copy and / or the mail index is older than the threshold; else None.
    An unknown age (None) never produces a line; mail data past its own 48 h limit is already announced by the
    stale-email line, so it is not repeated here."""
    logs_old = logs_age_h is not None and logs_age_h > threshold_h
    mail_old = mail_age_h is not None and mail_age_h > threshold_h
    if logs_old and mail_old:
        return _t(lang, "age_both", logs=_span(logs_age_h, lang), mail=_span(mail_age_h, lang))
    if logs_old:
        return _t(lang, "age_logs", logs=_span(logs_age_h, lang))
    if mail_old:
        return _t(lang, "age_mail", mail=_span(mail_age_h, lang))
    return None


def age_parts(logs_age_h: float | None, mail_age_h: float | None, lang: str = "en",
              threshold_h: float = DEFAULT_AGE_HOURS) -> tuple[str | None, str | None]:
    """(MASTER LOGS sentence, mail span) for what is older than the threshold, else None for that part. The mail
    span ("12 h") is meant to be added to the existing "Mail checked up to ..." line, so a stale mail index
    costs no extra line; the MASTER LOGS sentence is the one extra line."""
    logs = _t(lang, "age_logs", logs=_span(logs_age_h, lang)) if logs_age_h is not None and logs_age_h > threshold_h \
        else None
    mail = _span(mail_age_h, lang) if mail_age_h is not None and mail_age_h > threshold_h else None
    return logs, mail
