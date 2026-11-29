"""The driver's name from the driver's own cards (owner, 21 Nov: "the one whose name is in the licence is the driver").

The DRIVING LICENCE decides: when a licence name was read, that person is the driver, even when an Emirates ID of
someone else (a helper) was sent too. The Emirates ID name is used only when no licence name was read. The sender is
asked only when two licences show different people (or, with no licence, two IDs do), with the names as choices.

A card gives one or more readings of a name: the vision read (licence / ID name) and the OCR name line. Within one
photo the vision read wins over that photo's own OCR line. Readings are one person when:
  * on DIFFERENT photos: every word matches after reordering (the ID back / MRZ puts the surname first), where a word
    may differ only as an explicit transliteration variant (MOHAMMED / MUHAMMAD, AHMED / AHMAD, YOUSUF / YUSUF ...),
    or the same letters split differently (SAMIULLAH / SAMI ULLAH). Nothing looser: MAHMOUD is not MOHAMMED, HASSAN
    is not HUSSEIN, two brothers who share three of four names are two people;
  * on the SAME photo (the vision read and the OCR line, the licence and the ID side of one picture), or an ID front
    and an ID back on two photos (the back's machine-readable lines cut long names short): also one OCR slip in a
    long word or a missing middle word, never a missing or different first name.
The cleanest reading of a person is used.
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher

# where a reading came from (lower is cleaner); 0-2 are the licence, 3-5 the Emirates ID
VISION_LICENCE_FRONT, VISION_LICENCE, OCR_LICENCE, VISION_ID_FRONT, OCR_ID, VISION_ID_BACK = range(6)
OCR_RANKS = (OCR_LICENCE, OCR_ID)
LICENCE, ID = "licence", "id"
NOTE = {LICENCE: "Please check: driver taken from the licence", ID: "Please check: driver taken from the ID card"}
FROM = {LICENCE: "the licence", ID: "the ID card"}
OTHER_THAN_REGISTER = "Please check: the licence shows a different driver from the register"
MAX_CHOICES = 3

# spellings of ONE name (transliterations of the same Arabic name); anything not listed must match letter for letter
_VARIANT_GROUPS = (
    ("MUHAMMAD", "MOHAMMED", "MOHAMMAD", "MOHAMED", "MOHAMAD", "MUHAMMED", "MUHAMED", "MOHAMMEDH", "MOHD", "MUHAMAD"),
    ("AHMAD", "AHMED"),
    ("YUSUF", "YOUSUF", "YOUSEF", "YOUSSEF", "YUSSUF", "YOSEF"),
    ("ABDUL", "ABDEL", "ABDOUL"),
    ("ABDULLAH", "ABDALLAH", "ABDULLA"),
    ("HUSSAIN", "HUSSEIN", "HUSAIN", "HUSEIN"),
    ("OMAR", "UMAR"),
    ("USMAN", "OSMAN", "OTHMAN", "UTHMAN"),
    ("IBRAHIM", "EBRAHIM", "IBRAHEEM"),
    ("ISMAIL", "ISMAEL", "ESMAIL"),
    ("MUSTAFA", "MOSTAFA", "MUSTAPHA"),
    ("KHALID", "KHALED"),
    ("RASHID", "RASHEED"),
    ("SALIM", "SALEEM"),
    ("NASIR", "NASSER", "NASER"),
    ("SAEED", "SAID"),
    ("YASIR", "YASSER", "YASER"),
    ("JAMAL", "GAMAL"),
    ("MAHMOOD", "MAHMOUD", "MEHMOOD"),
)
_CANON = {v: g[0] for g in _VARIANT_GROUPS for v in g}


def source_of(rank: int) -> str:
    return LICENCE if rank <= OCR_LICENCE else ID


def _tokens(name: str) -> list[str]:
    return [t for t in re.sub(r"[^A-Z ]", " ", str(name or "").upper()).split() if len(t) >= 2]


def canon(word: str) -> str:
    return _CANON.get(word.upper(), word.upper())


def strict_same(a: str, b: str) -> bool:
    """One person on two different photos: the same words in any order (explicit variants only), or the same letters
    with the words split differently ('SAMIULLAH KHAN' / 'SAMI ULLAH KHAN')."""
    ta, tb = _tokens(a), _tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    ca, cb = [canon(t) for t in ta], [canon(t) for t in tb]
    return Counter(ca) == Counter(cb) or "".join(ca) == "".join(cb)


def _word_in(t: str, words: list[str], slip: bool) -> bool:
    c = canon(t)
    return any(canon(w) == c or (slip and len(t) >= 5 and len(w) >= 5 and SequenceMatcher(None, t, w).ratio() >= 0.88)
               for w in words)


def loose_same(a: str, b: str) -> bool:
    """One person read twice on the SAME photo: strict, or every word of the shorter name in the longer one (one OCR
    slip per long word, or one garbled word of a 4+ word name), at most one middle word missing. The first given name of each must be in
    the other: never a missing or different first name."""
    if strict_same(a, b):
        return True
    ta, tb = _tokens(a), _tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    if not (_word_in(ta[0], tb, True) and _word_in(tb[0], ta, True)):
        return False
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    misses = sum(1 for t in small if not _word_in(t, big, True))
    extra = len(big) - len(small)
    return (misses == 0 and extra <= 1) or (misses == 1 and extra == 0 and len(small) >= 4)


# kept for callers that compare two readings without knowing where they came from: the strict rule
same_person = strict_same


def _clean_key(reading):
    name, rank, order, _ = reading
    return rank, -len(_tokens(name)), order          # cleanest source, fullest name, then the first one seen


def _people(readings: list) -> list:
    """Each person's cleanest reading, cleanest first (readings: (name, rank, order, photo))."""
    parent = list(range(len(readings)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(readings)):
        for j in range(i + 1, len(readings)):
            a, b = readings[i], readings[j]
            same_photo = a[3] is not None and a[3] == b[3]
            if (loose_same if same_photo or _front_and_back(a[1], b[1]) else strict_same)(a[0], b[0]):
                parent[find(i)] = find(j)
    groups: dict[int, list] = {}
    for i, r in enumerate(readings):
        groups.setdefault(find(i), []).append(r)
    return sorted((min(g, key=_clean_key) for g in groups.values()), key=_clean_key)


def _front_and_back(r1: int, r2: int) -> bool:
    """The front and the back of an Emirates ID on two photos: the back's machine-readable lines often cut a long name
    short, so the same-card (loose) rule applies; never between two fronts or two backs (two people's cards)."""
    fronts = (VISION_ID_FRONT, OCR_ID)
    return (r1 == VISION_ID_BACK and r2 in fronts) or (r2 == VISION_ID_BACK and r1 in fronts)


def _vision_wins(rs: list) -> list:
    """Within one photo the vision read of a card wins over that photo's own OCR line for the same card kind."""
    seen = {(r[3], source_of(r[1])) for r in rs if r[1] not in OCR_RANKS and r[3] is not None}
    return [r for r in rs if not (r[1] in OCR_RANKS and (r[3], source_of(r[1])) in seen)]


def pick(readings: list) -> tuple[str, list[str], str]:
    """readings: (name, source rank[, photo id]). -> (driver, [], source) for one person, ('', [names], source) when
    the deciding cards show different people, ('', [], '') when nothing was read. The licence readings decide when
    there are any; the ID readings only without them. A reading without a photo id is its own photo."""
    rs = []
    for i, r in enumerate(readings):
        name, rank = r[0], r[1]
        photo = r[2] if len(r) > 2 else None
        if len(_tokens(name)) >= 2:
            rs.append((name, rank, i, photo))
    rs = _vision_wins(rs)
    lic = [r for r in rs if source_of(r[1]) == LICENCE]
    pool = lic or rs
    if not pool:
        return "", [], ""
    src = LICENCE if lic else ID
    best = _people(pool)
    if len(best) == 1:
        return best[0][0], [], src
    return "", [r[0] for r in best[:MAX_CHOICES]], src


def readings(ocr_name: str, vision: dict | None, ocr_faces=(), photo=None) -> list[tuple]:
    """The name readings of one driver-card photo, each (name, source rank, photo): the vision read's licence / ID
    names, and the OCR name line (a licence's when the photo shows a licence front and no ID front) unless the vision
    read already named that card."""
    out = []
    v = vision or {}
    faces = set(v.get("faces") or []) or set(ocr_faces or ())
    lic = _latin(v.get("licence_name"))
    eid = _latin(v.get("eid_name"))
    if lic:
        out.append((lic, VISION_LICENCE_FRONT if "dl_front" in faces else VISION_LICENCE, photo))
    if eid:
        out.append((eid, VISION_ID_FRONT if "eid_front" in faces else VISION_ID_BACK, photo))
    if ocr_name:
        lic_only = "dl_front" in faces and "eid_front" not in faces
        if not (lic if lic_only else eid):
            out.append((ocr_name.upper(), OCR_LICENCE if lic_only else OCR_ID, photo))
    return out


def _latin(name) -> str:
    words = re.sub(r"[^A-Za-z .'-]", " ", str(name or "")).split()
    return " ".join(words).upper() if len(words) >= 2 else ""


def registered_key(reg, name: str) -> tuple[str, bool]:
    """The register's driver for a card name: (key, ambiguous). Only an exact name / alias, or the same person by the
    strict rule (every word, any order, explicit variants), decides. A name that merely overlaps ('MUHAMMAD ALI' in the
    register, 'MOHAMMED ALI RAZA KHAN' on a licence) never does: that is a new driver, printed as the licence reads.
    ('', True) when several drivers fit, ('', False) for none."""
    from zevbot.gatepass.resolve import norm_name
    card = norm_name(name)
    keys = set()
    for n, ks in reg.by_name.items():
        if n == card or strict_same(n, name):
            keys |= set(ks)
    if len(keys) == 1:
        return next(iter(keys)), False
    return "", bool(keys)
