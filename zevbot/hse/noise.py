"""The HSE noise monitoring report, day and night (port of the legacy bot's hse/noise.py, noise_fast.py, imgtools.py, docfill.py).

Rules kept from the legacy bot (docs/HSE_NOISE.md):
  * a photo's time is ONLY the time burned into the photo (read by OCR, parse_stamp); never the message time, the file
    time or a guess. A photo with no readable time is not used and is counted in the caption;
  * day 06:00-18:00 (slots 06..12, 14, 15, 16 and the 17:00 cell), night 18:00-06:00 (slots 18..23, 00, 02, 03, 04
    and the 05:00 cell; no 01-02 slot); one photo per hour slot, the earliest; a photo in an hour with no slot is
    listed, never moved to another slot;
  * the full photo, stretched to the slot (photo_mode=match); an empty slot stays EMPTY (a blank, never the
    template's sample photo, never another hour's photo) and is listed;
  * no report for a Sunday night (and a Sunday has no report number at all);
  * numbering continues from the last real report: config hse.noise.next_number, one per Mon-Sat day; no default.
  * "Has the noise level exceeded the permissible limit?" is never fixed text: Yes when any reading is over its
    slot's limit, No only when every placed reading was read and is under it, otherwise left blank for the signer
    (exceeded());
  * nobody signs: every picture in the signature table (the template carries scans of old signed blocks) is removed,
    names stay as printed, the dates become the report's date.
Pure functions and the .docx fill; the bot wiring is zevbot/hse/noise_desk.py."""
from __future__ import annotations

import datetime as _dt
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from zevbot import profile as P
from zevbot.messages import msg

DAY, NIGHT = "day", "night"
# the owner's report form: slot hours, template and file names per kind (profile: hse.noise.kinds)
KIND = {k: {**v, "slots": tuple(v["slots"])} for k, v in P.get_map("hse.noise.kinds").items()}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def window(kind: str, d: _dt.date) -> tuple[_dt.datetime, _dt.datetime]:
    """[start, end) of the report covering date d: day d 06-18; night d 18:00 to d+1 06:00."""
    start = _dt.datetime.combine(d, _dt.time(KIND[kind]["start"]))
    return start, start + _dt.timedelta(hours=12)


def hours_of(kind: str) -> tuple[int, ...]:
    return tuple(KIND[kind]["slots"]) + (KIND[kind]["extra"],)


def slot_label(h: int) -> str:
    return f"{h:02d}:00-{(h + 1) % 24:02d}:00"


# ---------------------------------------------------------------- the burned-in time
_MONS = tuple(m.lower() for m in MONTHS)
_STAMP = re.compile(r"(?P<wd>mon|tues|wednes|thurs|fri|satur|sun)day(?P<a>\d{1,2})?(?P<mon>[a-z]{3,9})(?P<b>\d{1,2})?"
                    r"(?P<y>20\d\d)(?:at)?(?P<h>\d{1,2}):(?P<mi>\d{2})(?P<ap>am|pm)", re.I)


def parse_stamp(text: str) -> _dt.datetime | None:
    """The time burned into a meter photo: 'Wednesday, September 30, 2026 at 6:49 PM' or 'Wednesday, 30 September 2026
    9:48 AM'. OCR drops spaces and commas and reads the O of October / November as a zero ('0ctober'), handled here.
    None when the text is not a full date and time (never a partial guess)."""
    t = re.sub(r"[^A-Za-z0-9:]", "", str(text or ""))
    t = re.sub(r"(?<=[A-Za-z])0(?=[A-Za-z])", "o", t)           # n0vember, m0nday, Wednesday0ctober
    t = re.sub(r"0(?=ctober|vember)", "O", t, flags=re.I)       # 300ctober (day 30 + 0ctober), 0vember
    m = _STAMP.search(t)
    if not m:
        return None
    mon_txt = m.group("mon").lower()
    mon = next((i + 1 for i, n in enumerate(_MONS) if n.startswith(mon_txt[:3])), None)
    day = m.group("a") or m.group("b")
    if not mon or not day or (m.group("a") and m.group("b")):
        return None                              # two day numbers: the reading is broken, never pick one
    hour, minute = int(m.group("h")), int(m.group("mi"))
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if m.group("ap").lower() == "pm" else 0)
    try:
        out = _dt.datetime(int(m.group("y")), mon, int(day), hour, minute)
    except ValueError:
        return None
    wd = ("mon", "tues", "wednes", "thurs", "fri", "satur", "sun").index(m.group("wd").lower())
    return out if out.weekday() == wd else None        # the weekday on the photo must match its date


# ---------------------------------------------------------------- slot assignment
@dataclass
class Photo:
    path: str
    stamp: _dt.datetime | None          # from the burned-in time ONLY
    meter: float | None = None          # the dB reading read off the meter (OCR), None when unread


@dataclass
class Plan:
    kind: str
    date: _dt.date
    filled: dict = field(default_factory=dict)       # hour -> Photo
    empty: list = field(default_factory=list)        # hours with no photo (template order)
    no_slot: list = field(default_factory=list)      # photos inside the window in an hour with no slot
    extra: list = field(default_factory=list)        # a second photo for an hour already filled
    unreadable: int = 0                              # photos with no readable burned-in time
    outside: int = 0                                 # photos timed outside this report's window


def plan(kind: str, d: _dt.date, photos: list[Photo]) -> Plan:
    """Place photos in hour slots by their burned-in time. Never moves a photo to another hour, never invents one."""
    lo, hi = window(kind, d)
    p = Plan(kind, d)
    slots = set(hours_of(kind))
    for ph in sorted(photos, key=lambda x: (x.stamp is None, x.stamp or _dt.datetime.min, x.path)):
        if ph.stamp is None:
            p.unreadable += 1
            continue
        if not lo <= ph.stamp < hi:
            p.outside += 1
            continue
        h = ph.stamp.hour
        if h not in slots:
            p.no_slot.append(ph)
        elif h in p.filled:
            p.extra.append(ph)
        else:
            p.filled[h] = ph
    p.empty = [h for h in hours_of(kind) if h not in p.filled]
    return p


# ---------------------------------------------------------------- "has the noise level exceeded the limit?"
# The form's SOP table: Day 7 a.m. - 8 p.m., Night 8 p.m. - 7 a.m. A slot's limit follows the hour it starts.
SOP_DAY_HOURS = range(*P.get_list("hse.noise.sop_day_hours"))


@dataclass(frozen=True)
class Exceeded:
    answer: str | None                  # "Yes" / "No" / None (left blank: confirm before signing)
    over: tuple = ()                    # ((label, reading, limit), ...) readings over their hour's limit
    unread: tuple = ()                  # labels whose reading could not be read
    limits_missing: bool = False
    read: int = 0                       # how many readings the answer rests on
    top: float | None = None            # the highest reading (for a No)


def _num(v):
    import math
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _limit(v):
    n = _num(v)
    return n if n is not None and n > 0 else None


def slot_limit(h: int, limit_day, limit_night):
    return _limit(limit_day) if h in SOP_DAY_HOURS else _limit(limit_night)


def exceeded(p: Plan, limit_day, limit_night) -> Exceeded:
    """Yes: any reading of this report's window over its hour's limit (a fact, whatever else is unread), placed or not:
    a second photo for an hour and a photo in an hour with no slot count too. No: every one of those readings was read,
    none is over, and both limits are configured. Otherwise None: the form's answer is left blank. Never No by
    default. over / unread entries: (label, reading, limit) / label, label = the slot or the photo's time."""
    over, unread, read = [], [], 0
    missing = _limit(limit_day) is None or _limit(limit_night) is None    # both or neither: a half-set config
    shown = [(slot_label(h), p.filled[h]) for h in hours_of(p.kind) if h in p.filled]
    shown += [(msg("noise.caption.outside_slot_label", time=f"{ph.stamp:%H:%M}"), ph) for ph in p.extra + p.no_slot]
    for label, ph in shown:
        lim = slot_limit(ph.stamp.hour, limit_day, limit_night)
        v = _num(ph.meter)
        if v is None:
            unread.append(label)
            continue
        read += 1
        if lim is not None and v > lim:
            over.append((label, v, lim))
    if over:
        return Exceeded("Yes", tuple(over), tuple(unread), missing, read)
    if unread or missing or not p.filled:
        return Exceeded(None, (), tuple(unread), missing, read)
    return Exceeded("No", read=read, top=max(_num(ph.meter) for _, ph in shown))


def caption(p: Plan, number: int | None = None, exc: Exceeded | None = None) -> str:
    span = (f"{p.date.day} {MONTHS[p.date.month - 1][:3]}" if p.kind == DAY else
            f"{p.date.day}-{(p.date + _dt.timedelta(days=1)).day} {MONTHS[(p.date + _dt.timedelta(days=1)).month - 1][:3]}")
    out = msg("noise.caption.head", kind=msg(f"noise.kind_title.{p.kind}"), span=span,
              number=msg("noise.caption.number", number=number) if number else "")
    if p.empty:
        out += " " + msg("noise.caption.empty", slots=", ".join(slot_label(h) for h in p.empty))
    notes = []
    if p.no_slot:
        notes.append(msg("noise.caption.no_slot", count=len(p.no_slot),
                         times=", ".join(sorted({f"{x.stamp:%H:%M}" for x in p.no_slot}))))
    if p.extra:
        notes.append(msg("noise.caption.extra", count=len(p.extra)))
    if p.unreadable:
        notes.append(msg("noise.caption.unreadable", count=p.unreadable))
    if p.outside:
        notes.append(msg("noise.caption.outside", count=p.outside))
    if notes:
        out += " " + msg("noise.caption.not_used", notes="; ".join(notes))
    if exc is not None:
        if exc.answer == "Yes":
            out += " " + msg("noise.caption.yes", items=", ".join(
                msg("noise.caption.over_item", label=lb, value=v, limit=lim) for lb, v, lim in exc.over))
            if exc.unread:
                out += " " + msg("noise.caption.unread", labels=", ".join(exc.unread))
            if exc.limits_missing:
                out += " " + msg("noise.caption.limit_missing")
        elif exc.answer == "No":
            out += " " + msg("noise.caption.no", count=exc.read, top=exc.top)
        else:
            why = ([msg("noise.caption.why_limits")] if exc.limits_missing else []) + \
                ([msg("noise.caption.why_unread", labels=", ".join(exc.unread))] if exc.unread else [])
            out += " " + msg("noise.caption.blank", why=f" ({'; '.join(why)})" if why else "")
    return out


# ---------------------------------------------------------------- numbering
def workdays(a: _dt.date, b: _dt.date) -> int:
    """Mon-Sat days in (a, b] (legacy bot, verified on 200+ real reports: one number per Mon-Sat day)."""
    return sum(1 for i in range(1, (b - a).days + 1) if (a + _dt.timedelta(days=i)).weekday() != 6)


class NumberError(ValueError):
    pass


def report_number(kind: str, d: _dt.date, book: dict, next_number) -> int:
    """The report number for (kind, covered date d). book: {kind: {"YYYY-MM-DD": n}} of reports already numbered.
    The same date keeps its number; the first report takes next_number (config hse.noise.next_number[kind], required);
    later ones count one per Mon-Sat day from the last numbered date. Raises NumberError rather than guess."""
    if d.weekday() == 6:
        raise NumberError("sunday")
    seen = {_dt.date.fromisoformat(k): int(v) for k, v in (book.get(kind) or {}).items()}
    if d in seen:
        return seen[d]
    if not seen:
        if isinstance(next_number, bool) or not isinstance(next_number, int) or next_number < 1:
            raise NumberError("next_number_missing")
        return next_number
    last = max(seen)
    if d < last:
        raise NumberError("before_last")
    return seen[last] + workdays(last, d)


def file_name(kind: str, d: _dt.date, number: int, pattern: str | None = None) -> str:
    fd = d + _dt.timedelta(days=KIND[kind]["file_offset"])        # a night report is filed under its morning
    name = (pattern or KIND[kind]["file"]).format(n=number, date=f"{fd.day:02d} {MONTHS[fd.month - 1]} {fd.year}")
    name = re.sub(r"[^A-Za-z0-9 _.-]", " ", name)
    return re.sub(r" {2,}", " ", name).strip()


# ---------------------------------------------------------------- photos as JPEG
def photo_jpeg(path: str, max_w: int = 1400) -> bytes:
    """The FULL photo (EXIF orientation honoured, only scaled down), as JPEG; the slot stretches it (photo_mode=match)."""
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue()


def blank_jpeg() -> bytes:
    """An empty slot: plain white, no text, no sample photo."""
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (255, 255, 255)).save(b, "JPEG", quality=90)
    return b.getvalue()


# ---------------------------------------------------------------- the .docx
_LABEL = re.compile(r"^\s*(\d{1,2})\s*(AM|PM)\s*to\s*(\d{1,2})\s*(AM|PM)\s*$", re.I)
_LONG_DATE = re.compile(r"\d{1,2}-[A-Za-z]+-\d{4}")
_EXCEEDED = P.get_str("hse.noise.exceeded_rx")     # group 1: the form's own answer token
_SLASH_DATE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")
_VML = "urn:schemas-microsoft-com:vml"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class TemplateError(ValueError):
    pass


def _hour_of(label: str) -> int | None:
    m = _LABEL.match(label or "")
    if not m:
        return None
    h = int(m.group(1)) % 12 + (12 if m.group(2).upper() == "PM" else 0)
    return h


def _cells(row):
    seen = set()
    for ci, c in enumerate(row.cells):
        if c._tc in seen:
            continue
        seen.add(c._tc)
        yield ci, c


def _pictures(cell):
    """[(element holding the image reference, attribute name, rId, width cm, height cm)] in a cell."""
    from docx.oxml.ns import qn
    out = []
    for dr in cell._tc.iter(qn("w:drawing")):
        ext, blip = dr.find(".//" + qn("wp:extent")), dr.find(".//" + qn("a:blip"))
        if blip is not None and ext is not None:
            out.append((blip, qn("r:embed"), blip.get(qn("r:embed")), int(ext.get("cx")) / 360000,
                        int(ext.get("cy")) / 360000, dr))
    for sh in cell._tc.iter("{%s}shape" % _VML):
        im = sh.find("{%s}imagedata" % _VML)
        if im is not None:
            st = sh.get("style") or ""
            w, h = (_vml_cm(st, "width"), _vml_cm(st, "height"))
            out.append((im, qn("r:id"), im.get(qn("r:id")), w, h, sh))
    return out


def _vml_cm(style: str, key: str):
    m = re.search(key + r":([\d.]+)(pt|in|cm)", style or "")
    return float(m.group(1)) * {"pt": 2.54 / 72, "in": 2.54, "cm": 1}[m.group(2)] if m else None


def slots_of(doc) -> dict:
    """hour -> {"cell": slot cell, "pics": [...]} from the template's own labels ('6 PM to 7 PM' above a cell)."""
    found = {}
    for t in doc.tables:
        rows = list(t.rows)
        for ri, row in enumerate(rows[:-1]):
            for ci, cell in _cells(row):
                h = _hour_of(" ".join(cell.text.split()))
                if h is None:
                    continue
                below = rows[ri + 1].cells[ci]
                found[h] = {"cell": below, "pics": _pictures(below)}
    return found


def _drop_crop(el) -> None:
    from docx.oxml.ns import qn
    root = el
    while root is not None and root.tag not in (qn("w:drawing"), "{%s}shape" % _VML):
        root = root.getparent()
    for sr in list((root if root is not None else el).iter(qn("a:srcRect"))):
        sr.getparent().remove(sr)
    for k in ("croptop", "cropbottom", "cropleft", "cropright"):
        if k in el.attrib:
            del el.attrib[k]


def _set_image(doc, pic, data: bytes) -> None:
    rid, _img = doc.part.get_or_add_image(io.BytesIO(data))
    pic[0].set(pic[1], rid)
    _drop_crop(pic[0])


def _insert(cell, data: bytes, w_cm: float, h_cm: float) -> None:
    from docx.shared import Cm
    p = cell.paragraphs[0]
    p.add_run().add_picture(io.BytesIO(data), width=Cm(w_cm), height=Cm(h_cm))


def _remove_run(el) -> None:
    from docx.oxml.ns import qn
    node = el
    while node is not None and node.tag != qn("w:r"):
        node = node.getparent()
    if node is not None and node.getparent() is not None:
        node.getparent().remove(node)


def _sub_across(cell, pattern, repl: str, group: int = 0) -> bool:
    """Regex-replace across the w:t nodes of a cell (runs are split arbitrarily); RTL flags that would reorder a date
    are removed (the legacy bot's docfill.sub_across). group: replace only that group of the match; the new text goes into the
    run where it starts, so it keeps that run's font and weight."""
    from docx.oxml.ns import qn
    for el in list(cell._tc.iter(qn("w:bidi"))) + list(cell._tc.iter(qn("w:rtl"))):
        el.getparent().remove(el)
    ts = list(cell._tc.iter(qn("w:t")))
    full = "".join(t.text or "" for t in ts)
    m = re.search(pattern, full)
    if not m:
        return False
    s, e = m.span(group)
    pos, placed = 0, False
    for t in ts:
        txt = t.text or ""
        a, b = pos, pos + len(txt)
        pos = b
        if b <= s or a >= e:
            continue
        lo, hi = max(s, a) - a, min(e, b) - a
        t.text = txt[:lo] + (repl if not placed else "") + txt[hi:]
        placed = True
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return True


def _set_text(cell, text: str, like=None) -> None:
    """The cell's text, in the cell's own run formatting; an empty cell gets a run formatted like `like` (another
    filled cell: the form's value cells share one font, size and weight; a bare run would take the document default,
    a serif font)."""
    import copy
    from docx.oxml.ns import qn
    ts = [t for t in cell._tc.iter(qn("w:t")) if t.text]
    if ts:
        ts[0].text = text
        for t in ts[1:]:
            t.text = ""
        return
    run = cell.paragraphs[0].add_run(text)
    ref = next((t.getparent() for t in (like._tc.iter(qn("w:t")) if like is not None else []) if t.text), None)
    rpr = ref.find(qn("w:rPr")) if ref is not None else None
    if rpr is not None:
        old = run._r.find(qn("w:rPr"))
        if old is not None:
            run._r.remove(old)
        run._r.insert(0, copy.deepcopy(rpr))


def _body_pictures(doc) -> list:
    """Every picture element in the document body (w:drawing with an image, VML shape with imagedata)."""
    from docx.oxml.ns import qn
    body = doc.element.body
    out = [dr for dr in body.iter(qn("w:drawing")) if dr.find(".//" + qn("a:blip")) is not None]
    out += [sh for sh in body.iter("{%s}shape" % _VML) if sh.find("{%s}imagedata" % _VML) is not None]
    return out


def _limits_pictures(doc) -> list:
    """The 'Allowable Noise Level' table picture (the SOP limits): the picture in the cell below that label."""
    out = []
    for t in doc.tables:
        rows = list(t.rows)
        for ri, row in enumerate(rows[:-1]):
            for ci, cell in _cells(row):
                if P.get_str("hse.noise.allowable_label") in " ".join(cell.text.split()).lower():
                    out += _pictures(rows[ri + 1].cells[ci]) + _pictures(cell)
    return out


def _signature_table(doc):
    for t in doc.tables:
        head = " ".join(" ".join(c.text.split()) for _, c in _cells(t.rows[0])).lower()
        if "signature" in head and "name" in head:
            return t
    return None


def _drop_unused_images(doc) -> None:
    """Image relationships no longer referenced by the body (replaced sample photos, removed signature scans) are
    dropped, so the saved file carries no hidden copy of them."""
    used = set()
    for el in doc.element.iter():
        for k in ("embed", "id", "link"):
            v = el.get("{%s}%s" % (_R, k))
            if v:
                used.add(v)
    for rid, rel in list(doc.part.rels.items()):
        if "image" in rel.reltype and rid not in used:
            doc.part.rels.pop(rid)


def _unique_ids(doc) -> None:
    """Inserted pictures get docPr ids no header / footer logo uses (a duplicate makes Word call the file corrupt)."""
    wp = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
    n = 7000
    for dp in doc.element.iter(wp + "docPr"):
        n += 1
        dp.set("id", str(n))


def _set_exceeded(doc, answer: str | None) -> None:
    """The form's 'Has the noise level exceeded the permissible limit? __ (Yes or No)': Yes / No, or blank."""
    want = answer if answer else "    "            # written into the token's own run (its bold stays)
    for t in doc.tables:
        for row in t.rows:
            for _, cell in _cells(row):
                if P.get_str("hse.noise.exceeded_label") in " ".join(cell.text.split()).lower():
                    full = "".join(t_.text or "" for t_ in cell._tc.iter(
                        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"))
                    if not re.search(_EXCEEDED, full):
                        raise TemplateError("exceeded_line")      # never an answer we could not place
                    _sub_across(cell, _EXCEEDED, want, group=1)
                    return
    raise TemplateError("exceeded_line")


def fill(template: Path, p: Plan, number: int, out_path: Path, answer: str | None = None) -> Path:
    """Fill the template for plan p and save it to out_path. answer: the exceeded-limit answer ("Yes" / "No" / None =
    blank), from exceeded(). Raises TemplateError when the template's slots are not the expected ones (a changed form
    is never filled by guess)."""
    import docx
    doc = docx.Document(str(template))
    slots = slots_of(doc)
    want = set(hours_of(p.kind))
    if set(slots) != want or any(len(slots[h]["pics"]) != 1 for h in KIND[p.kind]["slots"]) \
            or slots[KIND[p.kind]["extra"]]["pics"]:
        raise TemplateError("slots")
    ref = slots[KIND[p.kind]["slots"][-1]]["pics"][0]
    limits = _limits_pictures(doc)
    if len(limits) != 1:
        raise TemplateError("limits_picture")
    # the element objects themselves are held (lxml keeps one proxy per element while it is referenced), never id()s
    keep = [slots[h]["pics"][0][5] for h in KIND[p.kind]["slots"]] + [x[5] for x in limits]
    for el in _body_pictures(doc):                       # a scanned signed block can float anywhere in the body:
        if not any(el is k for k in keep):               # only the slot photos and the limits table stay
            _remove_run(el)
    for h in KIND[p.kind]["slots"]:
        ph = p.filled.get(h)
        _set_image(doc, slots[h]["pics"][0], photo_jpeg(ph.path) if ph else blank_jpeg())
    eh = KIND[p.kind]["extra"]
    if eh in p.filled:                                    # the 05:00 / 17:00 cell is empty in the template
        w = min(ref[3] or 9.0, 9.0)
        h_cm = w * ((ref[4] or 6.75) / (ref[3] or 9.0))
        _insert(slots[eh]["cell"], photo_jpeg(p.filled[eh].path), w, h_cm)
    head = doc.tables[0]
    if not _sub_across(head.rows[0].cells[4], _LONG_DATE.pattern,
                       f"{p.date.day:02d}-{MONTHS[p.date.month - 1]}-{p.date.year}"):
        raise TemplateError("date_cell")
    nmr = next((cells[i + 1] for row in head.rows[:3] for cells in [[c for _, c in _cells(row)]]
                for i, c in enumerate(cells[:-1]) if "NMR" in c.text), None)
    if nmr is None:
        raise TemplateError("number_cell")
    _set_text(nmr, str(number), like=head.rows[0].cells[4])      # the date's font, size and weight
    sig = _signature_table(doc)
    if sig is None:
        raise TemplateError("signature_table")
    for row in sig.rows:                                   # nobody signs: no picture survives in this table
        for _, cell in _cells(row):
            for pic in _pictures(cell):
                _remove_run(pic[5])
            for _ in range(32):                            # every old date in the cell becomes the report date
                if not _sub_across(cell, r"\b\d{1,2}/\d{1,2}/\d{4}\b(?<!" + re.escape(f"{p.date:%d/%m/%Y}") + r")",
                                   f"{p.date:%d/%m/%Y}"):
                    break
    _set_exceeded(doc, answer)
    _unique_ids(doc)
    _drop_unused_images(doc)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    doc.save(str(tmp))
    tmp.replace(out_path)
    return out_path
