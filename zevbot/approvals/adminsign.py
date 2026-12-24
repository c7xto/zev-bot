"""Admin sign orders: an owner / admin who says "put RE sign", "approve RE", "sign as CM" ... about a gate pass gets it done.

Owner, 23 Nov: "this request the bot should never deny, as the second admin and I are the admins, it must do when said to".
Pure helpers, nothing here sends or touches state:

  parse(text)            -> Order | None   the order in the admin's words (English / Arabic), ONLY an order form
  pass_number_in(text)   -> '1035' | None  a number written with a prefix (pass, GP, #, رقم)
  read_pass(pdf)         -> PassInfo | None  None: not the bot's own Material Exit Pass layout
  sign_loose(...)        stamps the CM / RE signature + date onto a PDF the engine does not track (same boxes, same
                         images as zevbot.approvals.stamp)
  card(...)              the house-style cards (heading with an emoji, labelled rows, an italic footer)

Who may give the order is decided by the caller from trusted config (zevbot.roles PRIVILEGED = the owners); this module
does no role check.

What is an order (Opus review of 4828d67: a status, a complaint or a question must never sign): the WHOLE message is one
of these forms and nothing else, optionally after "please":
    approve | sign | stamp | sign off  [as | for | by] [the] ROLE [sign | signature | approval]
    put | add | place | apply | give | do | make  [the] ROLE  sign | signature | stamp | approval
    ROLE sign | approve                       (the role first, English only, no question mark)
    وقع | اعتمد | وافق | اختم  [على | ك | ب]  ROLE          ضع | حط | ضيف  توقيع | اعتماد | ختم  ROLE
followed only by filler words (for, pass, it, this, file, please ...) and pass numbers. ROLE is RE, CM, consultant,
contractor, الاستشاري, المقاول ... Several roles or passes may be joined by and / comma ("RE sign 1035, CM 1036").
Anything else ("Waiting for RE signature", "RE needs to sign", "CM signed", "RE sign?", "الاستشاري وقع") is not an order.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from zevbot import housestyle as HS
from zevbot.approvals import stamp as S
from zevbot.approvals import words as W

STAGES = ("cm", "re")
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_AR_MARKS = re.compile(r"[ً-ْٰـ]")
_AR = "؀-ۿ"

_LATIN = {
    "re": r"(?:R\.?\s?E|resident\s+engineer|consultant)",
    "cm": r"(?:C\.?\s?M|construction\s+manager|coordinator|contractor)",
}
_ARABIC = {
    "re": "(?:ال)?(?:استشاري|مهندس\\s+مقيم|المهندس\\s+المقيم|مقيم)",
    "cm": "(?:ال)?(?:مقاول|منسق|مدير\\s+(?:ال)?(?:مشروع|بناء|انشاءات|إنشاءات))",
}
ROLE_RX = {s: re.compile(_LATIN[s] + "|" + _ARABIC[s], re.I) for s in STAGES}
_ROLES = "|".join(_LATIN[s] + "|" + _ARABIC[s] for s in STAGES)


def _role(i: int) -> str:
    return f"(?P<r{i}>{_ROLES})"

_EN_NOUN = r"(?:sign|signature|stamp|approval)"
_EN_HEAD = re.compile(
    r"^(?:(?:put|add|place|apply|give|do|make)\s+(?:(?:the|a|my)\s+)?" + _role(1) + r"\s+" + _EN_NOUN + r"\b"
    r"|(?:approve|sign|stamp|sign\s*off)\s+(?:(?:as|for|by)\s+)?(?:the\s+)?" + _role(2) + r"(?:\s+(?:sign|signature|approval))?\b"
    r"|" + _role(3) + r"\s+(?:sign|approve)\b)", re.I)
_EN_ROLE_ONLY = re.compile(r"^(?:(?:and|as|the)\s+)*" + _role(1) + r"(?:\s+(?:sign|signature|approval|approve))?\b", re.I)
_AR_HEAD = re.compile(
    "^(?:(?:ضع|حط|ضيف|اضف|ضعلي|حطلي)\\s+(?:ال)?(?:توقيع|اعتماد|ختم)\\s+(?:(?:ك|ب)\\s*|(?:على\\s+)?)?" + _role(1) +
    "|(?:وقع|وقعها|اعتمد|اعتمدها|وافق|اختم)\\s+(?:(?:على|ك|ب)\\s*)?" + _role(2) + ")", re.I)
_AR_ROLE_ONLY = re.compile("^(?:(?:ك|ب)\\s*)?" + _role(1), re.I)
_POLITE = re.compile(r"^(?:(?:hi|hello|ok|okay|please|pls|kindly|can\s+you|could\s+you|would\s+you|"
                     "من\\s+فضلك|لو\\s+سمحت|رجاء|ارجو|ارجوك)[\\s,]+)+", re.I)
_BLOCK = re.compile(
    r"(?<![A-Za-z])(?:pending|waiting|wait|need|needs|will|refused|refuse|remove|removed|done|attached|sent|ask|wrong|fix|"
    r"not|never|don'?t|cancel|without|signed|approved|tomorrow|later|yesterday)(?![A-Za-z])"
    "|(?<![" + _AR + "])(?:ما|لم|لن|لا|بانتظار|انتظار|تم|تمت|بدون)(?![" + _AR + "])", re.I)
_FILLER = frozenset("for on to the this that it pass gp no number file pdf please pls now thanks thank you here and as of".split()) | \
    frozenset("على في التصريح تصريح الملف رقم هذا هذه من فضلك لو سمحت الان شكرا لي ل رجاء".split())
_POLITE_WORDS = frozenset("please pls now thanks thank you فضلك شكرا".split())
_SPLIT = re.compile(r"\s*(?:[,;]|\band\b|&|\+)\s*|\s+و\s+", re.I)
_NUM = re.compile(r"(?:\bGP-?|\bpass(?:\s*(?:no\.?|number|#))?|\bno\.?|#|تصريح|رقم)\s*[-:#]?\s*(\d{3,9})(?!\d)", re.I)
MAX_ORDER_CHARS = 200


@dataclass(frozen=True)
class Order:
    stages: tuple            # ('re',), ('cm',) or ('cm', 're'): the stages the admin asked for, CM first
    number: str | None       # the pass number written in the order (one number for the whole order), or None
    lang: str
    items: tuple = ()        # ((stage, number|None), ...) in the order written; differs from `number` only when multi
    bare: bool = False       # nothing but the order itself ("Approve RE", "Please put RE sign"): no pass, file or number named

    @property
    def multi(self) -> bool:
        """Different pass numbers for different stages ("RE sign 1035, CM 1036")."""
        return len({n for _s, n in self.items if n}) > 1


def _norm(text) -> str:
    return _AR_MARKS.sub("", str(text or "")).translate(AR_DIGITS)


def lang_of(text: str) -> str:
    t = str(text or "")
    ar, la = len(re.findall("[" + _AR + "]", t)), len(re.findall(r"[A-Za-z]", t))
    return "ar" if ar and ar >= la else "en"


def pass_number_in(text, bare: bool = False) -> str | None:
    """A pass number written WITH a prefix (pass 1035, GP-1035, #1035, رقم 1035). bare=True also takes a lone 3-6 digit
    number: only for text that is known to hold nothing but one number."""
    t = _norm(text)
    m = _NUM.search(t)
    if m is None and bare:
        nums = re.findall(r"(?<![\d/.:-])(\d{3,6})(?![\d/.:-])", t)
        m = re.search(r"(\d{3,6})", nums[0]) if len(nums) == 1 else None
    return str(int(m.group(1))) if m else None


def _stage(role_text: str) -> str:
    return next(s for s in STAGES if ROLE_RX[s].fullmatch(role_text.strip()))


def _tail(rest: str):
    """-> (numbers, only_polite) when `rest` holds nothing but filler words and pass numbers, else None."""
    nums, words = [], []
    for tok in re.findall(r"[A-Za-z]+|\d+|[" + _AR + "]+", rest.lower()):
        if tok.isdigit():
            if not 1 <= len(tok) <= 9:
                return None
            nums.append(str(int(tok)))
        elif tok in _FILLER:
            words.append(tok)
        else:
            return None
    return nums, all(w in _POLITE_WORDS for w in words) and not nums


def _clause(c: str, first: bool):
    """(stage, number|None, only_polite) for one clause, or None."""
    c = c.strip(" .!\t")
    m = _EN_HEAD.match(c) or _AR_HEAD.match(c) or (None if first else (_EN_ROLE_ONLY.match(c) or _AR_ROLE_ONLY.match(c)))
    if m is None:
        return None
    t = _tail(c[m.end():])
    if t is None or len(t[0]) > 1:
        return None
    return _stage(next(v for k, v in m.groupdict().items() if v and k.startswith("r"))), (t[0][0] if t[0] else None), t[1]


def parse(text) -> Order | None:
    """The sign / approve order in `text`, or None. See the module doc for the exact forms: a status, a complaint, a
    question, a past tense or a message with any other words is never an order."""
    t = _norm(text).strip()
    if not t or len(t) > MAX_ORDER_CHARS or "?" in t or "؟" in t or _BLOCK.search(t):
        return None
    t = _POLITE.sub("", t)
    clauses = [c for c in _SPLIT.split(t) if c and c.strip(" .!")]
    parts = []
    for i, c in enumerate(clauses):
        p = _clause(c, i == 0)
        if p is None:
            return None
        parts.append(p)
    if not parts:
        return None
    nums = {n for _s, n, _p in parts if n}
    items = []
    for s, n, _p in parts:
        n = n or (next(iter(nums)) if len(nums) == 1 else None)
        if (s, n) not in items:
            items.append((s, n))
    stages = tuple(s for s in STAGES if any(s == i[0] for i in items))
    return Order(stages, next(iter(nums)) if len(nums) == 1 else None, lang_of(t), tuple(items),
                 bare=len(parts) == 1 and parts[0][2] is True)

_ANSWER = re.compile(r"^(?:sign\s+)?(?:(?P<r1>" + _ROLES + r")\s+)?(?:sign\s+)?(?:(?:pass|gp|no\.?|number|#|تصريح|رقم)\s*[-:#]?\s*)?"
                     r"(\d{3,9})[\s.!]*$", re.I)


def number_answer(text) -> tuple | None:
    """A reply to the "Which pass?" card: "1036", "RE 1036", "sign 1036" -> (the stages it names or None, '1036').
    What the approvals engine reads as a yes or a no ("NO 1036", "OK 1036") is a command of its own, never a number."""
    bare = _POLITE.sub("", _norm(text).strip())
    if W.parse(text) is not None or W.parse(bare) is not None:
        return None
    m = _ANSWER.match(bare)
    if m is None:
        return None
    return ((_stage(m["r1"]),) if m["r1"] else None), str(int(m.group(2)))


# ---------------------------------------------------------------------------------------------- reading a pass PDF
@dataclass
class PassInfo:
    number: str | None       # from the PDF: 'PASS NO.' text or the approval log of its own stamper; None when absent
    signed: dict             # {'cm': bool, 're': bool}: the approval log or a picture in the signature box
    stamped: bool            # a company stamp was logged
    missing: list            # signature anchors the stamper cannot find (empty: it can sign)
    pages: int


def _picture_in_box(pm, page, stage) -> bool:
    try:
        sig_rect, _date = S._sig_geometry(pm, page, stage)
        for info in page.get_image_info():
            r = pm.Rect(info.get("bbox"))
            inter = r & sig_rect
            if not inter.is_empty and inter.get_area() >= 0.3 * min(r.get_area() or 1, sig_rect.get_area()):
                return True
    except Exception:
        return False
    return False


def read_pass(path) -> PassInfo | None:
    """The bot's own Material Exit Pass layout (the printed title, page 1) read from a forwarded / saved PDF: its pass
    number, who has signed, and whether the signature boxes can be found. None for any other PDF or an unreadable one.
    The title is the recognition. The number is not always printed as text (Word-made passes), so it also comes from
    the approval log the stamper writes into the PDF."""
    pm = S._pymupdf()
    try:
        with pm.open(str(path)) as d:
            if d.is_encrypted or d.needs_pass or d.page_count < 1:
                return None
            p0 = d[0]
            if "MATERIAL EXIT PASS" not in " ".join((p0.get_text("text") or "").upper().split()):
                return None
            log = [e for e in S.pdf_log_doc(d) if isinstance(e, dict)]
            number = None
            for pg in d:
                m = re.search(r"PASS\s*NO\.?\s*:?\s*(?:[A-Za-z]{0,6}-?)?(\d{1,9})", pg.get_text("text") or "", re.I)
                if m:
                    number = str(int(m.group(1)))
                    break
            for e in log:
                raw = str(e.get("pass") or "")
                if number is None and re.fullmatch(r"\D{0,6}\d{1,9}", raw):
                    number = str(int(re.sub(r"\D", "", raw)))
            signed = {s: any(e.get("role") == s for e in log) or _picture_in_box(pm, p0, s) for s in STAGES}
            return PassInfo(number, signed, any(e.get("role") == "company_stamp" for e in log),
                            S.missing_anchors(path), d.page_count)
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------- signing a loose PDF
def sign_loose(src, out, stage: str, s: dict, when: float, pass_no: str = "") -> Path:
    """Stamp the `stage` signature and the date onto a PDF the engine does not track (settings `s` = approvals.settings).
    Same signature image, same boxes, same date rule as the engine's own stamp. Raises S.StampRefused with a short
    reason (never a path) when the image is not set up or the boxes are not on the PDF. Test mode: watermarked."""
    person = s["approvers"][stage]
    sig = S.safe_image(s["signatures_dir"], person["signature_file"])
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.pdf")
    S.stamp_signature(src, tmp, stage, sig, when, pass_no, person["name"], extra={"admin_order": True, "loose": True})
    if s.get("mode") == "test":
        S.watermark(tmp, out, pass_no)
        tmp.unlink(missing_ok=True)
    else:
        tmp.replace(out)
    return out


# ---------------------------------------------------------------------------------------------- cards
WORD = {"en": {"cm": "CM", "re": "RE", "both": "CM and RE"},
        "ar": {"cm": "المقاول", "re": "الاستشاري", "both": "المقاول والاستشاري"}}
T = {
    "en": {"signed": "{who} signed", "pass": "Pass", "by": "By", "by_v": "admin order", "date": "Date",
           "next": "Next", "note": "Note", "missing": "Missing", "status": "Status",
           "which": "Which pass?", "which_v": "not found", "sign_as": "Sign as",
           "cannot": "{who} signature not applied", "done": "{who} already signed",
           "f_pdf": "Signed PDF attached.", "f_which": "Reply to the PDF, or send the pass number.",
           "f_fix": "Send the original pass PDF, or tell me and I will set it up.",
           "f_done": "Say it again to sign it once more."},
    "ar": {"signed": "توقيع {who}", "pass": "التصريح", "by": "بواسطة", "by_v": "أمر الإدارة", "date": "التاريخ",
           "next": "التالي", "note": "ملاحظة", "missing": "الناقص", "status": "الحالة",
           "which": "أي تصريح؟", "which_v": "غير موجود", "sign_as": "التوقيع بصفة",
           "cannot": "لم يُطبَّق توقيع {who}", "done": "{who} موقّع مسبقاً",
           "f_pdf": "الملف الموقّع مرفق.", "f_which": "رُدّ على الملف أو أرسل رقم التصريح.",
           "f_fix": "أرسل ملف التصريح الأصلي أو أخبرني لأجهّز التوقيع.", "f_done": "أعد الأمر لأوقّعه مرة أخرى."},
}
ICON = {"by": "👤", "next": "➡️", "note": HS.ICON_NOTE, "missing": "⚠️", "status": HS.ICON_STATE,
        "pass": HS.ICON_REF, "date": HS.ICON_DATE}


def _date(when) -> str:
    return datetime.fromtimestamp(when, S.DXB).strftime("%d/%m/%Y")


def card(lang: str, kind: str, stage: str = "re", number=None, when=None, rows=(), footer: str = "") -> str:
    """kind: signed | done | cannot | which. rows: extra (key, value) pairs, key one of next / note / missing / status.
    footer: a key of T (f_pdf, f_fix, f_done) or ''."""
    lg = "ar" if lang == "ar" else "en"
    t, who = T[lg], WORD[lg][stage]
    head = [(ICON["pass"], t["pass"], str(number))] if number else []
    extra = [(ICON[k], t[k], v) for k, v in rows]
    if kind == "signed":
        body = head + [(ICON["by"], t["by"], t["by_v"])] + ([(ICON["date"], t["date"], _date(when))] if when else []) + extra
        return HS.card("✍️", t["signed"].format(who=who), body, footer=t.get(footer, ""))
    if kind == "done":
        return HS.card("ℹ️", t["done"].format(who=who), head + extra, footer=t.get(footer, ""))
    if kind == "cannot":
        return HS.card("⚠️", t["cannot"].format(who=who), head + extra, footer=t.get(footer, ""))
    rows = [(ICON["pass"], t["pass"], str(number) if number else t["which_v"]), ("✍️", t["sign_as"], who)]
    return HS.card("❓", t["which"], rows + extra, footer=t["f_which"])


NEXT = {
    "en": {"loose": "Signed on the PDF you sent (not on record)", "had_sig": "The box already held a signature",
           "final": "Final PDF sent", "to_re": "Sent to the RE for approval", "to_cm": "Waiting for the CM",
           "re_first": "RE signed before the CM", "complete": "Complete, final PDF attached",
           "waiting_re": "Waiting for the RE", "waiting_cm": "Waiting for the CM",
           "REJECTED": "Rejected, not active", "CANCELLED": "Cancelled, not active", "EXPIRED": "Expired, not active",
           "not_ready": "The pass could not be prepared, the owners are told",
           "file_changed": "The pass file changed or is missing",
           "no_image": "The signature image is not set up", "no_boxes": "Signature boxes not found on the pass",
           "no_re": "No RE is set up to receive the pass next",
           "no_cm": "No CM is set up to receive the pass next",
           "no_stamp": "The company stamp image is not set up", "nothing": "Nothing was signed",
           "partial": "{done} signed · {stage} not signed"},
    "ar": {"loose": "وُقّع على الملف الذي أرسلته (غير مسجّل)", "had_sig": "الخانة تحتوي توقيعاً مسبقاً",
           "final": "أُرسل الملف النهائي", "to_re": "أُرسل للاستشاري للاعتماد", "to_cm": "بانتظار المقاول",
           "re_first": "وقّع الاستشاري قبل المقاول", "complete": "مكتمل، الملف النهائي مرفق",
           "waiting_re": "بانتظار الاستشاري", "waiting_cm": "بانتظار المقاول",
           "REJECTED": "مرفوض، غير فعّال", "CANCELLED": "ملغى، غير فعّال", "EXPIRED": "منتهي، غير فعّال",
           "not_ready": "تعذّر تجهيز التصريح، تم إبلاغ الملاك",
           "file_changed": "ملف التصريح تغيّر أو غير موجود",
           "no_image": "صورة التوقيع غير مجهّزة", "no_boxes": "لم أجد خانات التوقيع في التصريح",
           "no_re": "لا يوجد استشاري مجهّز لاستلام التصريح بعد ذلك",
           "no_cm": "لا يوجد مقاول مجهّز لاستلام التصريح بعد ذلك",
           "no_stamp": "صورة ختم الشركة غير مجهّزة", "nothing": "لم يتم توقيع أي شيء",
           "partial": "{done} موقّع · {stage} غير موقّع"},
}


SEEN = {"en": {"head": "Material Exit Pass", "cm_on": "CM signed", "cm_off": "CM not signed", "re_on": "RE signed",
               "re_off": "RE not signed", "foot": "Tell me which signature to add.", "state": "Status"},
        "ar": {"head": "تصريح خروج مواد", "cm_on": "المقاول موقّع", "cm_off": "المقاول غير موقّع",
               "re_on": "الاستشاري موقّع", "re_off": "الاستشاري غير موقّع", "foot": "قل لي أي توقيع أضيف.",
               "state": "الحالة"}}


def seen_card(lang: str, info: PassInfo) -> str:
    """ONE card for a forwarded Material Exit Pass PDF the bot recognises (never "I can't open the file")."""
    t = SEEN["ar" if lang == "ar" else "en"]
    rows = []
    if info.number:
        rows.append((HS.ICON_REF, T["ar" if lang == "ar" else "en"]["pass"], info.number))
    rows.append((HS.ICON_STATE, t["state"], " · ".join(t[f"{s}_{'on' if info.signed[s] else 'off'}"] for s in STAGES)))
    return HS.card("📄", t["head"], rows, footer=t["foot"])


# ---- the confirm card (a voice order, a forwarded message) and the several-passes card ---------------------------------
CONFIRM = {"en": {"head": "Sign as {who}?", "by_voice": "voice order", "by_forwarded": "forwarded message",
                  "foot": "Reply YES to sign"},
           "ar": {"head": "توقيع {who}؟", "by_voice": "أمر صوتي", "by_forwarded": "رسالة محوّلة",
                  "foot": "رُدّ بنعم للتوقيع"}}


def confirm_card(lang: str, stages, number, how: str) -> str:
    """ONE card before an order that is not acted on at once: how = 'voice' | 'forwarded'. The admin's typed YES signs."""
    lg = "ar" if lang == "ar" else "en"
    t, w = CONFIRM[lg], WORD[lg]
    who = w["both"] if len(stages) > 1 else w[stages[0]]
    rows = ([(HS.ICON_REF, T[lg]["pass"], str(number))] if number else []) + [("👤", T[lg]["by"], t["by_" + how])]
    return HS.card("✍️", t["head"].format(who=who), rows, footer=t["foot"])


MULTI = {"en": {"head": "Sign orders", "pass": "Pass", "skipped_no_pass": "skipped, no pass number",
                "skipped_record": "skipped, not on record (send its PDF)", "done": "signed",
                "foot": "Each pass is listed with what was done."},
         "ar": {"head": "أوامر التوقيع", "pass": "التصريح", "skipped_no_pass": "تم تخطيه، لا يوجد رقم تصريح",
                "skipped_record": "تم تخطيه، غير مسجّل (أرسل ملفه)", "done": "تم التوقيع",
                "foot": "كل تصريح مع ما تم عليه."}}


def multi_result(lang: str, key: str, stages=()) -> str:
    lg = "ar" if lang == "ar" else "en"
    who = " + ".join(WORD[lg][s] for s in stages)
    return (f"{who}: " if who else "") + MULTI[lg][key]


def card_heading(card_text: str) -> str:
    """The heading of a card without the markup: '✍️ *RE signed*' -> '✍️ RE signed'."""
    return " ".join(str(card_text).split("\n", 1)[0].replace("*", "").split())


def multi_card(lang: str, rows) -> str:
    """ONE card for an order about several passes: a row per pass with what was done or skipped."""
    lg = "ar" if lang == "ar" else "en"
    t = MULTI[lg]
    return HS.card("✍️", t["head"], [(HS.ICON_REF, f"{t['pass']} {n}", res) for n, res in rows], footer=t["foot"])
