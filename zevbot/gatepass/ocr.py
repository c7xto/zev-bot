"""Plate reading from truck photos, in code, before any model sees the request (legacy lessons 2026-10-01).

Interface: read_plates(image_path) -> [{text, confidence, box}], biggest text first (plates are large,
camera stamps small). The engine is the locally installed RapidOCR (rapidocr_onnxruntime); any callable
with the same shape works (tests use a fake): engine(ndarray) -> (result, elapse) or result, where
result = [[box(4 points), text, score], ...].

Preprocessing as in the legacy bot's photos.kind / plate_hint: EXIF orientation honoured, downscaled to 1100 px on
the long side, low-confidence text dropped (default 0.55), Arabic digits mapped to 0-9. Driver-card
photos are recognised from their text (the legacy bot's calibrated keyword rule) so an ID number is never read as a
plate. The photo file is opened read-only and never changed.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from zevbot import region as R

MAX_SIDE = 1100
MIN_CONFIDENCE = 0.55
MAX_PLATES = 4
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
CARD_KW = R.rx("cards.keywords_rx", re.I)
STAMP = re.compile(r"(MON|TUES|WEDNES|THURS|FRI|SATUR|SUN)DAY", re.I)   # camera time stamp on site photos
EID_NO = R.rx("id_number.search_rx")                                    # the national ID number
_KIND_RX = tuple((kind, re.compile(p, re.I)) for kind, p in R.get_list("cards.kinds"))

_engine = []
_lock = threading.Lock()


class OCRUnavailable(RuntimeError):
    """The OCR engine cannot be loaded on this machine."""


def get_engine():
    """The shared RapidOCR engine (loaded once). Raises OCRUnavailable when it cannot be imported."""
    with _lock:
        if not _engine:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _engine.append(RapidOCR())
            except Exception as e:  # import error, missing model, onnxruntime problem
                raise OCRUnavailable(type(e).__name__) from None
        return _engine[0]


def available() -> bool:
    try:
        get_engine()
        return True
    except OCRUnavailable:
        return False


def _load(image_path):
    """Read-only load -> (BGR ndarray downscaled, scale)."""
    import numpy as np
    from PIL import Image, ImageOps
    with Image.open(Path(image_path)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    s = min(1.0, MAX_SIDE / max(im.size))
    if s < 1.0:
        im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    return np.ascontiguousarray(np.asarray(im)[:, :, ::-1]), s


def read_lines(image_path, engine=None) -> list[dict]:
    """Every text line: {text, confidence, box [x0,y0,x1,y1] in original pixels, height}."""
    engine = engine or get_engine()
    arr, s = _load(image_path)
    out = engine(arr)
    result = out[0] if isinstance(out, tuple) else out
    lines = []
    for item in result or []:
        try:
            box, text, conf = item[0], str(item[1]), float(item[2])
            xs, ys = [float(p[0]) / s for p in box], [float(p[1]) / s for p in box]
        except (TypeError, ValueError, IndexError):
            continue
        lines.append({"text": text.strip(), "confidence": round(conf, 3),
                      "box": [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))],
                      "height": round(max(ys) - min(ys), 1)})
    return lines


def looks_like_card(lines: list[dict], faces=None) -> bool:
    """The legacy bot's rule (calibrated on 66 real chat photos): cards read >= 2 ID keywords, or 1 keyword with
    >= 12 lines and no camera stamp; truck photos read few lines and no keyword. Else a badly read card that still
    names a face (a title phrase, or two phrases of one face). faces: card_faces(lines) when already known."""
    txt = [ln["text"] for ln in lines if ln.get("confidence", 0) > 0.5]
    kw = {m.group(0).upper() for t in txt for m in CARD_KW.finditer(t)}
    stamped = any(STAMP.search(t) for t in txt)
    if any(EID_NO.search(t) for t in txt):                 # an Emirates ID number is only ever on a card
        return True
    if len(kw) >= 2 or (len(kw) == 1 and len(txt) >= 12 and not stamped):
        return True
    return not stamped and bool(card_faces(lines) if faces is None else faces)


def card_keywords(lines: list[dict]) -> int:
    return len({m.group(0).upper() for ln in lines if ln.get("confidence", 0) > 0.5
                for m in CARD_KW.finditer(ln["text"])})


def card_kind(lines: list[dict]) -> str | None:
    """'vl' (vehicle licence / mulkiya), 'eid' (Emirates ID) or 'dl' (driving licence) for a card photo."""
    txt = " ".join(ln["text"] for ln in lines if ln.get("confidence", 0) > 0.5)
    for kind, rx in _KIND_RX:
        if rx.search(txt):
            return kind
    return None


# ---- which faces a card photo shows (driving licence / ID card / vehicle licence, front / back)
# face -> (title phrases: one is enough, other phrases: two different ones are needed). A single common word ("give
# way", "employees", "policy no") never makes a face on its own.
_FACE_PHRASES = R.get_map("cards.face_phrases")
_MRZ = R.rx("id_number.mrz_rx")
_FUZZY_MIN = 0.84
_LENIENT = R.get_map("cards.fuzzy_lenient")          # the licence title is often badly read


def _norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", str(text).lower())


def _fuzzy_has(norm_lines: list[str], phrase: str) -> bool:
    """The phrase is in one of the lines, allowing for OCR slips ('Drning Linrase' for 'Driving License')."""
    from difflib import SequenceMatcher
    m = len(phrase)
    thr = _LENIENT.get(phrase, _FUZZY_MIN)
    for t in norm_lines:
        if phrase in t:
            return True
        if len(t) < m - 3:
            continue
        for n in (m - 1, m, m + 1):
            for i in range(0, max(1, len(t) - n + 1)):
                if SequenceMatcher(None, t[i:i + n], phrase).ratio() >= thr:
                    return True
    return False


def card_faces(lines: list[dict]) -> set[str]:
    """The card faces a photo shows, as registry face names ('dl_front', 'eid_back', ...). A photo of two cards (a
    driving licence over an Emirates ID, or both faces of a mulkiya) gives several. A vehicle licence is told from a
    driving licence by its own words (a licence's back says 'Permitted Vehicles' and is no mulkiya). Empty: not a card."""
    got = [ln for ln in lines if ln.get("confidence", 0) > 0.4]
    norm = [n for n in (_norm(ln["text"]) for ln in got) if n]
    raw = [ln["text"] for ln in got]
    out = {f for f, (titles, others) in _FACE_PHRASES.items()
           if any(_fuzzy_has(norm, p) for p in titles) or sum(1 for p in others if _fuzzy_has(norm, p)) >= 2}
    if any(EID_NO.search(t) and len(t.replace(" ", "")) <= 22 for t in raw):    # the number line of the front; the
        out.add("eid_front")                                                    # back's 30-character MRZ holds it too
    if any(_MRZ.search(t.replace(" ", "")) for t in raw):
        out.add("eid_back")
    return out


def card_frame(lines: list[dict], size: tuple[int, int], image_path=None) -> tuple[int, int, int, int] | None:
    """A frame round the card(s) of a card photo (original pixels): the empty table round it is cut away, never any of
    the card. With the photo, the card itself is found (OpenCV GrabCut, seeded by where the card's text sits) and the
    frame is that card plus the text plus a small margin; without OpenCV (or when it finds nothing sensible) a generous
    frame round the text is used. None when the text is too little or the frame would be nearly the whole photo."""
    w, h = size
    boxes = [ln["box"] for ln in lines if ln.get("confidence", 0) > 0.5 and ln.get("box") and ln["box"][2] > ln["box"][0]]
    if len(boxes) < 4 or w <= 0 or h <= 0:
        return None
    text = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    card = _grabcut_card(image_path, text) if image_path else None
    if card:
        x0, y0 = min(card[0], text[0]), min(card[1], text[1])
        x1, y1 = max(card[2], text[2]), max(card[3], text[3])
        mx, my = (x1 - x0) * 0.04 + 8, (y1 - y0) * 0.04 + 8
    else:
        x0, y0, x1, y1 = text
        mx, my = (x1 - x0) * 0.3 + w * 0.02, (y1 - y0) * 0.25 + h * 0.02
    f = (max(0, int(x0 - mx)), max(0, int(y0 - my)), min(w, int(x1 + mx)), min(h, int(y1 + my)))
    if (f[2] - f[0]) * (f[3] - f[1]) > 0.85 * w * h:
        return None
    return f


def _grabcut_card(image_path, text: tuple) -> tuple[int, int, int, int] | None:
    """The bounding box of the card(s) round the text, in original pixels, or None. OpenCV comes with the OCR engine;
    without it this is skipped."""
    try:
        import cv2
        import numpy as np
        from PIL import Image, ImageOps
        with Image.open(Path(image_path)) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
        sc = min(1.0, 560 / max(im.size))
        a = np.ascontiguousarray(np.asarray(im.resize((max(1, round(im.width * sc)), max(1, round(im.height * sc)))))[:, :, ::-1])
        hh, ww = a.shape[:2]
        x0, y0, x1, y1 = (int(v * sc) for v in text)
        tw, th = max(1, x1 - x0), max(1, y1 - y0)
        rx0, ry0 = max(1, int(x0 - 0.75 * tw)), max(1, int(y0 - 0.8 * th))
        rx1, ry1 = min(ww - 2, int(x1 + 0.75 * tw)), min(hh - 2, int(y1 + 0.8 * th))
        if rx1 - rx0 < 20 or ry1 - ry0 < 20:
            return None
        mask = np.zeros((hh, ww), np.uint8)
        cv2.grabCut(a, mask, (rx0, ry0, rx1 - rx0, ry1 - ry0), np.zeros((1, 65)), np.zeros((1, 65)), 4,
                    cv2.GC_INIT_WITH_RECT)
        m = cv2.morphologyEx(((mask == 1) | (mask == 3)).astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        n, _, st, _ = cv2.connectedComponentsWithStats(m)
        keep = [i for i in range(1, n) if st[i, 4] > 0.02 * ww * hh and not (
            st[i, 0] > x1 or st[i, 0] + st[i, 2] < x0 or st[i, 1] > y1 or st[i, 1] + st[i, 3] < y0)]   # touches the text
        if not keep:
            return None
        bx0, by0 = min(st[i, 0] for i in keep), min(st[i, 1] for i in keep)
        bx1, by1 = max(st[i, 0] + st[i, 2] for i in keep), max(st[i, 1] + st[i, 3] for i in keep)
        return tuple(int(v / sc) for v in (bx0, by0, bx1, by1))
    except Exception:                       # no OpenCV, an unreadable photo: the text frame is used
        return None


def read_lines_rotated(image_path, engine=None, angle: int = 90) -> list[dict]:
    """Like read_lines on the photo turned by angle degrees (a card snapped sideways). Boxes are in the turned
    image's pixels (only text and confidence are used by the callers)."""
    import numpy as np
    engine = engine or get_engine()
    arr, s = _load(image_path)
    arr = np.ascontiguousarray(np.rot90(arr, k=angle // 90))
    out = engine(arr)
    result = out[0] if isinstance(out, tuple) else out
    lines = []
    for item in result or []:
        try:
            lines.append({"text": str(item[1]).strip(), "confidence": round(float(item[2]), 3), "box": [0, 0, 0, 0],
                          "height": 0.0})
        except (TypeError, ValueError, IndexError):
            continue
    return lines


def image_size(image_path) -> tuple[int, int]:
    from PIL import Image, ImageOps
    with Image.open(Path(image_path)) as im:
        im = ImageOps.exif_transpose(im)
        return im.width, im.height


def is_plate_closeup(plates: list[dict], width: int, share: float = 0.30) -> bool:
    """A photo of the number plate itself (the plate text spans a large part of the width): for reading the
    plate only, never a truck / load photo on the pass."""
    if not plates or width <= 0:
        return False
    return max((p["box"][2] - p["box"][0]) for p in plates) >= share * width


def plates_from_lines(lines: list[dict], min_confidence: float = MIN_CONFIDENCE) -> list[dict]:
    """Plate-like lines (a 3-6 digit number, short text) above the confidence floor, biggest first."""
    from zevbot.gatepass.resolve import parse_plate
    out = []
    for ln in sorted(lines, key=lambda x: -x.get("height", 0)):
        t = ln["text"].translate(_ARABIC_DIGITS).strip()
        if ln["confidence"] < min_confidence or not t or len(t) > 20:
            continue
        if parse_plate(t) is None:
            continue
        out.append({"text": t, "confidence": ln["confidence"], "box": ln["box"]})
    return out[:MAX_PLATES]


def read_plates(image_path, engine=None, min_confidence: float = MIN_CONFIDENCE) -> list[dict]:
    """[{text, confidence, box}] for the plate-like text on one truck photo; [] for a card photo."""
    lines = read_lines(image_path, engine)
    if looks_like_card(lines):
        return []
    return plates_from_lines(lines, min_confidence)


# ---- the plate on a vehicle registration card (mulkiya) ---------------------------------------------------------
_PLATE_LABEL = R.rx("labels.plate_rx", re.I)
_EXP_LABEL = R.rx("labels.expiry_rx", re.I)
_INS_LABEL = R.rx("labels.insurance_rx", re.I)
_DATE_RX = re.compile(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})|(\d{4})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{1,2})")
_NUM_IN = re.compile(r"(?<!\d)(\d{3,6})(?!\d)")
_BARE_NUMBER = re.compile(r"^\W*(?:[A-Z]{1,3}\s*)?\d{3,6}\W*$", re.I)       # a value line, not a label line
_REG_LABEL = R.rx("labels.registration_rx", re.I)
_POLICY = R.rx("labels.policy_rx", re.I)
_BARE_DATE = re.compile(r"^[\d\s/.\-]{8,12}$")


def _card_date(text: str):
    import datetime as dt
    m = _DATE_RX.search(text)
    if not m:
        return None
    try:
        if m.group(1):
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        return dt.date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None


def plate_from_card(lines: list[dict], today, min_confidence: float = 0.85) -> dict:
    """Read the plate (emirate + number) and the expiry from a vehicle registration card's OCR lines.
    -> {plate: 'SHARJAH 55158', expiry: date, confidence} or {reason: why not}. Never guesses:
      * only lines read at >= min_confidence count; the plate value must sit on / right after a 'plate' label;
      * exactly one emirate must be named on the card (place of issue), else the plate has no emirate and the
        caller's registry check will not accept it;
      * the registration expiry (not the insurance one) must be readable and not in the past: an old card carries
        a previous plate."""
    from zevbot.gatepass.resolve import EMIRATES, _EM_KEYS
    allr = [(ln["text"].translate(_ARABIC_DIGITS).strip(), float(ln.get("confidence", 0))) for ln in lines]
    allr = [(t, c) for t, c in allr if t]
    # indices stay those of the card: a low-confidence line is never skipped over to reach its neighbour
    def ok(j):
        return 0 <= j < len(allr) and allr[j][1] >= min_confidence
    if not any(ok(j) for j in range(len(allr))):
        return {"reason": "low_confidence"}
    number, conf = None, 1.0
    for i, (t, c) in enumerate(allr):
        if not ok(i) or not _PLATE_LABEL.search(t):
            continue
        m = _NUM_IN.search(_PLATE_LABEL.split(t)[-1])
        if m:
            number, conf = m.group(1), c
        elif ok(i + 1) and _BARE_NUMBER.match(allr[i + 1][0]):
            number, conf = _NUM_IN.search(allr[i + 1][0]).group(1), min(c, allr[i + 1][1])
        if number:
            break
    if number is None:
        return {"reason": "no_plate"}
    found = set()
    for j, (t, _) in enumerate(allr):
        if not ok(j):
            continue
        up = " " + re.sub(r"[^A-Z ]", " ", t.upper()) + " "
        for k in _EM_KEYS:
            if f" {k} " in up:
                found.add(EMIRATES[k])
                break
    emirate = next(iter(found)) if len(found) == 1 else ""
    expiry = None
    for i, (t, c) in enumerate(allr):
        if _EXP_LABEL.search(t) and not _INS_LABEL.search(t) and not ok(i):
            return {"reason": "no_expiry"}                  # the registration expiry line is there but unreadable
        if not ok(i) or not _EXP_LABEL.search(t) or _INS_LABEL.search(t):
            continue
        back = []
        for k in range(i - 1, max(i - 4, -1), -1):          # an insurance / policy heading above, with no
            if _REG_LABEL.search(allr[k][0]):               # "Registration" heading in between: its expiry
                break
            back.append(allr[k][0])
        if any(_INS_LABEL.search(x) or _POLICY.search(x) for x in back):
            continue
        d = _card_date(t)
        if d:
            expiry, conf = d, min(conf, c)
        elif ok(i + 1) and _BARE_DATE.match(allr[i + 1][0]):
            d = _card_date(allr[i + 1][0])
            if d:
                expiry, conf = d, min(conf, c, allr[i + 1][1])
        if expiry:
            break
    if expiry is None:
        return {"reason": "no_expiry"}
    if expiry < today:
        return {"reason": "expired_card"}
    return {"plate": f"{emirate} {number}".strip(), "expiry": expiry, "confidence": round(conf, 3)}
