"""Plate evidence from every photo of one request (owner, 19 Nov: a plate read clearly from the truck photos is valid
even when the vehicle is not in the registry; the registry is a hint, never a gate).

Pure functions over OCR lines (zevbot/gatepass/ocr.py read_lines): nothing here touches the registry, the disk or the
network. The service gathers the lines of each photo, this module says what the photos agree on.

  truck_reads(photo_id, lines, min_conf)    plate-like numbers on a truck photo, with the emirate named beside them
  card_read(lines, today)                   plate / emirate / expiry / vehicle type of a vehicle registration card
  id_name(lines)                            the driver's name as an Emirates ID / driving licence prints it
  decide(truck, cards, clear_conf, relaxed) -> {state: clear | conflict | unclear | none, plate, source, ...}

A plate is CLEAR only when it is PLATE-SHAPED (an emirate or a code on or next to the number, or a close-up of the
plate) and nothing contradicts it: one number among the strong reads, the registration card (when there is one) naming
the same number, and no difference of emirate or code between the sources. A bare number is clear only when the card
confirms it. Photos never vote: two different numbers, a truck number that differs from the card, or any emirate / code
difference is a CONFLICT (one question, never a guess). Dates, times, phone numbers and the text of a document are not
plates. Anything weaker is UNCLEAR: the register may then suggest, never decide.
"""
from __future__ import annotations

import datetime as _dt
import difflib
import re

from zevbot import region as R
from zevbot.gatepass import ocr
from zevbot.gatepass.resolve import EMIRATES, _EM_KEYS, parse_plate

_AR_DIGITS = ocr._ARABIC_DIGITS
# wrong letters a plate-font OCR really makes; anything else is NOT an emirate (the list is in the region pack)
_MISREADS = R.get_map("emirates.misreads")
MAX_TRUCK_LINES = 8                                   # a photo with more text lines is a document, not a truck
_DATE_RX = re.compile(r"\b\d{1,2}\s*[/.\-:]\s*\d{1,2}\s*[/.\-:]\s*\d{2,4}\b|\b\d{1,2}\s*:\s*\d{2}\b"
                      r"|\b\d{4}\s*[/\-]\s*\d{1,2}\s*[/\-]\s*\d{1,2}\b")
_PHONE_RX = R.rx("phone_rx")
_AR_EMIRATES = R.get_map("emirates.arabic")
_PLATE_NO_LABEL = R.rx("labels.plate_number_rx", re.I)
_PLATE_LABEL = R.rx("labels.plate_any_rx", re.I)       # a card's label may have no word break
_EXP_LABEL = re.compile(r"exp", re.I)
_NOT_REG_EXP = R.rx("labels.not_registration_expiry_rx", re.I)
_TYPE_LABEL = R.rx("labels.vehicle_type_rx", re.I)
_VALUE_RX = re.compile(r"^\W*([A-Za-z]{0,3})[\s\-|/]*([0-9]{3,6})\W*$")
_NAME_LABEL = re.compile(r"^\W*name\W*(.*)$", re.I)
_VTYPE_OK = re.compile(r"^[A-Za-z][A-Za-z /&.\-]{2,23}$")


def _emirate_of(raw: str) -> str:
    """The emirate a short text names: exact names and abbreviations, Arabic names, and the whitelisted misreads."""
    raw = str(raw or "")
    for ar, en in _AR_EMIRATES.items():
        if ar in raw:
            return EMIRATES.get(en, en)
    toks = re.sub(r"[^A-Z0-9 ]", " ", raw.upper()).split()
    joined = " " + " ".join(toks) + " "
    for k in _EM_KEYS:
        if f" {k} " in joined:
            return EMIRATES[k]
    for tok in toks:
        if tok in _MISREADS:
            return _MISREADS[tok]
    return ""


def emirate_in_lines(lines: list[dict], min_conf: float = 0.5) -> str:
    """The one emirate named in short lines (a card's place of issue), '' when none or several."""
    found = set()
    for ln in lines:
        raw = str(ln.get("text") or "")
        if float(ln.get("confidence", 0)) < min_conf or not raw or len(raw) > 24:
            continue
        hit = _emirate_of(raw)
        if hit:
            found.add(hit)
    return next(iter(found)) if len(found) == 1 else ""


def emirate_only(text: str) -> str:
    """The emirate when the text is nothing but an emirate name ('Abu Dhabi', 'ajman', 'عجمان'), else ''. A neighbouring
    line lends its emirate to a plate only in that case; and an emirate name is never a driver."""
    raw = str(text or "")
    em = _emirate_of(raw)
    if not em:
        return ""
    for ar in _AR_EMIRATES:
        raw = raw.replace(ar, " ")
    joined = " " + " ".join(re.sub(r"[^A-Z0-9 ]", " ", raw.upper()).split()) + " "
    for k in _EM_KEYS:
        joined = joined.replace(f" {k} ", " ")
    left = [t for t in joined.split() if t not in _MISREADS]
    return em if not left else ""


_NOT_PLATE_TEXT = re.compile(r"(?i)\bP\.?\s?O\b|\bBOX\b|ص\s*\.?\s*ب")           # a P.O. box on a door is lettering


def _plate_line_ok(t: str) -> bool:
    """A plate line holds only the emirate, a code and the number: no other words (door lettering, a box number)."""
    if _NOT_PLATE_TEXT.search(t):
        return False
    rest = t
    for ar in _AR_EMIRATES:
        rest = rest.replace(ar, " ")
    joined = " " + " ".join(re.sub(r"[^A-Z0-9 ]", " ", rest.upper()).split()) + " "
    for k in _EM_KEYS:
        joined = joined.replace(f" {k} ", " ")
    for tok in joined.split():
        if tok in _MISREADS or tok.isdigit() or (len(tok) <= 2 and tok.isalnum()):
            continue
        if re.fullmatch(r"[A-Z]{1,2}\d{3,6}|\d{3,6}[A-Z]{1,2}", tok):
            continue
        return False
    return True


def _near_emirate(lines: list[dict], i: int) -> str:
    """The emirate named on the line right above / below / beside line i (where a plate prints it), '' when none or two."""
    lb = lines[i].get("box") or [0, 0, 0, 0]
    geo = lb[3] > lb[1]
    found = set()
    for j, ln in enumerate(lines):
        raw = str(ln.get("text") or "")
        if j == i or float(ln.get("confidence", 0)) < 0.5 or not raw or len(raw) > 24 or re.search(r"\d", raw):
            continue                                          # only a line that is just the emirate lends it
        hit = emirate_only(raw)                               # only a line that is NOTHING but the emirate lends it
        if not hit:
            continue
        b = ln.get("box") or [0, 0, 0, 0]
        if geo and b[3] > b[1]:
            h = max(lb[3] - lb[1], b[3] - b[1])
            near = abs(_centre(lb) - _centre(b)) <= 2.2 * h and b[0] <= lb[2] + h and b[2] >= lb[0] - h
        else:
            near = abs(i - j) <= 1
        if near:
            found.add(hit)
    return next(iter(found)) if len(found) == 1 else ""


def truck_reads(photo_id: str, lines: list[dict], min_conf: float, width: int = 0) -> list[dict]:
    """The plate-like numbers on one truck photo: {photo, number, emirate, code, conf, text, shaped}. shaped = it looks
    like a plate (an emirate on or beside it, a code with a number of 4+ digits, or the close-up of a plate); a date, a
    time, a phone number and any text of a document photo never count."""
    if sum(1 for ln in lines if float(ln.get("confidence", 0)) > 0.5) > MAX_TRUCK_LINES:
        return []
    out = []
    for i, ln in enumerate(lines):
        t = str(ln.get("text") or "").translate(_AR_DIGITS).strip()
        conf = float(ln.get("confidence", 0))
        if conf < min_conf or not t or len(t) > 20 or _DATE_RX.search(t) or _PHONE_RX.search(t) or not _plate_line_ok(t):
            continue
        if sum(c.isdigit() for c in t) >= 9:
            continue
        pp = parse_plate(t)
        if pp is None or len(pp.number) < 3:
            continue
        box = ln.get("box") or [0, 0, 0, 0]
        emirate = pp.emirate or _emirate_of(t) or _near_emirate(lines, i)
        closeup = bool(width) and (box[2] - box[0]) >= 0.30 * width
        shaped = bool(emirate) or (bool(pp.code) and len(pp.number) >= 4) or closeup
        out.append({"photo": photo_id, "number": pp.number, "emirate": emirate, "code": pp.code or "", "conf": conf,
                    "text": t, "shaped": shaped, "closeup": closeup})
    return out


def _centre(box) -> float:
    return (box[1] + box[3]) / 2.0


def _row_value(lines: list[dict], i: int) -> dict | None:
    """The value of the label on line i: the line on the same row to its right (a card prints 'Plate No.   B 12345'
    side by side), else the next line."""
    lb = lines[i].get("box") or [0, 0, 0, 0]
    if lb[3] > lb[1]:
        cy, tol = _centre(lb), 0.6 * (lb[3] - lb[1])
        same = [ln for j, ln in enumerate(lines)
                if j != i and ln.get("box") and ln["box"][3] > ln["box"][1] and abs(_centre(ln["box"]) - cy) <= tol
                and ln["box"][0] >= lb[2] - 6]
        if same:
            return min(same, key=lambda ln: ln["box"][0])
    return lines[i + 1] if i + 1 < len(lines) else None


_MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}
_DATE_MON = re.compile(r"(\d{1,2})\s*[-/. ]\s*([A-Za-z]{3})[A-Za-z]*\s*[-/. ]\s*(\d{4}|\d{2})")


def _date(text: str):
    """A card date: 15/06/2030, 2030-06-15 or 15-JUN-30 (some vehicle cards print the month in letters)."""
    d = ocr._card_date(text)
    if d:
        return d
    m = _DATE_MON.search(text)
    if not m or m.group(2).upper() not in _MONTHS:
        return None
    year = int(m.group(3))
    try:
        return _dt.date(year + 2000 if year < 100 else year, _MONTHS[m.group(2).upper()], int(m.group(1)))
    except ValueError:
        return None


def _code_of(letters: str) -> str:
    """'B' -> B; 'BI' -> B (a printed divider read as I or L)."""
    letters = letters.upper()
    if len(letters) == 2 and letters[1] in "IL":
        return letters[0]
    return letters


def card_read(lines: list[dict], today) -> dict:
    """The plate on a vehicle registration card: {number, code, emirate, conf, expired, vehicle_type}, {} without a
    plate. expired is None when the registration expiry cannot be read (then the card alone is not enough)."""
    rows = [{**ln, "text": str(ln.get("text") or "").translate(_AR_DIGITS).strip()} for ln in lines]
    number = code = ""
    conf = 0.0
    for label in (_PLATE_NO_LABEL, _PLATE_LABEL):                 # "plate no" before any other "plate"
        for i, ln in enumerate(rows):
            lab = label.search(ln["text"])
            if not lab:
                continue
            cands = [(ln["text"][lab.end():], float(ln.get("confidence", 0)))]
            nxt = _row_value(rows, i)
            if nxt is not None:
                cands.append((nxt["text"], float(nxt.get("confidence", 0))))
            for text, c in cands:
                m = _VALUE_RX.match(text)
                if m:
                    number, code, conf = m.group(2), _code_of(m.group(1)), c
                    break
            if number:
                break
        if number:
            break
    if not number:
        return {}
    expired = None
    for i, ln in enumerate(rows):
        if _EXP_LABEL.search(ln["text"]) and not _NOT_REG_EXP.search(ln["text"]):
            vals = [ln["text"]] + ([_row_value(rows, i)["text"]] if _row_value(rows, i) else [])
            d = next((x for x in (_date(v) for v in vals) if x), None)
            if d:
                expired = d < today
                break
    vtype = ""
    for i, ln in enumerate(rows):
        if _TYPE_LABEL.search(ln["text"]):
            v = _row_value(rows, i)
            if v and float(v.get("confidence", 0)) >= 0.7 and _VTYPE_OK.match(v["text"]):
                vtype = " ".join(v["text"].upper().split())
            break
    return {"number": number, "code": code, "emirate": emirate_in_lines(rows), "conf": round(conf, 3),
            "expired": expired, "vehicle_type": vtype}


def id_name(lines: list[dict], min_conf: float = 0.8) -> str:
    """The Latin name line of an Emirates ID ('Name: First Middle Last', the spaces often lost between words but the
    capitals kept): the name with the words split again, '' unless at least two words are confidently read."""
    for ln in lines:
        m = _NAME_LABEL.match(str(ln.get("text") or ""))
        if not m or float(ln.get("confidence", 0)) < min_conf:
            continue
        raw = m.group(1).strip()
        if not raw or re.search(r"[^A-Za-z .'\-]", raw):
            continue
        words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw).split()
        if len(words) >= 2 and all(len(w) >= 2 for w in words):
            return " ".join(w.upper() for w in words)
    return ""


def _display(emirate: str, code: str, number: str) -> str:
    return "-".join(x for x in (emirate, code, number) if x)


def _variant_conflict(variants: list[tuple[str, str]]):
    """Two (emirate, code) variants that contradict each other on a value both state, else None."""
    for x in range(len(variants)):
        for y in range(x + 1, len(variants)):
            (e1, c1), (e2, c2) = variants[x], variants[y]
            if (e1 and e2 and e1 != e2) or (c1 and c2 and c1 != c2):
                return variants[x], variants[y]
    return None


def decide(truck: list[dict], cards: list[dict], clear_conf: float = 0.75, relaxed: bool = False,
           card_only_conf: float = 0.85, reject=(), confirmed=()) -> dict:
    """What the photos say the plate is. cards: card_read() results already filtered by confidence and expiry.
    relaxed (the sender asked to read the photos again): a plate-shaped read the engine kept counts as strong (low=True
    when it is below the normal bar). reject: numbers the sender said are wrong, never offered again. confirmed: numbers the sender
    confirmed with a typed YES to the "Confirm the plate" card (a single photo's plate then stands)."""
    floor = 0.55 if relaxed else clear_conf
    rej = set(reject or ())
    truck = [r for r in truck if r["number"] not in rej]
    cards = [c for c in cards if c["number"] not in rej]
    strong = [r for r in truck if r.get("shaped") and r["conf"] >= floor]
    weak = [r for r in truck if r not in strong]
    card = max(cards, key=lambda c: c["conf"]) if cards else None
    best_read = max(truck, key=lambda r: r["conf"]) if truck else None
    out = {"state": "none", "plate": "", "number": "", "source": "", "conflict": None, "kind": "", "low": False,
           "confirm": False, "confirmed": False, "single": False,
           "read": _display(best_read["emirate"], best_read["code"], best_read["number"]) if best_read else ""}

    def clear(number, emirate, code, source, low=False, confirmed=False, single=False):
        out.update(state="clear", plate=_display(emirate, code, number), number=number, source=source, low=low,
                   confirmed=confirmed, single=single)
        return out

    def conflict(a, b, kind):
        out.update(state="conflict", conflict=[a, b], kind=kind)
        return out

    nums = list(dict.fromkeys(r["number"] for r in sorted(strong, key=lambda r: -r["conf"])))
    if card and card["number"] in nums:
        nums = [card["number"]]                               # the card names which of the numbers is the plate
    if len(nums) > 1:                                         # photos never vote between different numbers
        top = [next(r for r in strong if r["number"] == n) for n in nums[:2]]
        return conflict(*[_display(r["emirate"], r["code"], r["number"]) for r in top], "photos")
    if nums:
        n = nums[0]
        reads = [r for r in strong if r["number"] == n]
        top = max(reads, key=lambda r: r["conf"])
        if card and card["number"] != n:
            return conflict(_display(card["emirate"], card["code"], card["number"]),
                            _display(top["emirate"], top["code"], n), "card")
        variants = [(r["emirate"], r["code"]) for r in reads] + ([(card["emirate"], card["code"])] if card else [])
        clash = _variant_conflict(variants)
        if clash:
            (e1, c1), (e2, c2) = clash
            if card and variants[-1] in clash:                 # the card is one side: it is named FIRST ("the mulkiya"
                cv = variants[-1]                              # must give the card's plate), the truck's reading second
                tv = clash[0] if clash[1] == cv else clash[1]
                return conflict(_display(cv[0], cv[1], n), _display(tv[0], tv[1], n), "card")
            return conflict(_display(e1, c1, n), _display(e2, c2, n), "photos")
        emirate = next((e for e, _ in variants if e), "")
        code = next((c for _, c in variants if c), "")
        one = (not card and len({r["photo"] for r in reads}) < 2 and not any(r.get("closeup") for r in reads))
        if one and n in set(confirmed or ()):                  # the sender confirmed it by a typed YES: it stands, flagged
            return clear(n, emirate, code, "truck", confirmed=True, single=True)
        if one and not relaxed:
            # a plate for a vehicle read from ONE photo that is not a close-up (door lettering looks like a plate): it
            # needs a second agreeing source, or one question
            out.update(state="unclear", confirm=True, read=_display(emirate, code, n))
            return out
        return clear(n, emirate, code, "both" if card else "truck",
                     low=bool(relaxed and not card and top["conf"] < clear_conf), single=one)
    if card:
        bare = [w for w in weak if w["number"] == card["number"]]
        if bare:                                              # a bare number the card confirms
            for w in bare:                                    # a faint read that contradicts the card is a question
                if (w["emirate"] and card["emirate"] and w["emirate"] != card["emirate"]) or (
                        w["code"] and card["code"] and w["code"] != card["code"]):
                    return conflict(_display(card["emirate"], card["code"], card["number"]),
                                    _display(w["emirate"], w["code"], w["number"]), "card")
            return clear(card["number"], card["emirate"], card["code"], "both")
        other = [w for w in weak if w["conf"] >= clear_conf and len(w["number"]) >= 4]
        if other:                                             # a decent read that is not the card's number: ask
            return conflict(_display(card["emirate"], card["code"], card["number"]),
                            _display(other[0]["emirate"], other[0]["code"], other[0]["number"]), "card")
        if card.get("expired") is False and card["conf"] >= card_only_conf:   # a card alone: confident, registration valid
            return clear(card["number"], card["emirate"], card["code"], "card")
        out["state"] = "unclear"
        out["read"] = out["read"] or _display(card["emirate"], card["code"], card["number"])
        return out
    out["state"] = "unclear" if truck else "none"
    return out
