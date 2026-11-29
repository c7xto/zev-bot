"""Reading a meter photo (port of the legacy bot's imgtools.ocr_info, local OCR with rapidocr_onnxruntime, no network, no model).

-> Reading(stamp, is_meter, meter): stamp is the time burned into the photo or None. Unlike the legacy bot, there is NO
fallback to the message / file time: a photo whose burned-in time cannot be read is never placed (it would be a
re-dated photo). is_meter: a dB reading is in the photo together with the meter maker's name or a burned-in time,
and it is not the 'allowable limits' table."""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

from zevbot import profile as P
from zevbot.hse.noise import parse_stamp

_ENGINE = None
_LOCK = threading.Lock()
_DB = re.compile(r"\d{2,3}\.\d")
METER_WORDS = P.get_strs("hse.noise.meter_words")      # the meter maker's name and model, as printed (profile)


@dataclass(frozen=True)
class Reading:
    stamp: object            # datetime | None (burned-in time only)
    is_meter: bool
    meter: float | None


def _engine():
    global _ENGINE
    with _LOCK:
        if _ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR
            _ENGINE = RapidOCR()
        return _ENGINE


def _ocr(path: str) -> list[tuple[list, str]]:
    res, _ = _engine()(path)
    return [(box, str(txt)) for box, txt, _score in (res or [])]


def _strip_stamp(path: str):
    """A second, larger look at the top strip where the phone writes its time (legacy: dim stamps)."""
    import tempfile
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    strip = ImageOps.autocontrast(ImageOps.grayscale(im.crop((0, 0, im.width, max(60, int(im.height * .12))))),
                                  cutoff=2)
    strip = strip.resize((strip.width * 2, strip.height * 2))
    with tempfile.TemporaryDirectory(prefix="noise-strip-") as d:
        p = str(Path(d) / "strip.png")
        strip.save(p)
        for _box, txt in _ocr(p):
            s = parse_stamp(txt)
            if s:
                return s
    return None


def read(path: str, ocr=None) -> Reading:
    """ocr: an injectable reader (tests); default the local OCR engine."""
    lines = (ocr or _ocr)(str(path))
    stamp = None
    for _box, txt in lines:
        stamp = parse_stamp(txt)
        if stamp:
            break
    if stamp is None:                                            # a date line and the time line right after it
        for (_b1, a), (_b2, b) in zip(lines, lines[1:]):
            stamp = parse_stamp(f"{a} {b}") if parse_stamp(a) is None else None
            if stamp:
                break
    if stamp is None and ocr is None:
        try:
            stamp = _strip_stamp(str(path))
        except Exception:
            stamp = None
    up = " ".join(t.upper() for _b, t in lines)
    nums = []
    for box, t in lines:
        t = t.strip()
        if _DB.fullmatch(t) and 30 <= float(t) <= 140:
            ys = [p[1] for p in box] if box else [0, 0]
            nums.append((float(t), max(ys) - min(ys)))
    # a dB reading AND (the maker's name or a burned-in time): a delivery note saying "Professional" or a price
    # tag "45.5 AED" is not a meter photo and is left to the normal path
    is_meter = bool(nums) and (any(k in up for k in METER_WORDS) or stamp is not None) \
        and "ALLOWABLE" not in up and "LIMIT" not in up
    meter = max(nums, key=lambda n: n[1])[0] if is_meter and nums else None
    return Reading(stamp, is_meter, meter)
