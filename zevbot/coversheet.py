"""Which kind of cover sheet a submittal PDF holds (docs/COVER_SHEETS.md): fresh-clean, fresh-signed, commented,
plus whether the PDF is the full submittal, or "unsure" (never served as a kind).

Cues (all local: pymupdf text and rendering, the rapidocr engine already used by zevbot/hse/noise_ocr.py):
  form page   the first page (of the first MAX_SCAN_PAGES) whose text says "... SUBMITTAL" and "Section A" / "Section B";
              text layer first, OCR for scans. "Page 1 of 2" puts Section B on the next page.
  received    the consultant's RECEIVED stamp: the word RECEIVED in capitals (OCR / text), or a red-ink blob on the form page
  comments    coloured ink (blue / black handwriting, red typed text) inside the Section B comment area
  our stamp   a blue round blob in the Section A contractor block (the company stamp + signature)
Kinds: the consultant's stamp or comments = COMMENTED (returned). Neither, with our stamp = FRESH_SIGNED. Neither, no stamp,
a digital text layer = FRESH_CLEAN. Anything else (a scan whose anchors cannot be read, conflicting cues) = UNSURE.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

from zevbot import profile as P

FRESH_CLEAN, FRESH_SIGNED, COMMENTED, UNSURE = "fresh_clean", "fresh_signed", "commented", "unsure"
KINDS = (FRESH_CLEAN, FRESH_SIGNED, COMMENTED)
MAX_SCAN_PAGES = 8
DPI = 72

_HEADER = re.compile(r"(?:SHOP\s*DRAWING|MATERIAL|METHOD\s*(?:OF\s*)?STATEMENT|TECHNICAL|PRE-?QUALIFICATION|SAMPLE)"
                     r"\s*SUBMITTAL|REQUEST\s*FOR\s*INFORMATION", re.I)
# OCR reads "Sectlon A", "Submital Detalls", "Engineer's Commerls": the anchors allow for it
_SECTION_A = re.compile(r"Sec\w{0,2}on\s*A\b|Subm\w*\s*Det", re.I)
_SECTION_B = re.compile(r"Sec\w{0,2}on\s*B\b|Eng\w*'?s\s*Com", re.I)
_PAGE_1_OF_2 = re.compile(r"Page\s*1\s*of\s*2", re.I)
_RECEIVED_CAPS = re.compile(r"RECEIVED|RECEIVE[O0D]|REC[EF]IVED")       # the stamp word; the label is "Received by"
_NOTES = re.compile(r"attached\s*notes|ottoched|atfached|no\.?\s*of\s*pages", re.I)
_APPROVAL = re.compile(r"Approval\s*Status", re.I)

_LOCK = threading.Lock()
_ENGINE = None


def _ocr_engine():
    global _ENGINE
    with _LOCK:
        if _ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR
            _ENGINE = RapidOCR()
        return _ENGINE


@dataclass
class Words:
    """Text pieces of one page with boxes in page pixels (at DPI)."""
    items: list = field(default_factory=list)       # (x0, y0, x1, y1, text)
    source: str = "text"

    def text(self) -> str:
        return "\n".join(t for *_b, t in self.items)

    def find(self, rx) -> tuple | None:
        for x0, y0, x1, y1, t in self.items:
            if rx.search(t):
                return (x0, y0, x1, y1, t)
        return None


def page_words(page, img_path: str | None = None, ocr=None) -> Words:
    """The text layer when the page has one, else OCR of its rendering (img_path)."""
    k = DPI / 72.0
    items = []                                    # one item per text LINE: a block can hold Section B and the notes
    try:
        for blk in (page.get_text("dict") or {}).get("blocks", []):
            for ln in blk.get("lines", []):
                t = " ".join("".join(sp.get("text", "") for sp in ln.get("spans", [])).split())
                if t:
                    x0, y0, x1, y1 = ln["bbox"]
                    items.append((x0 * k, y0 * k, x1 * k, y1 * k, t))
    except Exception:
        items = []
    if sum(len(t) for *_b, t in items) >= 200:
        return Words(items, "text")
    if img_path is None:
        return Words(items, "none")
    eng = ocr or _ocr_engine()
    try:
        res, _ = eng(img_path)
    except Exception:
        return Words([], "ocr_error")
    out = []
    for box, txt, _score in (res or []):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        out.append((min(xs), min(ys), max(xs), max(ys), str(txt)))
    return Words(out, "ocr")


@dataclass
class Cues:
    form_page: int = -1
    two_page: bool = False
    text_layer: bool = False
    received_word: bool = False
    red_ink: float = 0.0          # red pixels per 1000 below the header
    comment_ink: float = 0.0      # coloured / dark ink per 1000 in the Section B comment area
    our_stamp: float = 0.0        # blue pixels per 1000 in the Section A contractor block
    anchors: bool = False         # Section B and the notes line located
    pages: int = 0
    approval_ink: float = 0.0     # coloured pen ink in the Approval Status boxes (a tick)
    born_digital: bool = False    # a text layer and no full-page image
    header_refs: tuple = ()       # references named in the header box
    header_rev: int | None = None


@dataclass
class Verdict:
    kind: str
    full: bool
    form_pages: list
    cues: Cues
    why: str = ""


def _render(page, path: str):
    pix = page.get_pixmap(dpi=DPI)
    pix.save(path)
    return pix


def _counts(img, box, pred) -> float:
    x0, y0, x1, y1 = (int(max(0, v)) for v in box)
    x1, y1 = min(x1, img.width), min(y1, img.height)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    px = img.load()
    n = hit = 0
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            n += 1
            if pred(*px[x, y]):
                hit += 1
    return 1000.0 * hit / n if n else 0.0


def _peak(img, box, pred, cell: int = 36) -> float:
    """The densest cell (per 1000) of a grid over the box: a stamp is dense in one place, a logo or a tick is not."""
    x0, y0, x1, y1 = (int(max(0, v)) for v in box)
    x1, y1 = min(x1, img.width), min(y1, img.height)
    px = img.load()
    best = 0.0
    for cy in range(y0, max(y0, y1 - cell) + 1, cell // 2):
        for cx in range(x0, max(x0, x1 - cell) + 1, cell // 2):
            n = hit = 0
            for y in range(cy, min(cy + cell, y1), 2):
                for x in range(cx, min(cx + cell, x1), 2):
                    n += 1
                    if pred(*px[x, y]):
                        hit += 1
            if n:
                best = max(best, 1000.0 * hit / n)
    return best


def _comment_box(words: "Words", width: int):
    """(x0, y0, x1, y1) of the Section B comment area from the anchors on that page, or None."""
    sec_b, notes, appr = words.find(_SECTION_B), words.find(_NOTES), words.find(_APPROVAL)
    top = sec_b[3] + 4 if sec_b else (appr[1] - 4 if appr else None)
    if top is None or not notes or notes[1] <= top + 20:
        return None
    left = sec_b[0] if sec_b else 30
    right = appr[0] - 4 if appr and appr[0] > left + 40 else width * 0.62
    return (left, top, right, notes[1] - 2)


def _red(r, g, b):
    return r > 160 and r - g > 60 and r - b > 30


def _blue(r, g, b):
    return b > 110 and b - r > 45 and b - g > 20


def _ink(r, g, b):            # coloured ink (blue / red / green) or dark pen strokes
    mx, mn = max(r, g, b), min(r, g, b)
    return (mx - mn > 50 and mx > 90) or mx < 70


VERSION = 2                     # bump when the cues or thresholds change: every file is judged again
_CONTRACTOR_SIGN = re.compile(r"beha\w*\s*o[fl]\s*the\s*Co\w*tr|Prepared\s*by", re.I)   # OCR: "behall ofthe Confractor"
_HEAD_REV = re.compile(r"(?<![Ff]orm )(?<!FORM )\b(?:Rev(?:ision)?|REV)\s*(?:No\.?|Number)?\s*[.:#]?\s*(\d{1,2})(?!\d)")
_STAMP_WORD = re.compile(r"RECEIVED|RECEIVE[O0D]|REC[EF]IVED")
_REV_LABEL = re.compile(r"(?<![Ff]orm )(?<!FORM )\b(?:Rev(?:ision)?|REV)\b")


def header(words: Words, height: float, page=None, ocr=None) -> tuple[tuple, int | None]:
    """(submittal references, the Rev box) read from the header area (the top 30%) of a form page; the Rev is None
    when it cannot be read or reads two ways (the footer's "Form Rev 00" is never the Rev box)."""
    from zevbot import filereq as FR
    head = [it for it in words.items if it[1] < height * 0.3]
    text = " ".join(it[4] for it in head)
    refs = tuple(r for r in FR._ref_tuples(text) if r[0] in ("SD", "MAT", "MS", "TEC", "PRQ", "RFI", "SAM"))
    revs = set()
    for x0, y0, x1, y1, t in head:                # the value inside the same piece, or the number just right of it
        if not _REV_LABEL.search(t):
            continue
        m = _HEAD_REV.search(t)
        if m:
            revs.add(int(m.group(1)))
            continue
        cy = (y0 + y1) / 2
        near = [(a0 - x1, s) for a0, b0, a1, b1, s in head
                if re.fullmatch(r"\s*\d{1,2}\s*", s) and abs((b0 + b1) / 2 - cy) <= max(6.0, (y1 - y0) * 0.6)
                and 0 <= a0 - x1 <= 140]
        if near:
            d, txt = min(near)
            val = [it for it in head if it[4] == txt and 0 <= it[0] - x1 <= 140]
            hi = _reread_digits(page, val[0], ocr) if (page is not None and words.source == "ocr" and val) else None
            revs.add(hi if hi is not None else int(txt))
    # the Ref No box often carries the revision too ("...-0007-01"): on a scan both must agree
    suffix = {int(m.group(4) or m.group(5)) for m in FR._LOOSE_REF.finditer(text) if m.group(4) or m.group(5)}
    if words.source == "ocr" and suffix and revs and suffix != revs:
        return refs, None
    if not revs and len(suffix) == 1:
        revs = suffix
    return refs, (revs.pop() if len(revs) == 1 else None)


def _reread_digits(page, box, ocr=None) -> int | None:
    """OCR one small box again at a high resolution (72 dpi reads "01" as "10"); the digits, or None."""
    import os
    import tempfile
    import pymupdf
    k = 72.0 / DPI
    x0, y0, x1, y1 = box[:4]
    clip = pymupdf.Rect(x0 * k - 3, y0 * k - 3, x1 * k + 3, y1 * k + 3)
    with tempfile.TemporaryDirectory(prefix="zevbot-rev-") as tmp:
        path = os.path.join(tmp, "r.png")
        try:
            page.get_pixmap(dpi=240, clip=clip).save(path)
            res, _ = (ocr or _ocr_engine())(path)
        except Exception:
            return None
    digits = "".join(re.sub(r"\D", "", str(t)) for _b, t, _s in (res or []))
    return int(digits) if re.fullmatch(r"\d{1,2}", digits or "") else None


def _is_form(w: Words) -> bool:
    t = w.text()
    return bool(_HEADER.search(t) and (_SECTION_A.search(t) or _SECTION_B.search(t)))


def _born_digital(page) -> bool:
    """A text layer and no image covering much of the page (a searchable scan is an image plus OCR text)."""
    area = abs(page.rect.width * page.rect.height) or 1.0
    try:
        for info in page.get_image_info():
            x0, y0, x1, y1 = info.get("bbox", (0, 0, 0, 0))
            if abs((x1 - x0) * (y1 - y0)) > area * 0.4:
                return False
    except Exception:
        return False
    return True


def classify(pdf_path: str, ocr=None, expect: tuple | None = None) -> Verdict:
    """The kind of the cover in a PDF. expect=(reference, revision): the form page whose header names that reference
    and revision (a package may hold an older cover first); a header that names another one is skipped."""
    import os
    import tempfile
    import pymupdf
    cues = Cues()
    with tempfile.TemporaryDirectory(prefix="zevbot-cover-") as tmp:
        try:
            doc = pymupdf.open(pdf_path)
        except Exception:
            return Verdict(UNSURE, False, [], cues, "unreadable")
        try:
            cues.pages = doc.page_count
            mismatch = False
            for i in range(min(doc.page_count, MAX_SCAN_PAGES)):
                page = doc[i]
                quick = page_words(page)
                if quick.source == "text" and not _is_form(quick):
                    continue                          # a text page that is not the form: no OCR needed
                path = os.path.join(tmp, f"p{i}.png")
                _render(page, path)
                w = quick if quick.source == "text" else page_words(page, path, ocr)
                if not _is_form(w):
                    continue
                refs, rev = header(w, page.rect.height * DPI / 72.0, page, ocr)
                if expect and ((refs and expect[0] not in refs) or (rev is not None and expect[1] is not None and rev != expect[1])):
                    mismatch = True                   # an older cover or another document: try the next form page
                    continue
                cues.header_refs, cues.header_rev = refs, rev
                return _analyze(doc, i, w, path, tmp, ocr, cues)
            return Verdict(UNSURE, cues.pages > 2, [], cues, "header names another reference or revision" if mismatch
                           else "no form page")
        finally:
            doc.close()


def _analyze(doc, i: int, w: Words, img_path: str, tmp: str, ocr, cues: Cues) -> Verdict:
    import os
    from PIL import Image
    cues.form_page, cues.text_layer = i, w.source == "text"
    cues.born_digital = cues.text_layer and _born_digital(doc[i])
    img = Image.open(img_path).convert("RGB")
    H, W = img.height, img.width
    sec_a = w.find(_SECTION_A)
    stamp_words = [x for x in w.items if w.source == "ocr" and x[0] > W * 0.35 and _STAMP_WORD.search(x[4])
                   and "BY" not in x[4]]
    box, b_img, b_words, pages = _comment_box(w, W), img, w, [i]
    if box is None and _PAGE_1_OF_2.search(w.text()) and i + 1 < doc.page_count:
        p2 = os.path.join(tmp, "b.png")
        _render(doc[i + 1], p2)
        nxt = page_words(doc[i + 1], p2, ocr)
        if nxt.find(_SECTION_B) or nxt.find(_APPROVAL):  # the second page must be the form's (not a drawing)
            b_img, b_words = Image.open(p2).convert("RGB"), nxt
            box, pages, cues.two_page = _comment_box(nxt, b_img.width), [i, i + 1], True
            stamp_words += [x for x in nxt.items if nxt.source == "ocr" and _STAMP_WORD.search(x[4])
                            and "BY" not in x[4]]
    cues.received_word = bool(stamp_words)
    if box is not None:
        cues.anchors = True
        cues.comment_ink = _counts(b_img, box, _ink)
        appr, notes = b_words.find(_APPROVAL), b_words.find(_NOTES)
        if appr and notes and notes[1] > appr[3]:
            cues.approval_ink = _peak(b_img, (appr[0] - 4, appr[3], b_img.width * 0.98, notes[1] - 2), _pen, 24)
    # the consultant's stamp: red in the right part of the contractor block ("Received by the Engineer") down to the
    # "Received by the Contractor" box, and in Section B on a second page; never the header, logos or the footer
    top = max(sec_a[3] if sec_a else 0, H * 0.3)
    cues.red_ink = _peak(img, (W * 0.35, top, W, H * 0.88), _red)
    if b_img is not img:
        sb, nb = b_words.find(_SECTION_B), b_words.find(_NOTES)
        bottom = min(nb[3] + 90, b_img.height * 0.88) if nb else b_img.height * 0.88
        cues.red_ink = max(cues.red_ink, _peak(b_img, (0, sb[1] if sb else b_img.height * 0.2, b_img.width, bottom),
                                               _red))
    # our stamp: blue in the contractor's signature cell only (not a supplier stamp, not a logo)
    sign = w.find(_CONTRACTOR_SIGN)
    if sign is not None:
        cues.our_stamp = _peak(img, (0, sign[1] - 25, W * 0.62, sign[1] + 110), _blue)
    else:
        cues.our_stamp = -1.0
    full = cues.pages > len(pages) + 1
    return _decide(cues, full, pages)


def _pen(r, g, b):              # a pen tick: blue or red ink (printed boxes are grey / black)
    return _blue(r, g, b) or _red(r, g, b)


# thresholds from the hand-labelled study set (docs/COVER_SHEETS.md), now profile data (coversheet.*): the consultant's stamp is a dense red spot (83+ on
# nearly every commented copy, 0 on every fresh one); our stamp's densest blue spot is 213+ when present, 0 on clean
# copies; comment-area ink stays under 15 on fresh copies; a pen tick in the Approval Status boxes is coloured
RED_STAMP = P.get_float("coversheet.red_stamp")
COMMENT_INK = P.get_float("coversheet.comment_ink")
TICK_INK = P.get_float("coversheet.tick_ink")
OUR_STAMP = P.get_float("coversheet.our_stamp")
CLEAN_BLUE_MAX = P.get_float("coversheet.clean_blue_max")
_CONSULTANT = P.get_str("project.consultant_name")   # named in the reasons


def _decide(c: Cues, full: bool, form_pages: list) -> Verdict:
    section_b_ink = c.anchors and (c.comment_ink >= COMMENT_INK or c.approval_ink >= TICK_INK)
    if c.received_word:
        return Verdict(COMMENTED, full, form_pages, c, f"{_CONSULTANT} stamp word")
    if c.red_ink >= RED_STAMP:
        if section_b_ink:
            return Verdict(COMMENTED, full, form_pages, c, f"{_CONSULTANT} stamp + Section B filled")
        return Verdict(UNSURE, full, form_pages, c, "red mark without Section B ink")
    if section_b_ink:
        return Verdict(UNSURE, full, form_pages, c, "Section B ink without the stamp")
    if c.red_ink > 0:
        return Verdict(UNSURE, full, form_pages, c, "faint red ink")
    if not c.anchors:
        return Verdict(UNSURE, full, form_pages, c, "Section B not located")
    if c.our_stamp >= OUR_STAMP:
        return Verdict(FRESH_SIGNED, full, form_pages, c, "our stamp, nothing from the consultant")
    if c.born_digital and 0 <= c.our_stamp < CLEAN_BLUE_MAX:
        return Verdict(FRESH_CLEAN, full, form_pages, c, "born-digital form, no stamp, no comments")
    return Verdict(UNSURE, full, form_pages, c, "no stamp and not a born-digital form")
