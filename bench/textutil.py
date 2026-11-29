"""Small text helpers shared by the bench: language detection, masking, normalisation.

No network, no model. Masking is applied to anything that leaves a run (reports, review files,
learned data): long digit runs and phone-like strings become placeholders.
"""
from __future__ import annotations

import re
import unicodedata

_AR = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
_LAT = re.compile(r"[A-Za-z]")
_PHONE = re.compile(r"\+?\d[\d \-().]{7,}\d")
_LONG_DIGITS = re.compile(r"\d{6,}")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_JID = re.compile(r"\b\d{5,}(?::\d+)?@(?:s\.whatsapp\.net|g\.us|lid)\b")
_TASHKEEL = re.compile("[ً-ٰٟـ]")
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def lang_of(text: str | None) -> str:
    """'en', 'ar', 'mixed' or 'none' (no letters). Mixed = both scripts with the minority >= 20%."""
    t = text or ""
    ar, la = len(_AR.findall(t)), len(_LAT.findall(t))
    if not ar and not la:
        return "none"
    if not ar:
        return "en"
    if not la:
        return "ar"
    small = min(ar, la) / (ar + la)
    if small >= 0.2:
        return "mixed"
    return "ar" if ar > la else "en"


def mask(text: str | None) -> str:
    """Mask phone numbers, long digit runs, e-mail addresses and WhatsApp ids."""
    t = text or ""
    t = _JID.sub("<JID>", t)
    t = _EMAIL.sub("<EMAIL>", t)
    t = _PHONE.sub(lambda m: "<PHONE>" if len(re.sub(r"\D", "", m.group(0))) >= 8 else m.group(0), t)
    t = _LONG_DIGITS.sub("<NUM>", t)
    return t


def norm(text: str | None) -> str:
    """Casefold, Arabic digits -> ASCII, no tashkeel, alef/yaa/taa-marbuta folded, single spaces."""
    t = unicodedata.normalize("NFKC", text or "").translate(AR_DIGITS)
    t = _TASHKEEL.sub("", t).casefold()
    t = re.sub("[إأآا]", "ا", t).replace("ى", "ي").replace("ة", "ه")
    return " ".join(t.split())


def tokens(text: str | None) -> list[str]:
    return re.findall(r"[^\W_]+", norm(text), re.U)


def has_phrase(text: str | None, phrase: str) -> bool:
    """Whole-word phrase match on normalised text (works for Arabic and Latin)."""
    p = norm(phrase)
    if not p:
        return False
    return re.search(r"(?<![^\W_])" + re.escape(p) + r"(?![^\W_])", norm(text), re.U) is not None


def lev(a: str, b: str, cap: int = 3) -> int:
    """Levenshtein distance, stops early once every cell exceeds cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def pctl(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100); None for an empty list."""
    if not values:
        return None
    v = sorted(values)
    k = max(0, min(len(v) - 1, int(round(q / 100.0 * len(v) + 0.5)) - 1))
    return v[k]
