"""The DC answer in Arabic, for an Arabic question (idea #1: an Arabic question always gets an Arabic reply).

The model relays the tool's `display` as written, so when the display itself is Arabic the reply is Arabic and the
script check in zevbot/responder.py never has to retry. translate() turns the English display of zevbot.dc.display
into Arabic line by line:

- the structure words (labels, statuses, "returned", "submitted", "not returned yet" ...) are translated;
- references, codes, dates, times, titles and file names stay exactly as they are (Latin inside Arabic);
- a line that is already Arabic (a verdict, counts, a data-age line) is left as it is;
- a line it does not know stays English (update-mode comparison sentences are covered for the common cases only).

Pure functions; the English text stays available to the caller (result `display_en`).
"""
from __future__ import annotations

import re

from zevbot import profile as P
from zevbot.dc.answers import STATUS_AR
from zevbot.dc.arabic import AR_LETTER

STATUS = {**STATUS_AR,
          "submitted, under review": "تم التقديم، قيد المراجعة", "submitted, not returned yet": "تم التقديم ولم يعد بعد",
          "returned, decision not recorded yet": "عاد، القرار غير مسجل بعد",
          "returned, code not logged yet": "عاد، الرمز غير مسجل بعد", "awaiting decision": "بانتظار القرار",
          "returned, status not clear from the log": "عاد، الحالة غير واضحة في السجل",
          "no submission date logged": "تاريخ التقديم غير مسجل", "latest update": "آخر تحديث",
          "unclear": "غير واضحة", "upcoming submission": "تقديم قادم"}

# phrases inside a state / value, longest first (applied with word boundaries, case-insensitive)
PHRASES = {
    "decision not recorded yet": "القرار غير مسجل بعد", "return date not logged": "تاريخ الإرجاع غير مسجل",
    "code not logged yet": "الرمز غير مسجل بعد", "no approval date known": "لا يوجد تاريخ اعتماد معروف",
    "days with": "يوماً لدى", "upcoming": "قادم", "dated": "بتاريخ",
    "response submitted": "تم تقديم الرد", "not returned yet": "لم يعد بعد", "no dates logged": "لا توجد تواريخ مسجلة",
    "date not logged": "التاريخ غير مسجل", "nothing logged yet": "لا شيء مسجل بعد", "not logged": "غير مسجل",
    "not clear from the log": "غير واضح في السجل", "resubmitted": "أُعيد تقديمه", "submitted": "تم التقديم",
    "returned": "عاد", "withdrawn": "مسحوب", "responded": "تم الرد", "replied": "تم الرد", "issued": "صدر",
    "dated": "بتاريخ", "not yet": "ليس بعد",
}
for _k, _v in STATUS.items():
    PHRASES.setdefault(_k, _v)
_PHRASE_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(p) for p in sorted(PHRASES, key=len, reverse=True))
                        + r")(?![A-Za-z])", re.I)
_REV_RE = re.compile(r"\bRev (not logged|\d+|[A-Za-z0-9]+)\b")
_ON_DATE = re.compile(r"\bon (?=\d)")

SOURCES = {"MASTER LOGS and email": "MASTER LOGS والبريد", "Email": "البريد", "MASTER LOGS": "MASTER LOGS"}
LABELS = {"Ref": "المرجع", "Title": "العنوان", "Submitted": "التقديم", "Received by consultant": "استلام الاستشاري",
          "Returned": "الإرجاع", "Withdrawn": "السحب", "Status": "الحالة", "Earlier": "سابقاً", "Source": "المصدر"}
VALUES = {"Not logged": "غير مسجل", "Not yet": "لم يعد بعد", "Date not logged": "التاريخ غير مسجل",
          "Not clear from the log": "غير واضح في السجل"}

_EXAMPLE_TOPIC = P.get_str("examples.topic_word")      # the same example word as display.AMBIGUOUS

SENTENCES = {
    "Send a reference for full details.": "أرسل رقم المرجع للتفاصيل.",
    "Please send the reference.": "أرسل رقم المرجع من فضلك.",
    "Which one do you mean?": "أي واحد تقصد؟",
    "Which document do you mean?": "أي وثيقة تقصد؟",
    f"Please send a title word (for example {_EXAMPLE_TOPIC}) or a reference.":
        f"أرسل كلمة من العنوان (مثل {_EXAMPLE_TOPIC}) أو رقم المرجع.",
    "Please send a reference or another title word.": "أرسل رقم المرجع أو كلمة أخرى من العنوان.",
    "Closest titles:": "أقرب العناوين:",
    "There is nothing more to show from the last list. Send a title word or a reference.":
        "لا يوجد المزيد لعرضه من القائمة السابقة. أرسل كلمة من العنوان أو رقم المرجع.",
    "Email mentions it, but it is not in MASTER LOGS.": "البريد يذكره لكنه غير موجود في MASTER LOGS.",
    "Sorry, Document Control lookups are available to admins only.": "عذراً، البحث في سجلات الوثائق متاح للمشرفين فقط.",
    "I can only read the Document Control logs, not change them.": "أستطيع قراءة سجلات الوثائق فقط، ولا أستطيع تغييرها.",
    "Please update the workbook in Excel; I check it for changes every 10 minutes.":
        "حدّث الملف في Excel؛ أفحص التغييرات كل 10 دقائق.",
    "I can't read the Document Control logs right now. Please try again later.":
        "لا أستطيع قراءة سجلات الوثائق الآن. حاول مرة أخرى لاحقاً.",
    "MASTER LOGS and email agree.": "MASTER LOGS والبريد متطابقان.",
    "No email found for this item.": "لا يوجد بريد لهذا البند.",
    "A consultant mail dated before the logged submission is not counted, so MASTER LOGS is used.":
        "بريد الاستشاري المؤرخ قبل التقديم المسجل غير محسوب، لذلك يُستخدم MASTER LOGS.",
    "A consultant mail about this item carries no decision, so MASTER LOGS is used.":
        "يوجد بريد من الاستشاري عن هذا البند بلا قرار، لذلك يُستخدم MASTER LOGS.",
    "Emails for this item are over a week from the log dates, so MASTER LOGS is used.":
        "رسائل البريد لهذا البند تبعد أكثر من أسبوع عن تواريخ السجل، لذلك يُستخدم MASTER LOGS.",
    "Nothing logged yet": "لا شيء مسجل بعد",
}


def has_arabic(s: str) -> bool:
    return bool(re.search(AR_LETTER, s or ""))


def state(s: str) -> str:
    """Structure words of one state / value: 'Rev 02 returned 12 Nov, revise & resubmit' -> Arabic, dates kept."""
    s = _REV_RE.sub(lambda m: "مراجعة " + ("غير مسجلة" if m.group(1) == "not logged" else m.group(1)), s)
    s = _ON_DATE.sub("في ", s)
    s = _PHRASE_RE.sub(lambda m: PHRASES[m.group(1).lower()], s)
    s = re.sub(r"\(log: ([^)]*)\)", r"(السجل: \1)", s)
    s = re.sub(r"\(email from ([^),]+)(, [^)]*)?\)", r"(بريد من \1\2)", s)
    s = s.replace("(email)", "(من البريد)").replace("(MASTER LOGS)", "(من MASTER LOGS)")
    s = _mail_note(s)
    s = re.sub(r"\(email (\d[^)]*)\)", r"(بريد \1)", s)
    return s.replace(", ", "، ").replace("; ", "؛ ")


def _item_line(ln: str) -> str | None:
    m = re.match(r"^(\*[A-Z]{2,3}-[A-Z0-9]+-\d+\*)(.*) — (.*)$", ln)   # greedy: the state follows the LAST " — "
    return f"{m.group(1)}{m.group(2)} — {state(m.group(3))}" if m else None


_RULES = [
    (re.compile(r"^\*(\d+) items match '(.*)'(?:\.\* Newest (\d+):|:\*)$"),
     lambda m: f"*{m.group(1)} بنداً مطابقاً لـ '{m.group(2)}'" + (f".* الأحدث {m.group(3)}:" if m.group(3) else ":*")),
    (re.compile(r"^\*(.+?): latest update\*(?: \(newest (\d+) of (\d+)\))?$"),
     lambda m: f"*{m.group(1)}: آخر تحديث*" + (f" (الأحدث {m.group(2)} من {m.group(3)})" if m.group(2) else "")),
    (re.compile(r"^Nothing found for '(.*)' in the Document Control logs\.$"),
     lambda m: f"لم أجد '{m.group(1)}' في سجلات مراقبة الوثائق."),
    (re.compile(r"^Not found: (.+)$"), lambda m: f"غير موجود: {m.group(1)}"),
    (re.compile(r"^Only the first and last are shown$"), lambda m: "المعروض الأول والأخير فقط"),
    (re.compile(r"^Latest revisions shown, not (.+)$"),
     lambda m: f"المعروض آخر المراجعات، وليس {m.group(1).replace(' Rev ', ' مراجعة ')}"),
    (re.compile(r"^I have (\S+) (.+) only\. Which revision do you mean\?$"),
     lambda m: f"عندي {m.group(1)} {state(m.group(2))} فقط. أي مراجعة تقصد؟"),
    (re.compile(r"^(\d+) more match too\. Please send the reference\.$"),
     lambda m: f"يوجد {m.group(1)} مطابقة أخرى. أرسل رقم المرجع من فضلك."),
    (re.compile(r"^MASTER LOGS not updated yet for (.+) \(from email\)\.$"),
     lambda m: f"لم يُحدَّث MASTER LOGS بعد لـ {state(m.group(1))} (من البريد)."),
    (re.compile(r"^Email data last updated (.+?); this answer uses MASTER LOGS only\.$"),
     lambda m: f"آخر تحديث لبيانات البريد {m.group(1)}؛ هذه الإجابة من MASTER LOGS فقط."),
    (re.compile(r"^Email data is not available; this answer uses MASTER LOGS only\.$"),
     lambda m: "بيانات البريد غير متاحة؛ هذه الإجابة من MASTER LOGS فقط."),
    (re.compile(r"^MASTER LOGS lists Rev (\S+) more than once: (.+) is shown, another row says (.+)\.$"),
     lambda m: f"في MASTER LOGS أكثر من مرة للمراجعة {m.group(1)}: المعروض {state(m.group(2))}، وصف آخر يقول {state(m.group(3))}."),
    (re.compile(r"^Also (\d+) inspection requests? match(?:es)?\.$"),
     lambda m: f"وأيضاً {m.group(1)} من طلبات الفحص مطابقة."),
    (re.compile(r"^Not yet: it is dated (.+) \(upcoming\)\.$"), lambda m: f"ليس بعد: بتاريخ {m.group(1)} (قادم)."),
    (re.compile(r"^Mail checked up to (.+?)(?: \((قبل [^)]*)\))?$"),
     lambda m: f"آخر فحص للبريد حتى {m.group(1)}" + (f" ({m.group(2)})" if m.group(2) else "")),
    (re.compile(r"^MASTER LOGS has not logged this return\. Email shows (\S+) returned it on (.+?): (.+)\.$"),
     lambda m: f"MASTER LOGS لم يسجل هذا الإرجاع. البريد يُظهر أن {m.group(1)} أعاده في {m.group(2)}: {state(m.group(3))}."),
    (re.compile(r"^Email of (.+?) was labelled Rev (\S+); the consultant returned it as Rev (\S+)\.$"),
     lambda m: f"بريد {m.group(1)} كان بعنوان المراجعة {m.group(2)}؛ وأعاده الاستشاري على أنه المراجعة {m.group(3)}."),
    (re.compile(r"^Email of (.+?) was labelled Rev (\S+); MASTER LOGS has it as Rev (\S+)\.$"),
     lambda m: f"بريد {m.group(1)} كان بعنوان المراجعة {m.group(2)}؛ وMASTER LOGS يسجله على أنه المراجعة {m.group(3)}."),
    (re.compile(r"^Email of (.+?) is labelled Rev (\S+), but MASTER LOGS' latest is Rev (\S+); no source has the revisions in between\.$"),
     lambda m: f"بريد {m.group(1)} بعنوان المراجعة {m.group(2)}، لكن آخر مراجعة في MASTER LOGS هي {m.group(3)}؛ ولا يوجد مصدر للمراجعات بينهما."),
    (re.compile(r"^Email of (.+?) withdrew Rev (\S+); it was sent again on (.+?), and MASTER LOGS still shows the first submission\.$"),
     lambda m: f"بريد {m.group(1)} سحب المراجعة {m.group(2)}؛ وأُعيد إرسالها في {m.group(3)}، وما زال MASTER LOGS يُظهر التقديم الأول."),
    (re.compile(r"^MASTER LOGS shows Rev (\S+) withdrawn on (.+?); it was sent again on (.+?) \(email\)\.$"),
     lambda m: f"يُظهر MASTER LOGS سحب المراجعة {m.group(1)} في {m.group(2)}؛ وأُعيد إرسالها في {m.group(3)} (من البريد)."),
    (re.compile(r"^A later mail with a higher revision label belongs to (\S+) \(same title, logged as submitted within two days\), not this item\.$"),
     lambda m: f"بريد لاحق بعنوان مراجعة أعلى يخص {m.group(1)} (العنوان نفسه، سُجّل تقديمه خلال يومين)، وليس هذا البند."),
    (re.compile(r"^Return mail of (.+?) says (.+?); MASTER LOGS says (.+?), and MASTER LOGS is the record used\.$"),
     lambda m: f"بريد الإرجاع بتاريخ {m.group(1)} يقول {state(m.group(2))}؛ وMASTER LOGS يقول {state(m.group(3))}، "
               "والمعتمد هو MASTER LOGS."),
    (re.compile(r"^MASTER LOGS return date (.+?) is before its submission date (.+?); one of the two dates may be a typo\.$"),
     lambda m: f"تاريخ الإرجاع في MASTER LOGS {m.group(1)} قبل تاريخ التقديم {m.group(2)}؛ قد يكون أحد التاريخين خطأ."),
    (re.compile(r"^Rev (\S+) was withdrawn and sent again; the reissue is shown\.$"),
     lambda m: f"المراجعة {m.group(1)} سُحبت وأُعيد إرسالها؛ المعروض هو إعادة الإرسال."),
    (re.compile(r"^MASTER LOGS differs and is the record used\. Email shows (\S+) returned it on (.+?): (.+)\.$"),
     lambda m: f"MASTER LOGS مختلف وهو المعتمد. البريد يُظهر أن {m.group(1)} أعاده في {m.group(2)}: {state(m.group(3))}."),
    (re.compile(r"^MASTER LOGS has not logged this submission\. Email shows it was sent on (.+)\.$"),
     lambda m: f"MASTER LOGS لم يسجل هذا التقديم. البريد يُظهر أنه أُرسل في {m.group(1)}."),
]


_SUMMARY_PARTS = [("Code C (revise & resubmit)", "Code C (تعديل وإعادة تقديم)"), ("Code D (not approved)", "Code D (غير معتمد)"),
                  ("open or other", "مفتوح أو غير ذلك"), ("under review", "قيد المراجعة"), ("approved", "معتمد"),
                  ("responded", "تم الرد"), ("withdrawn", "مسحوب"), ("other", "أخرى")]


def _summary(ln: str) -> str | None:
    """The topic list's summary line: "5 submittals: 2 approved, 1 under review. 2 RFIs: 1 responded."."""
    m = re.match(r"^(\d+) submittals: (.+?)\.(?: (\d+) RFIs?: (.+)\.)?$", ln)
    if not m:
        return None

    def parts(p):
        for en, ar in _SUMMARY_PARTS:
            p = re.sub(rf"(?<![A-Za-z(]){re.escape(en)}(?![A-Za-z])", ar, p)
        return p.replace(", ", "، ")
    out = f"{m.group(1)} من المقدمات: {parts(m.group(2))}."
    if m.group(3):
        out += f" {m.group(3)} من استفسارات RFI: {parts(m.group(4))}."
    return out


def _card_line(ln: str) -> str | None:
    m = re.match(r"^• \*(Ref|Title|Submitted|Received by consultant|Returned|Withdrawn|Status|Earlier|Source):\* ?(.*)$", ln)
    if not m:
        return None
    label, value = m.group(1), m.group(2)
    if label == "Title":
        value = re.sub(r" \(was: (.*)\)$", r" (سابقاً: \1)", value)
    elif label == "Ref":
        value = _REV_RE.sub(lambda r: "مراجعة " + ("غير مسجلة" if r.group(1) == "not logged" else r.group(1)), value)
    elif label == "Source":
        src, _, rest = value.partition(" (checked ")
        value = SOURCES.get(src, src) + (f" (تم الفحص {rest[:-1]})" if rest.endswith(")") else "")
    elif label in ("Submitted", "Returned", "Withdrawn", "Received by consultant"):
        value = re.sub(r"^dated (.+) \(upcoming\)$", r"بتاريخ \1 (قادم)", value)
        value = VALUES.get(value, _mail_note(re.sub(r"\(email (\d[^)]*)\)", r"(بريد \1)", value)))
    elif label in ("Status", "Earlier"):
        value = VALUES.get(value, state(value))
    return f"• *{LABELS[label]}:* {value}".rstrip()


def _headline(ln: str) -> str | None:
    m = re.match(r"^\*([^*\n]+?): ([^*\n]+)\*(?: (\S+))?$", ln)
    if not m:
        return None
    words = STATUS.get(m.group(2).strip().lower())
    if words is None:
        return None
    return f"*{m.group(1)}: {words}*" + (f" {m.group(3)}" if m.group(3) else "")


def _update_lines(ln: str) -> str | None:
    m = re.match(r"^(\*.+ )Rev (\S+)\*( · .*)?$", ln)
    if m:
        return f"{m.group(1)}مراجعة {m.group(2)}*{m.group(3) or ''}"
    m = re.match(r"^• Latest: (.*)$", ln)
    if m:
        return f"• الأحدث: {state(m.group(1))}"
    m = re.match(r"^• MASTER LOGS: (.*)$", ln)
    if m:
        v = m.group(1)
        return "• MASTER LOGS: " + ({"missing": "غير موجود", "no submission date": "لا يوجد تاريخ تقديم",
                                       "no submission or return": "لا يوجد تقديم أو إرجاع",
                                       "not returned yet": "لم يعد بعد", "no decision recorded": "لا يوجد قرار مسجل"}
                                      .get(v) or state(v))
    return None


def line(ln: str) -> str:
    if not ln.strip():
        return ln
    if ln in SENTENCES:
        return SENTENCES[ln]
    if has_arabic(ln) and not ln.startswith("Mail checked up to"):
        return ln                                        # a verdict, counts, data-age line: already Arabic
    for rx, fn in _RULES:
        m = rx.match(ln)
        if m:
            return fn(m)
    for fn in (_summary, _item_line, _card_line, _headline, _update_lines):
        out = fn(ln)
        if out is not None:
            return out
    if ln.startswith("• ") and re.match(r"^• [A-Z]{2,3}-[A-Z0-9]+-\d+ ", ln):
        return ln                                        # a closest-title / option bullet: key and title stay as they are
    return ln


_KEY_LINE = re.compile(r"^\*[A-Z]{2,4}-[A-Z0-9]+-\d+\*$")
_LIST_HEAD = re.compile(r"^(\U0001F50E \*)(.+) — (\d+) items?\*$")
_SHOWING = re.compile(r"^Showing (\d+)–(\d+) of (the )?(\d+)( listed)?\. Reply MORE to see more \((\d+) left\)\.$")
_LOC_NOTE = re.compile(r"^(\d+) of them mention it only as a location \(work above or on it\); they are listed last\.$")


def _type_ar():
    from zevbot.dc.answers import TYPE_NAME_AR_ONE, TYPE_NAMES_AR
    from zevbot.dc.display import TYPE_WORDS
    out = {}
    for code, (one, many) in TYPE_WORDS.items():
        out[many.lower()] = TYPE_NAMES_AR.get(code, many)
        out[one.lower()] = TYPE_NAME_AR_ONE.get(code) or out[many.lower()]
    return out


def _split_line(ln: str) -> str | None:
    """'4 material submittals, 34 inspection requests (counted, not listed)' -> Arabic, or None."""
    names = _type_ar()
    parts = re.split(r", (?=\d)", ln)
    out = []
    for p in parts:
        m = re.fullmatch(r"(\d+) (.+?)( \(counted, not listed\))?", p)
        if not m or m.group(2).lower() not in names:
            return None
        out.append(f"{m.group(1)} {names[m.group(2).lower()]}" + (" (محسوبة، غير معروضة)" if m.group(3) else ""))
    return "، ".join(out)


def _list_line(ln: str) -> str | None:
    m = _LIST_HEAD.match(ln)
    if m:
        return f"{m.group(1)}{m.group(2)} — {m.group(3)} بنداً*"
    m = _SHOWING.match(ln)
    if m:
        return (f"يعرض {m.group(1)}–{m.group(2)} من {m.group(4)}{' المعروضة' if m.group(5) else ''}. "
                f"أرسل MORE (أو المزيد) لعرض المزيد ({m.group(6)} متبقية).")
    m = _LOC_NOTE.match(ln)
    if m:
        return f"{m.group(1)} منها تذكره كموقع فقط (أعمال فوقه أو عليه)، وتظهر في آخر القائمة."
    return _split_line(ln) if re.match(r"^\d+ [A-Za-z]", ln) else None


# ---------------------------------------------------------------- the house-style card (zevbot/housestyle.py)
# A card is: a heading line "<icon> *text*", labelled rows "<icon> *Label:* value", bullets "• *Label:* value" / "• item",
# numbered picks and an italic footer "_text_". Each part is translated on its own; references, codes, dates and titles
# stay as they are.
_HEADINGS = {
    "Nothing found": "لم أجد شيئاً", "Which one do you mean?": "أي واحد تقصد؟",
    "Which document do you mean?": "أي وثيقة تقصد؟", "Which revision do you mean?": "أي مراجعة تقصد؟",
    "Nothing more to show": "لا يوجد المزيد لعرضه", "Admins only": "للمشرفين فقط", "Read-only access": "قراءة فقط",
    "Logs unavailable": "السجلات غير متاحة", "Outside the register": "خارج نطاق السجل",
}
_ROW_LABELS = {**LABELS, "Note": "ملاحظة", "Check": "المطابقة", "Latest": "الأحدث", "Answer": "الجواب",
               "Summary": "الملخص", "Types": "الأنواع", "Searched": "المطلوب", "Closest titles": "أقرب العناوين",
               "Revisions": "المراجعات", "Mail": "البريد", "Counted": "المحسوب", "Asked": "المطلوب",
               "By type": "حسب النوع", "Events": "الأحداث"}
_FROM_EMAIL = "(from email)"


def _mail_note(v: str) -> str:
    """'(from email, 4 Jul, 3:07 PM)' -> '(من البريد، 4 Jul, 3:07 PM)': the raw mail time kept beside the date."""
    return re.sub(r"\(from email, ([^)]*)\)", r"(من البريد، \1)", v)
_FOOTERS = {
    "Send the reference of the one you mean.": "أرسل رقم مرجع الذي تقصده.",
    "Send the reference with the revision you want.": "أرسل رقم المرجع مع المراجعة المطلوبة.",
    "Send a reference for the full status.": "أرسل رقم المرجع للحالة الكاملة.",
    "Send a reference and a revision for another revision.": "أرسل رقم المرجع والمراجعة لعرض مراجعة أخرى.",
    "Send a title word or a reference.": "أرسل كلمة من العنوان أو رقم المرجع.",
    "Send a reference for full details.": "أرسل رقم المرجع للتفاصيل.",
    "Please send the reference.": "أرسل رقم المرجع من فضلك.",
    "Sorry, Document Control lookups are available to admins only.": "عذراً، البحث في سجلات الوثائق متاح للمشرفين فقط.",
    "Please update the workbook in Excel; I check it for changes every 10 minutes.":
        "حدّث الملف في Excel؛ أفحص التغييرات كل 10 دقائق.",
    "I can't read the Document Control logs right now. Please try again later.":
        "لا أستطيع قراءة سجلات الوثائق الآن. حاول مرة أخرى لاحقاً.",
    f"Please send a title word (for example {_EXAMPLE_TOPIC}) or a reference.":
        f"أرسل كلمة من العنوان (مثل {_EXAMPLE_TOPIC}) أو رقم المرجع.",
    "Please send a reference or another title word.": "أرسل رقم المرجع أو كلمة أخرى من العنوان.",
}
_SENT_NOTES = {
    "I can only read the Document Control logs, not change them.": "أستطيع قراءة سجلات الوثائق فقط، ولا أستطيع تغييرها.",
    "There is nothing more to show from the last list.": "لا يوجد المزيد لعرضه من القائمة السابقة.",
    "Email mentions it, but it is not in MASTER LOGS.": "البريد يذكره لكنه غير موجود في MASTER LOGS.",
}
_ROW = re.compile(r"^(\S{1,4}|•) \*([^*\n]+):\*(?: (.*))?$")
_HEAD = re.compile(r"^(\S{1,4}) \*([^*\n]+)\*$")
_FOOT = re.compile(r"^_([^_\n].*)_$")


def _sentence(s: str) -> str:
    """A note / check sentence: the exact ones, the pattern rules of the old line translator, else the structure words."""
    if s in _SENT_NOTES:
        return _SENT_NOTES[s]
    if s in SENTENCES:
        return SENTENCES[s]
    for rx, fn in _RULES:
        m = rx.match(s)
        if m:
            return fn(m)
    m = re.match(r"^Taken as (\S+) \(the only item numbered (\S+)\)\.$", s)
    if m:
        return f"اعتبرته {m.group(1)} (البند الوحيد بالرقم {m.group(2)})."
    m = re.match(r"^(\d+) more match too\.$", s)
    if m:
        return f"يوجد {m.group(1)} مطابقة أخرى."
    m = re.match(r"^(\d+) of them mention it only as a location \(work above or on it\); they are listed last\.$", s)
    if m:
        return f"{m.group(1)} منها تذكره كموقع فقط (أعمال فوقه أو عليه)، وتظهر في آخر القائمة."
    m = re.match(r"^Email data last updated (.+?); this answer uses MASTER LOGS only\.$", s)
    if m:
        return f"آخر تحديث لبيانات البريد {m.group(1)}؛ هذه الإجابة من MASTER LOGS فقط."
    return state(s)


def _heading_text(text: str) -> str:
    if text in _HEADINGS:
        return _HEADINGS[text]
    m = re.match(r"^(.+?): latest update(?: \(newest (\d+) of (\d+)\))?$", text)
    if m:
        return f"{m.group(1)}: آخر تحديث" + (f" (الأحدث {m.group(2)} من {m.group(3)})" if m.group(2) else "")
    m = re.match(r"^(.+?): timeline(?: \(latest (\d+) of (\d+) revisions\))?$", text)
    if m:
        return f"{m.group(1)}: الجدول الزمني" + (f" (آخر {m.group(2)} من {m.group(3)} مراجعات)" if m.group(2) else "")
    m = re.match(r"^(.+) — (\d+) items?$", text)
    if m:
        return f"{m.group(1)} — {m.group(2)} بنداً"
    m = re.match(r"^(.+?): ([^:]+)$", text)                           # the status heading: "Paver: withdrawn"
    if m and STATUS.get(m.group(2).strip().lower()):
        return f"{m.group(1)}: {STATUS[m.group(2).strip().lower()]}"
    return text


def _row_value(label: str, value: str) -> str:
    v = value or ""
    if label == "Title":
        return re.sub(r" \(was: (.*)\)$", r" (سابقاً: \1)", v)
    if label == "Ref":
        return _REV_RE.sub(lambda r: "مراجعة " + ("غير مسجلة" if r.group(1) == "not logged" else r.group(1)), v)
    if label in ("Submitted", "Returned", "Withdrawn", "Received by consultant"):
        v = v.replace(_FROM_EMAIL, "(من البريد)")
        v = re.sub(r"^dated (.+) \(upcoming\)$", r"بتاريخ \1 (قادم)", v)
        return VALUES.get(v, _mail_note(re.sub(r"\(email (\d[^)]*)\)", r"(بريد \1)", v)))
    if label in ("Status", "Earlier", "Latest"):
        return VALUES.get(v, state(v.replace(_FROM_EMAIL, "(من البريد)")))
    if label in ("Note", "Check"):
        return _sentence(v)
    if label == "Summary":
        return _summary(v) or state(v)
    if label == "Types":
        return _split_line(v) or v
    if label == "Revisions":
        return state(v)
    if label == "MASTER LOGS":
        return {"missing": "غير موجود", "no submission date": "لا يوجد تاريخ تقديم",
                "no submission or return": "لا يوجد تقديم أو إرجاع", "not returned yet": "لم يعد بعد",
                "no decision recorded": "لا يوجد قرار مسجل"}.get(v) or state(v)
    if label == "Source":
        src, _, rest = v.partition(" (checked ")
        return SOURCES.get(src, src) + (f" (تم الفحص {rest[:-1]})" if rest.endswith(")") else "")
    return v


def _card_ar(ln: str, first: bool) -> str | None:
    """One line of a house-style card in Arabic, or None when it is not a card line."""
    m = _FOOT.match(ln)
    if m:
        t = m.group(1)
        src = re.match(r"^Source: (.+?) \(checked (.+)\)$", t)
        if src:
            return f"_المصدر: {SOURCES.get(src.group(1), src.group(1))} (تم الفحص {src.group(2)})_"
        sh = _SHOWING.match(t)
        if sh:
            return "_" + _list_line(t) + "_"
        return "_" + _FOOTERS.get(t, _sentence(t) if t in SENTENCES else t) + "_"
    if first:
        m = _HEAD.match(ln)
        if m:
            return f"{m.group(1)} *{_heading_text(m.group(2))}*"
    m = _ROW.match(ln)
    if m:
        icon, label, value = m.group(1), m.group(2), m.group(3) or ""
        if icon == "•":
            kind = label
            km = re.match(r"^([A-Z]{2,4}-[A-Z0-9]+-\d+) Rev (\S+)$", kind)
            if km:                                              # an update / timeline block head
                return f"• *{km.group(1)} مراجعة {km.group(2)}:* {value}".rstrip()
            if re.match(r"^\d{1,2} [A-Z][a-z]{2} \d{4}$", kind) or kind == "Date not logged":
                return f"• *{'التاريخ غير مسجل' if kind == 'Date not logged' else kind}:* {state(value)}".rstrip()
            if kind in _ROW_LABELS:
                return f"• *{_ROW_LABELS[kind]}:* {_row_value(kind, value)}".rstrip()
            return ln                      # a reference row: the key and the whole title stay as they are
        label_ar = _ROW_LABELS.get(label, label)
        return f"{icon} *{label_ar}:* {_row_value(label, value)}".rstrip()
    m = re.match(r"^• \+(\d+) more$", ln)
    if m:
        return f"• +{m.group(1)} أخرى"
    if re.match(r"^• [A-Z]{2,4}-[A-Z0-9]+-\d+$", ln):
        return ln                          # a bare reference under a group row
    return None


def _label_only(ln: str) -> str | None:
    """A row whose value is already Arabic (a note the service wrote in Arabic) keeps its value; only its label is
    translated, so an Arabic card never carries an English label."""
    m = _ROW.match(ln)
    if not m or m.group(2) not in _ROW_LABELS:
        return None
    return f"{m.group(1)} *{_ROW_LABELS[m.group(2)]}:*" + (f" {m.group(3)}" if m.group(3) else "")


def translate(text: str) -> str:
    """The Arabic display for an English one (see the module docstring for what stays Latin or English). A topic
    list's item block (the bold reference, the full title, one status line) keeps the reference and the title as
    they are and translates the status line (the block's last line)."""
    lines = (text or "").split("\n")
    out, i = [], 0
    while i < len(lines):
        ln = lines[i]
        if _KEY_LINE.match(ln):
            j = i + 1
            while j < len(lines) and lines[j].strip():
                j += 1
            block = lines[i:j]
            out += block[:-1] + ([state(block[-1])] if len(block) > 1 else [])
            i = j
            continue
        card = _label_only(ln) if has_arabic(ln) else _card_ar(ln, i == 0)
        if card is not None:
            out.append(card)
        else:
            out.append(_list_line(ln) or line(ln) if not has_arabic(ln) else line(ln))
        i += 1
    return "\n".join(out)


def arabic_share(text: str) -> float:
    """Share of Arabic letters among all letters (Latin references and codes counted): a rough 'is it Arabic'."""
    ar = len(re.findall(AR_LETTER, text or ""))
    la = len(re.findall(r"[A-Za-z]", text or ""))
    return ar / (ar + la) if ar + la else 0.0
