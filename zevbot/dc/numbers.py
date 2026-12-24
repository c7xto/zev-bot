"""A number alone is not a search key: answer a vague submittal number the way a document controller would search.

Owner's rule: "to search submittals, tell either the subject, the keyword, or the proper reference number ... if you were
me, how you would search the logs if someone asked." In that order of precision (keep it when changing the lookup):

  1. a FULL reference (type + discipline + number, e.g. SD-ARC-0012) is an exact lookup (zevbot.dc.refs, the family rule);
  2. a TYPE plus a number (SD 12, "material 12") narrows to ONE sheet of the log: every logged reference of that type whose
     number is 12, whatever the discipline;
  3. a SUBJECT or KEYWORD is a title search (zevbot.dc.topic);
  4. a DISCIPLINE or a STATUS narrows any of the above further (SD ARC 12, "approved SD 12");
  5. a BARE number ("submittal 12", "no 12", "رقم 12", "item 5", "#12", "rev 2 of 14") is NOT a search key. It never gets a
     count or a verdict. Its candidates are the logged references with that number:
       - exactly one  -> that item is answered and the reply names its full reference ("Taken as *WIR-STR-1250*");
       - two to five  -> numbered choices with titles; the bot never picks one;
       - more or none -> one short line asking for the full reference (an example built from the log's real prefixes),
                         the subject, or a word from the title.

Pure functions (no I/O); zevbot.dc.service wires them into dc_lookup and dc_timeline.
"""
from __future__ import annotations

import re
from collections import Counter

from zevbot import housestyle as HS
from zevbot import profile as P
from zevbot.dc.display import TYPE_ORDER
from zevbot.dc.refs import family

MAX_CHOICES = 5
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# numbers that are not an item number: a revision, a duration, a date, a time
_MASK = re.compile(
    r"\b(?:rev(?:ision)?\.?|مراجعة|مراجعه|ريف)\s*0*\d+"                                   # rev 2, مراجعة 2
    r"|\b\d+\+?\s*(?:days?|weeks?|hours?|hrs?|months?|years?|يوم|ايام|أيام|اسبوع|أسبوع|اسابيع|أسابيع|ساعة|ساعه|ساعات|شهر|اشهر)"
    r"|\b\d{1,2}[/.\-]\d{1,2}(?:[/.\-]\d{2,4})?\b"                                         # 12/11, 12-11-2026
    r"|\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?:\s+\d{2,4})?"  # 12 Nov
    r"|\b\d{1,2}[:.]\d{2}\s*(?:am|pm)?\b|\b\d{1,2}\s*(?:am|pm)\b",                         # 4:30 pm
    re.I)
_NUMBER = re.compile(r"(?<![\w/.:-])#?(\d{1,5})(?![\w/:-])")
_SUBMITTAL_WORD = re.compile(r"\bsubmittals?\b|مقدم", re.I)
# the word "submittal" means these document types (as in zevbot.dc.submittals.SUBMITTAL_TYPES, without RFIs)
SUBMITTAL_TYPES = P.get_strs("doctypes.submittal_numbers")


def normalize_digits(text: str) -> str:
    """Arabic-Indic digits (٠-٩) become ASCII digits."""
    return (text or "").translate(_AR_DIGITS)


# a number is an ITEM number only after an item cue (or when the question is nothing but the number and status words):
# years, counts ("latest 5 submittals", "12 pending"), "ok 12", "at 12", "CM 12" and "PO 4500" are not item numbers.
#   explicit cue : no, #, ref, item, number, رقم, بند ...     -> any number, years included ("SD no 2026")
#   weak cue     : a document type or discipline code, or the word "submittal" / "material" / "المقدم" ...
#                  -> an item number, but never a year ("SD 2026" is not item 2026)
# Only real document types (SD MAT PRQ MS TEC SAM RFI CVI NCR SOR WFI WIR MIR) and disciplines are weak cues: CM, PO,
# GRN and any other two-to-four letter code are not.
_EXPLICIT = {"no", "nr", "number", "num", "ref", "reference", "item", "#", "n°", "№",
             "رقم", "الرقم", "بند", "البند", "نمرة", "النمرة", "مرجع", "المرجع"}
_WEAK_WORDS = {"submittal", "doc", "document", "sub", "material", "drawing", "statement", "technical", "prequal",
               "prequalification", "qualification", "sample", "request", "مقدم", "المقدم", "مستند", "المستند"}
_TYPE_WORDS = {"sd", "prq", "tec", "rfi", "ncr", "sor", "wir", "mir", "wfi", "cvi"}      # any case ("sd 12")
_TYPE_CAPS = {"MS", "MAT", "SAM", "MT", "PQ"}                                              # capitals only: "mat 12 pcs", "Sam 12" are not
# Any other two-to-four CAPITAL letters beside a number are taken as a discipline code (the log has ZLA, GEO, IRR, ZGC ...),
# except these: purchase orders, invoices, units, letters of the alphabet, emirates, abbreviations. CM and PO are not item cues.
_NOT_CODES = {"OK", "AT", "IN", "ON", "OF", "IS", "TO", "BY", "OR", "AND", "THE", "FOR", "PM", "AM", "ANY", "ALL", "NO",
              "CM", "PO", "LPO", "GRN", "VAT", "GP", "DN", "DO", "IPC", "BOQ", "VO", "SI", "AED", "USD", "UAE", "KG", "MM",
              "DXB", "AUH", "RAK", "AJM", "SHJ", "FUJ", "UAQ", "TRN", "INV", "REF", "NOS", "PCS", "QTY", "ETA", "ID", "TEL", "PH"}
# the words of a question that is only "is <number> approved?": status words (anchors) and filler
_STATUS_WORDS = set("approved rejected pending returned submitted open closed accepted status".split()) | set(
    "معتمد معتمدة معتمده اعتماد مرفوض مرفوضة معلق معلقة مقبول مقدم مقدمة مفتوح مفتوحة مغلق مغلقة رجع رجعت رجعو حالة الحالة".split())
_FILLERS = set("""is was are the a an it this that status of approved rejected pending returned submitted open closed done
accepted or and please pls check what whats about how state update updates any has have been did does
""".split()) | set("""هل ما ماذا ايش شو وش صار حالة الحالة وضع معتمد معتمدة معتمده اعتماد تم تمت الموافقة موافق عليه عليها
مرفوض مرفوضة معلق معلقة مقبول مقدم مقدمة رجع رجعت رجعو مفتوح مفتوحة مغلق مغلقة منجز عن و أو او هو هي بخصوص من""".split())
_YEAR = (2020, 2035)
_COUNT_NOUN = (r"(?:submittals?|drawings?|items?|rfis?|ncrs?|sors?|wirs?|mirs?|documents?|requests?|materials?|samples?|"
               r"statements?|results?|days?|مقدمات|بنود|مستندات|رسومات|طلبات)")
_COUNT_MASK = re.compile(
    rf"\b\d+\s+(?=(?:\w+\s+){{0,1}}{_COUNT_NOUN}\b)|"                                  # "12 submittals", "12 pending submittals"
    r"(?:\blatest|\blast|\btop|\bfirst|\brecent|\bnewest|\boldest|آخر|اخر|أول|اول|أحدث)\s+\d+",
    re.I)
_REV_OF = re.compile(r"\b(?:rev(?:ision)?\.?|مراجعة|مراجعه|ريف)\s*0*\d+\s+(?:of|من)\s+(?=#?\d)", re.I)
_CUE_GLUE = re.compile(r"(?:\b(no|nr|ref|reference|item|number)|(رقم|الرقم|بند|البند|نمرة|النمرة|مرجع|المرجع))"
                       r"\s*[.:/()\-]*\s*(?=#?\d)", re.I)    # "no.12", "ref:12", "رقم12", "رقم (12)" -> "no 12" / "رقم 12"
_AR_PREFIXES = ("لل", "وب", "ول", "و", "ب", "ل")       # "للبند", "برقم", "والبند" = a one-letter prefix + the cue
_LINK = re.compile(r"(?:\bor|\band|&|,|و|أو|او|،)\s*$", re.I)


def _cue(before: str, hashed: bool) -> int:
    """2 = an explicit item cue (no, #, ref, item, رقم), 1 = a weak one (a document type or discipline code, the word
    "submittal"), 0 = none, from the word just before the number."""
    if hashed:
        return 2
    m = re.search(r"([^\s]+)\s*$", before)
    if not m:
        return 0
    w = m.group(1).strip(".:-")
    low = w.lower()
    if low in _EXPLICIT or low.endswith("#"):
        return 2
    if any(low.startswith(pre) and low[len(pre):] in _EXPLICIT for pre in _AR_PREFIXES):
        return 2
    if low in _WEAK_WORDS or low in _TYPE_WORDS or w in _TYPE_CAPS:
        return 1
    if re.fullmatch(r"[A-Z]{2,4}", w) and w not in _NOT_CODES:      # a discipline code (STR, ZLA, IRR ...)
        return 1
    return 0


def extract_numbers(text: str) -> list[str]:
    """The item numbers of a question (digit strings, in order). A number counts only after an item cue (no, #, ref, item,
    submittal, a document type or discipline code, رقم) or when the question is just the number and status words
    ("is 12 approved?"). Not item numbers: a revision, a duration, a date or time, a year without an explicit cue
    ("SD 2026", "approved in 2026"), a count before a noun ("latest 5 submittals", "12 submittals pending"), "ok 12",
    "CM 12", "PO 4500". ("12 pending" alone is read as item 12: it is a bare number plus a status word.)
    'rev 2 of 14' -> ['14']; 'pending over 14 days' -> []; '#12' -> ['12']; '1,250' -> ['1250'];
    'is 1250 approved or 12?' -> ['1250', '12'] (several numbers: the caller asks, never picks)."""
    t = normalize_digits(text)
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)
    t = _REV_OF.sub("no ", t)
    t = _CUE_GLUE.sub(lambda m: (m.group(1) or m.group(2)) + " ", _COUNT_MASK.sub(" ", _MASK.sub(" ", t)))
    found = [(m, m.group(1)) for m in _NUMBER.finditer(t)]
    if not found:
        return []
    rest = re.findall(r"\w+", _NUMBER.sub(" ", t).lower())
    bare = all(w in _FILLERS for w in rest)          # nothing but the number and status words
    out, prev_ok = [], False
    for m, n in found:
        before = t[:m.start()]
        cue = _cue(before, m.group(0).startswith("#"))
        year = _YEAR[0] <= int(n) <= _YEAR[1]
        linked = prev_ok and bool(_LINK.search(before))
        ok = cue == 2 or (not year and (cue == 1 or bare or linked))
        prev_ok = ok or (cue == 1 and year)      # "SD 2026 and 12": the dropped year still carries its cue to the 12
        if ok:
            out.append(n)
    return out


_ROUTER_TYPES = _TYPE_WORDS | {"ms", "mat", "pq"}                      # MT (metric tons) and SAM stay with the classifier
_ROUTER_WORDS = _FILLERS | _EXPLICIT | _WEAK_WORDS | _ROUTER_TYPES
# a status word alone is no anchor ("1016 status", "12 pending": a gate pass or a count), nor a lone weak noun ("material 20")
_ROUTER_ANCHORS = (_EXPLICIT - {"number", "num", "nr", "#", "n°", "№"}) | {"submittal", "المقدم", "مقدم"} | _ROUTER_TYPES


def _unprefix(w: str) -> str:
    """"للبند" -> "بند", "برقم" -> "رقم": a one-letter Arabic prefix in front of a cue word."""
    for pre in _AR_PREFIXES:
        if w.startswith(pre) and w[len(pre):] in _EXPLICIT:
            return w[len(pre):]
    return w


def asks_about_item(text: str) -> bool:
    """For the router: the message is nothing but an item number with item cues, a document type and status words
    around it ("item 12 status", "is submittal 12 approved?", "رقم 12 معتمد"), with at least one anchor: an explicit cue
    (no, item, ref, رقم, بند), "submittal" or a document type. Any other word (truck, plate, PO, invoice, bags, ok,
    approve, a place), a status word alone ("1016 status"), a weak noun alone ("material 20"), a number of 5+ digits
    (a plate, a phone) and a lone number or bare "#12" all stay with the classifier, as before."""
    nums = extract_numbers(text)
    if not nums or any(len(n) > 4 for n in nums):
        return False
    words = [_unprefix(w) for w in re.findall(r"[^\W\d_]+", normalize_digits(text).lower())]
    return (bool(words) and all(w in _ROUTER_WORDS for w in words)
            and (any(w in _ROUTER_ANCHORS for w in words) or "#" in text))


def number_index(keys) -> dict[int, list[str]]:
    """{number value: sorted logged keys with that number} (66, 066 and 0066 are one number)."""
    out: dict[int, list[str]] = {}
    for k in keys:
        f = family(k)
        if f is not None:
            out.setdefault(f[2], []).append(k)
    order = {t: i for i, t in enumerate(TYPE_ORDER)}
    return {n: sorted(set(ks), key=lambda k: (order.get(k.split("-")[0], 99), k)) for n, ks in out.items()}


def wants_submittals(text: str) -> bool:
    return bool(_SUBMITTAL_WORD.search(text or ""))


def candidates(index: dict[int, list[str]], n: int, types=None, discs=None) -> list[str]:
    """Logged keys numbered n, narrowed by type (a type word, or the word 'submittal') and discipline."""
    out = []
    for k in index.get(int(n), []):
        t, d = k.split("-")[0], k.split("-")[1]
        if types and t not in types:
            continue
        if discs and d not in discs:
            continue
        out.append(k)
    return out


def example_ref(keys, cands: list[str], n: int, types=None) -> str:
    """One real-looking reference for the ask line: the first candidate, else the log's most common type-discipline
    prefix (restricted to the asked types) with this number."""
    if cands:
        return cands[0]
    counts = Counter(k.rsplit("-", 1)[0] for k in keys if k.count("-") == 2 and (not types or k.split("-")[0] in types))
    prefix = counts.most_common(1)[0][0] if counts else "SD-ARC"
    return f"{prefix}-{int(n):04d}"


# ---------------------------------------------------------------- texts (English / Arabic): cards (zevbot/housestyle.py)
def ask_text(shown: str, example: str, lang: str = "en") -> str:
    if lang == "ar":
        return HS.card(HS.ICON_ASK, "أي بند تقصد؟", [(HS.ICON_FIND, "المطلوب", shown)],
                       footer=f"أرسل رقم المرجع كاملاً (مثل {example}) أو الموضوع أو كلمة من العنوان.")
    return HS.card(HS.ICON_ASK, "Which item do you mean?", [(HS.ICON_FIND, "Asked", shown)],
                   footer=f"Send the full reference (for example {example}), the subject, or a word from the title.")


def ask_many_text(shown: list[str], example: str, lang: str = "en") -> str:
    """Two or more item numbers in one question: one card, never a pick for any of them."""
    if lang == "ar":
        return HS.card(HS.ICON_ASK, "أي بنود تقصد؟", [(HS.ICON_FIND, "المطلوب", "، ".join(shown))],
                       footer=f"أرسل رقم المرجع كاملاً لكل واحد (مثل {example}) أو الموضوع.")
    return HS.card(HS.ICON_ASK, "Which items do you mean?", [(HS.ICON_FIND, "Asked", ", ".join(shown))],
                   footer=f"Send the full reference of each (for example {example}) or the subject.")


def choices_text(shown: str, items: list[tuple[str, str]], lang: str = "en") -> str:
    """items: [(key, short title)]: numbered, never picked for the user."""
    head = f"أي واحد تقصد بالرقم {shown}؟" if lang == "ar" else f"Which one do you mean by {shown}?"
    foot = "أرسل رقم المرجع كاملاً." if lang == "ar" else "Send the full reference."
    return HS.card(HS.ICON_ASK, head, items=[HS.item(i, k, t) for i, (k, t) in enumerate(items, 1)], footer=foot)


def taken_note(key: str, shown: str, lang: str = "en") -> str:
    """The note row naming the item taken (the service puts it right under the heading)."""
    if lang == "ar":
        return f"اعتبرته {key} (البند الوحيد بالرقم {shown})."
    return f"Taken as {key} (the only item numbered {shown})."
