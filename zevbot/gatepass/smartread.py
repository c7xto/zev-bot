"""The smart read of a gate pass request (design: gatepass-legacy-redesign, section C): ONE read of every photo plus the text
at once, giving ONE strict `Draft` (plate with emirate, vehicle, driver, material and why, what is uncertain, card
expiries). It works like the legacy bot did: the model sees the caption, the voice text and all the photos together and works the
fields out itself; code only NORMALISES and CHECKS, it never vetoes (a plate is parsed by `resolve.parse_plate`, the
registry is a hint, the OCR is a second opinion whose disagreements go to `uncertain`).

MATERIAL RULE (owner, 25 Nov), in this order:
  1. what the person typed or said (caption, text, voice text), or read from a material list photo they sent, wins;
  2. otherwise the photos are CHECKED for a visible load on or in the vehicle: it is named (quantity when countable), basis
     `load_photo`, and `material_guessed_from_photo` goes to `uncertain` (the card says "Please check");
  3. otherwise the pass item is the VEHICLE itself, for any vehicle: '<type> (<make model>): 1', basis
     `vehicle_is_material`, flagged `material_from_vehicle`.
  Never asked first. A material claim the text or list photo does not support (basis "text" with no text, "list_photo" with
  no list photo, or no basis) is re-labelled `load_photo` and flagged: it is a reading of the photos, not of the person.

BRANCH 1: nothing here is wired into service / flow / pilot. No behaviour change in the live flow.

Engines sit behind one interface, `engine.read(paths, text, today) -> Draft dict | None`:
  claude  the primary: zevbot/llm.py JsonCall.images on the owner's subscription (no tools, --restricted, auth check,
          PAID_LATCH, stdin). One retry only when an answer comes back that is not the schema.
  local   rapidocr + plateread / ocr.plate_from_card (+ material.parse_rules for the text), optionally a local vision
          model on the mulkiya behind a flag. Offline fallback: it still drafts, flagged "read offline".

Photos are capped at 12 and downscaled to a 1024 px long side (bench 25 Nov: same accuracy as 1568 px at half the time). Results are cached by the SET of photo shas (plus the
engine and the text, so a changed caption is read again). No personal value is ever logged from here.
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
import threading
import time
from datetime import date
from pathlib import Path

from zevbot import region as R
from zevbot.gatepass import docread, material, plateread, resolve

MAX_PHOTOS = 12
MAX_SIDE = 1024
CACHE_MAX = 100

EMIRATES = (*R.get_strs("emirates.full"), "")
PHOTO_KINDS = ("truck", "load", "plate_closeup", "mulkiya", "emirates_id", "driving_licence", "id_and_licence",
               "material_list", "other")
PLATE_SOURCES = ("truck_photo", "plate_closeup", "mulkiya", "text", "none")
EMIRATE_BASES = ("plate_design", "card_issue_place", "text", "unknown")
DRIVER_SOURCES = ("licence", "emirates_id", "text", "none")
MATERIAL_BASES = ("text", "list_photo", "vehicle_is_material", "load_photo", "none")
EXPIRY_KEYS = ("mulkiya", "licence", "eid")
# `uncertain` holds fixed codes only. The model may use MODEL_CODES (anything else becomes "read_uncertain"); every other
# code is added by the code (never dropped, never from free text).
MODEL_CODES = ("plate_number", "plate_emirate", "plate_code", "driver", "vehicle", "material", "expiry", "photo_unclear")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_WA_FORMAT = re.compile(r"[*_~`<>|\[\]{}\\]")
TOP_KEYS = ("photos", "plate", "vehicle", "driver", "material", "material_basis", "uncertain", "expiry")
PLANT_WORDS = R.rx("words.plant_rx", re.I)

PROMPT = R.fill("""You prepare a construction-site gate pass in <<country>>. You get the request text (may be empty) and ALL the
photos of the request at once, in order (photo 1 first). Work out every field yourself, like a document controller would,
and return ONE JSON object only, no prose.

Keys, all required:
photos: one entry per photo: {"index": n (1-based), "kind": truck | load | plate_closeup | mulkiya | emirates_id |
  driving_licence | id_and_licence | material_list | other, "faces": [dl_front, dl_back, eid_front, eid_back, vl_front,
  vl_back]} (faces = the card faces visible; [] for a vehicle or other photo).
plate: {"emirate": """ + " | ".join(EMIRATES[:-1]) + """ | "", "code": the
  letter(s) or digits before the number ("" if none), "number": digits only ("" if no number is visible anywhere),
  "source": truck_photo | plate_closeup | mulkiya | text | none, "emirate_basis": plate_design | card_issue_place | text |
  unknown}. Use the plate on the vehicle and the <<reg_card>> (vehicle licence) together. When the emirate is not printed
  beside the plate, take it from the plate design/colours, or from the <<reg_card>>'s place of issue.
vehicle: {"type": e.g. Excavator / Tipper truck / Pickup / Flatbed ("" if unknown), "make": "", "model": "",
  "is_plant": true when it is construction plant (excavator, loader, crane, roller, forklift, ...), "on_lowbed": true
  when that plant is carried on a low-bed / trailer / flatbed truck}. Take type, make and model from the <<reg_card>> when
  there is one, else from the photo. PLANT ON A LOW-BED: the plate and the driver are those of the low-bed truck that
  drives out (the driver comes from the driving licence photo); vehicle describes the carried plant.
driver: {"name": the driver's full name as printed on the driving licence, else the <<id_card>>, else the text, in
  capitals, "" if none; "source": licence | emirates_id | text | none}.
material: what leaves the site: [{"item": name, "qty": a number as text or null when unknown, "unit": ""}]. In this
  order: (1) what the request text says, or a handwritten / printed material list PHOTO (kind material_list) gives, wins.
  (2) Otherwise CHECK THE PHOTOS for a visible load or material on or in the vehicle (e.g. steel bars, plywood sheets,
  pipes, sand): name it, give a quantity only if you can count it (else null), and use material_basis load_photo.
  (3) If no material is visible, material is [] (the code then writes the vehicle itself as the item). Never ask. Do not
  invent items that nothing shows.
material_basis: text | list_photo | load_photo | none ("text" only when the request text gave the material, "list_photo"
  only when a photo of kind material_list gave it, "load_photo" for a load you saw on the vehicle).
uncertain: up to 6 codes, ONLY from: plate_number, plate_emirate, plate_code, driver, vehicle, material, expiry,
  photo_unclear. Use one for anything you are not sure of or that two sources disagree on. Copy exactly what you read;
  never guess a digit, write the code here instead. No other words.
expiry: {"mulkiya": "DD/MM/YYYY" or "", "licence": "", "eid": ""} the card expiry dates you can read.""")

RETRY_NOTE = ("\nYour last answer was not valid. Return ONLY one JSON object with exactly the keys: " + ", ".join(TOP_KEYS)
              + ".")


# ---------------------------------------------------------------- validation + normalisation
def _s(v, n=80) -> str | None:
    """A clean one-line string, or None when v is not text."""
    if v is None:
        return ""
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return " ".join(str(v).split())[:n]


def _plain(v, n=80) -> str | None:
    """_s without WhatsApp formatting characters and links: free text from the model never shows up bold or clickable."""
    s = _s(v, 400)
    if s is None:
        return None
    return " ".join(_WA_FORMAT.sub(" ", _URL.sub(" ", s)).split())[:n]


def _all_finite(o) -> bool:
    """False when any number anywhere in the answer is NaN or Infinity (json.loads accepts both)."""
    if isinstance(o, float):
        return math.isfinite(o)
    if isinstance(o, dict):
        return all(_all_finite(x) for x in o.values())
    if isinstance(o, list):
        return all(_all_finite(x) for x in o)
    return True


def _enum(v, allowed) -> str | None:
    s = _s(v)
    if s is None:
        return None
    return s if s in allowed else (s.upper() if s.upper() in allowed else (s.lower() if s.lower() in allowed else None))


def _qty(v) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v) == int(v) else str(v)
    s = _plain(v, 12)
    return s or None


def validate(raw, text: str = "") -> dict | None:
    """The model's answer as a clean Draft dict, or None when it is not the schema (one retry then). Types and enums are
    strict; the CONTENT of a string is cleaned, never trusted (a number that is not digits is emptied and noted). `text`
    is the request text: material is kept only when the text (basis "text") or a material_list photo (basis "list_photo")
    supports it, otherwise it is discarded and the vehicle-as-item rule writes the item."""
    if not isinstance(raw, dict) or any(k not in raw for k in TOP_KEYS) or not _all_finite(raw):
        return None
    uncertain: list[str] = []
    photos = raw["photos"]
    if not isinstance(photos, list):
        return None
    ph = []
    for i, p in enumerate(photos[:MAX_PHOTOS + 4], 1):
        if not isinstance(p, dict):
            return None
        kind = _enum(p.get("kind"), PHOTO_KINDS)
        faces = p.get("faces", [])
        if kind is None or not isinstance(faces, list) or not all(isinstance(f, str) and f in docread.FACES for f in faces):
            return None
        idx = p.get("index", i)
        ph.append({"index": idx if isinstance(idx, int) and not isinstance(idx, bool) else i, "kind": kind,
                   "faces": sorted(set(faces), key=docread.FACES.index) if kind not in ("truck", "load") else []})
    pl = raw["plate"]
    if not isinstance(pl, dict):
        return None
    emirate, code, number = _enum(pl.get("emirate", ""), EMIRATES), _s(pl.get("code", ""), 6), _s(pl.get("number", ""), 12)
    source, basis = _enum(pl.get("source", "none"), PLATE_SOURCES), _enum(pl.get("emirate_basis", "unknown"), EMIRATE_BASES)
    if None in (emirate, code, number, source, basis):
        return None
    plate = normalise_plate(emirate, code, number, uncertain)
    plate.update(source=source, emirate_basis=basis)
    ve = raw["vehicle"]
    if not isinstance(ve, dict) or not isinstance(ve.get("is_plant", False), bool):
        return None
    vt, mk, md = _s(ve.get("type", ""), 40), _s(ve.get("make", ""), 40), _s(ve.get("model", ""), 40)
    if None in (vt, mk, md):
        return None
    if not isinstance(ve.get("on_lowbed", False), bool):
        return None
    vehicle = {"type": vt, "make": mk, "model": md, "is_plant": bool(ve.get("is_plant", False)),
               "on_lowbed": bool(ve.get("on_lowbed", False))}
    if not vehicle["is_plant"] and PLANT_WORDS.search(vt):       # the code agrees with plain words, never vetoes
        vehicle["is_plant"] = True
    dr = raw["driver"]
    if not isinstance(dr, dict):
        return None
    dname, dsrc = _s(dr.get("name", ""), 60), _enum(dr.get("source", "none"), DRIVER_SOURCES)
    if dname is None or dsrc is None:
        return None
    dname = " ".join(re.sub(r"[^A-Za-z .'\-]", " ", dname).split()).upper()
    driver = {"name": dname, "source": dsrc if dname else "none"}
    if vehicle["on_lowbed"] and vehicle["is_plant"]:         # the low-bed driver, from the licence photo
        if not dname:
            uncertain.append("lowbed_driver_unknown")
        elif dsrc != "licence":
            uncertain.append("lowbed_driver_not_from_licence")
    if not isinstance(raw["material"], list):
        return None
    items = []
    for it in raw["material"][:30]:
        if not isinstance(it, dict):
            return None
        name, unit = _plain(it.get("item", ""), 80), _plain(it.get("unit", ""), 12)
        if name is None or unit is None:
            return None
        if name:
            items.append({"item": name, "qty": _qty(it.get("qty")), "unit": unit.lower()})
    mbasis = _enum(raw["material_basis"], MATERIAL_BASES)
    if mbasis is None or not isinstance(raw["uncertain"], list) or not isinstance(raw["expiry"], dict):
        return None
    supported = (mbasis == "text" and bool(str(text or "").strip())) or (
        mbasis == "list_photo" and any(p["kind"] == "material_list" for p in ph))
    if items and mbasis == "vehicle_is_material":     # the code writes the vehicle item itself (finalize)
        items, mbasis = [], "none"
    elif items and not supported:                     # a load seen in the photos, or a claim the text / list does not
        mbasis = "load_photo"                         # back: a reading of the photos, flagged for the requester
        uncertain.append("material_guessed_from_photo")
    model_notes = []
    for u in raw["uncertain"][:6]:
        s = _s(u, 40)
        if not s:
            continue
        code = s.lower().replace(" ", "_")
        model_notes.append(code if code in MODEL_CODES else "read_uncertain")
    uncertain += model_notes                           # code notes first: only the model's own notes are capped
    expiry = {}
    for k in EXPIRY_KEYS:
        v = _s(raw["expiry"].get(k, ""), 12)
        if v is None:
            return None
        expiry[k] = v if docread.parse_date(v) else ""
    return {"photos": ph, "plate": plate, "vehicle": vehicle, "driver": driver, "material": items,
            "material_basis": mbasis if items else "none", "uncertain": list(dict.fromkeys(uncertain)),
            "expiry": expiry, "engine": "", "offline": False}


def normalise_plate(emirate: str, code: str, number: str, uncertain: list | None = None) -> dict:
    """{emirate, code, number, display} through resolve.parse_plate (O/0 slips, emirate names, code letters). A plate
    that parse_plate cannot take (a 1-2 digit number) is kept as read; a number that is not digits is dropped, noted."""
    if uncertain is None:
        uncertain = []
    raw_no = re.sub(r"\s", "", number or "")
    if raw_no and not re.fullmatch(r"[0-9OIoi]{1,6}", raw_no):
        uncertain.append("plate_number_unreadable")
        raw_no = ""
    code = re.sub(r"[^A-Za-z0-9]", "", code or "").upper()[:3]
    p = resolve.parse_plate(f"{emirate} {code} {raw_no}") if raw_no else None
    if p is not None:
        out_em, out_code, out_no = p.emirate or "", p.code or (code if re.fullmatch(r"[A-Z0-9]{1,3}", code or "") else ""), p.number
    else:
        out_em = resolve.EMIRATES.get(emirate, emirate) if emirate else ""
        out_code, out_no = code, raw_no.translate(str.maketrans("OoIi", "0011"))
    disp = "-".join(x for x in (out_em, out_code, out_no) if x) if out_no else ""
    if out_no and not out_em:
        uncertain.append("plate_emirate_unknown")
    return {"emirate": out_em, "code": out_code, "number": out_no, "display": disp}


# ---------------------------------------------------------------- the vehicle-as-item rule and what is still unknown
def vehicle_item(vehicle: dict) -> dict | None:
    """The pass item when no material is given: the vehicle itself, 'Excavator (Hyundai R220LC-7)', qty 1."""
    t = (vehicle.get("type") or "").strip()
    if not t:
        return None
    detail = " ".join(x for x in (vehicle.get("make", ""), vehicle.get("model", "")) if x)
    def word(w):                      # keep model codes (R220LC-7), short capitals (JCB), mixed case (iPad)
        if any(c.isdigit() for c in w) or (len(w) <= 3 and w.isupper()) or (not w.isupper() and any(c.isupper() for c in w[1:])):
            return w
        return w.capitalize()
    t = " ".join(word(w) for w in t.split())
    mk = " ".join(word(w) for w in detail.split())
    return {"item": f"{t} ({mk})" if mk else t, "qty": "1", "unit": ""}


def apply_vehicle_item_rule(d: dict) -> dict:
    """No material from the text, a list photo or a visible load: the item is the vehicle itself, ANY vehicle, '<type>
    (<make model>): 1', flagged `material_from_vehicle` (the card says: correct it if something else is leaving). Any
    material that was read (text, list, load) is kept; a load seen in the photos is flagged `material_guessed_from_photo`.
    Returns a new Draft; nothing is ever asked first."""
    d = {**d, "material": [dict(i) for i in d["material"]]}
    if d["material"] and d["material_basis"] in ("text", "list_photo", "load_photo"):
        return flag(d, "material_guessed_from_photo") if d["material_basis"] == "load_photo" else d
    item = vehicle_item(d["vehicle"])
    if item:
        d["material"], d["material_basis"] = [item], "vehicle_is_material"
        return flag(d, "material_from_vehicle")
    return {**d, "material": [], "material_basis": "none"}


def finalize(d: dict) -> dict:
    """The code rules on a validated Draft: the vehicle-as-item rule (the only place the code writes material)."""
    return apply_vehicle_item_rule(d)


def material_lines(d: dict) -> list[str]:
    """The house-style lines of the Draft's material ('Excavator (Hyundai R220LC-7): 1')."""
    return [material.line(i) for i in d["material"]]


def missing(d: dict) -> list[str]:
    """What is TRULY unknown (ask once, inside the draft card): no material and no vehicle to put as the item, no plate
    number anywhere."""
    out = []
    if not d["material"]:
        out.append("material")
    if not d["plate"]["number"]:
        out.append("plate")
    return out


def flag(d: dict, note: str) -> dict:
    """Add a code note. Never truncates: code notes are not droppable (only the model's own notes are capped, in validate)."""
    return {**d, "uncertain": list(dict.fromkeys([*d["uncertain"], note]))}


# ---------------------------------------------------------------- photos
def sha_of(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def select_photos(paths, limit: int | None = MAX_PHOTOS) -> tuple[list, list[str]]:
    """(at most `limit` distinct readable paths in order, shas); limit None = every distinct readable photo."""
    keep, shas = [], []
    for p in list(paths or []):
        try:
            sha = sha_of(p)
        except OSError:
            continue
        if sha in shas:
            continue                                          # the same file twice is one photo
        keep.append(p)
        shas.append(sha)
        if limit is not None and len(keep) >= limit:
            break
    return keep, shas


def downscaled(path, max_side: int = MAX_SIDE) -> bytes:
    """The photo as JPEG bytes with the long side at most MAX_SIDE px (what the model is sent)."""
    from zevbot.llm import jpeg_bytes
    return jpeg_bytes(path, max_side)


# ---------------------------------------------------------------- OCR pre-pass (second opinion + the offline path)
def ocr_scan(paths, today: date, lines_fn=None, min_conf: float = 0.55) -> dict:
    """Run the local OCR over the photos: {truck: [reads], cards: [card reads], names: [str], vtypes, emirates, ok}.
    lines_fn(path) -> OCR lines (default rapidocr); any failure of one photo skips that photo."""
    from zevbot.gatepass import ocr
    if lines_fn is None:
        try:
            eng = ocr.get_engine()
        except ocr.OCRUnavailable:
            return {"truck": [], "cards": [], "names": [], "emirates": [], "ok": False}
        lines_fn = lambda p: ocr.read_lines(p, eng)          # noqa: E731
    scan = {"truck": [], "cards": [], "names": [], "emirates": [], "vl_expiry": "", "ok": True}
    for i, path in enumerate(paths):
        try:
            lines = lines_fn(path)
        except Exception:
            continue
        pid = str(i + 1)
        if ocr.looks_like_card(lines):
            kind = ocr.card_kind(lines)
            if kind == "vl":
                cr = plateread.card_read(lines, today)
                if not cr:                                    # the older card reader, same card
                    pf = ocr.plate_from_card(lines, today, 0.6)
                    m = re.search(r"(\d{3,6})\s*$", pf.get("plate", "")) if pf.get("plate") else None
                    if m:
                        cr = {"number": m.group(1), "code": "", "emirate": pf["plate"].replace(m.group(1), "").strip(),
                              "conf": pf.get("confidence", 0), "expired": False, "vehicle_type": ""}
                if cr:
                    cr["emirate"] = cr.get("emirate") or plateread.emirate_in_lines(lines, 0.6)   # place of issue
                    scan["cards"].append(cr)
                em = plateread.emirate_in_lines(lines, 0.6)
                if em:
                    scan["emirates"].append(em)
            elif kind in ("eid", "dl"):
                n = plateread.id_name(lines)
                if n:
                    scan["names"].append((kind, n))
        else:
            try:
                width = ocr.image_size(path)[0]
            except Exception:
                width = 0
            scan["truck"] += plateread.truck_reads(pid, lines, min_conf, width)
    return scan


def scan_view(scan: dict) -> dict:
    """The part of an OCR scan that `crosscheck` compares: the strong truck numbers and the card's plate."""
    strong = [r for r in scan.get("truck", []) if r.get("shaped")]
    card = max(scan.get("cards", []), key=lambda c: c.get("conf", 0), default=None)
    return {"ok": bool(scan.get("ok", True)), "truck": [{"number": r["number"], "emirate": r["emirate"], "code": r["code"]}
                                                       for r in strong], "card": (
        {"number": card["number"], "emirate": card.get("emirate", ""), "code": card.get("code", "")} if card else None)}


def _strip0(n: str) -> str:
    return (n or "").lstrip("0")


def crosscheck(d: dict, view: dict | None) -> dict:
    """Compare the Draft with the OCR pre-pass. NEVER changes a value: every disagreement goes to `uncertain` (the card
    asks the requester to check, the approvers see it). view = scan_view(ocr_scan(...)); None / not ok = nothing to
    compare."""
    if not view or not view.get("ok", True):
        return d
    p = d["plate"]
    notes = []
    for label, ref in [("truck", r) for r in view.get("truck", [])] + ([("card", view["card"])] if view.get("card") else []):
        if not p["number"]:
            notes.append(f"plate_number_missing_ocr_{label}")
        elif _strip0(ref["number"]) != _strip0(p["number"]):
            notes.append(f"plate_number_differs_ocr_{label}")
        else:
            if ref.get("emirate") and p["emirate"] and ref["emirate"] != p["emirate"]:
                notes.append(f"plate_emirate_differs_ocr_{label}")
            if ref.get("code") and p["code"] and ref["code"] != p["code"]:
                notes.append(f"plate_code_differs_ocr_{label}")
    out = d
    for n in dict.fromkeys(notes):
        out = flag(out, n)
    return out


# ---------------------------------------------------------------- engines
class ClaudeEngine:
    """Primary: ONE multi-photo read through zevbot.llm.JsonCall.images (images_fn(prompt, paths, model=, timeout_s=))."""
    name = "claude"

    def __init__(self, images_fn, model: str = "sonnet", timeout_s: float | None = None, log=None, lessons=None,
                 max_side: int | None = None):
        self.images_fn, self.model, self.timeout_s = images_fn, model, timeout_s
        self.max_side = int(max_side or MAX_SIDE)
        self.log = log or (lambda m: None)
        self.lessons = lessons or (lambda: "")
        self.last_seconds = 0.0

    def prompt(self, n: int, text: str) -> str:
        out = PROMPT + f"\n\nThere are {n} photo(s), sent in order (photo 1 first)."
        extra = self.lessons()
        if extra:
            out += "\n" + extra
        out += "\nRequest text (may be empty):\n" + (str(text or "").strip()[:1500] or "(none)")
        return out

    def read(self, paths, text: str = "", today: date | None = None) -> dict | None:
        paths = list(paths)[:MAX_PHOTOS]
        if not paths:
            return None
        t0 = time.monotonic()
        try:
            for attempt in range(2):                          # a retry ONLY on a schema error, never on no answer
                kw = {"model": self.model, "max_side": self.max_side}
                if self.timeout_s:
                    kw["timeout_s"] = self.timeout_s
                raw = self.images_fn(self.prompt(len(paths), text) + (RETRY_NOTE if attempt else ""), paths, **kw)
                if raw is None:
                    self.log("smartread: claude gave no answer")
                    return None
                got = validate(raw, text)
                if got is not None:
                    got["engine"] = self.name
                    return finalize(got)
                self.log("smartread: claude answer is not the schema")
            return None
        except Exception as e:
            self.log(f"smartread: claude read failed ({type(e).__name__})")
            return None
        finally:
            self.last_seconds = time.monotonic() - t0


class LocalEngine:
    """Offline: rapidocr + plateread / ocr.plate_from_card (+ the text through material.parse_rules). `vision`, behind a
    flag, is an optional local model on the mulkiya: vision(prompt, path, seed) -> raw docread dict (Ollama, e.g.
    qwen3-vl:4b). It still drafts: the emirate comes from the card's place of issue (>= 0.6), the vehicle-as-item rule applies,
    the Draft is flagged `read_offline`."""
    name = "local"

    def __init__(self, lines_fn=None, vision=None, log=None):
        self.lines_fn, self.vision = lines_fn, vision
        self.log = log or (lambda m: None)
        self.last_seconds = 0.0

    def read(self, paths, text: str = "", today: date | None = None) -> dict | None:
        paths = list(paths)[:MAX_PHOTOS]
        if not paths:
            return None
        t0 = time.monotonic()
        try:
            today = today or date.today()
            scan = ocr_scan(paths, today, self.lines_fn)
            if not scan["ok"]:
                return None
            truck = scan["truck"]
            cards = [c for c in scan["cards"] if c.get("expired") is not True]
            pr = plateread.decide(truck, cards, 0.75, relaxed=True, card_only_conf=0.6)
            emirate = code = number = ""
            if pr["state"] == "clear":
                pp = resolve.parse_plate(pr["plate"])
                emirate, code, number = (pp.emirate or "", pp.code or "", pp.number) if pp else ("", "", "")
            elif cards:
                c = max(cards, key=lambda c: c.get("conf", 0))
                emirate, code, number = c.get("emirate", ""), c.get("code", ""), c["number"]
            elif truck:
                r = max(truck, key=lambda r: r["conf"])
                emirate, code, number = r["emirate"], r["code"], r["number"]
            vtype = next((c.get("vehicle_type", "") for c in scan["cards"] if c.get("vehicle_type")), "")
            expiry = {k: "" for k in EXPIRY_KEYS}
            if self.vision is not None:
                v = self._vision(paths, scan)
                if v and v.get("plate_number") and not number:
                    emirate, code, number = v["plate_emirate"], v["plate_code"], v["plate_number"]
                expiry["mulkiya"] = (v or {}).get("mulkiya_expiry", "")
            uncertain = ["read_offline"]
            if pr["state"] in ("conflict", "unclear"):
                uncertain.append(f"plate_{pr['state']}_offline")
            name = scan["names"][0] if scan["names"] else None
            items = []
            if text and text.strip():
                rd = material.parse_rules(text)
                items = [{"item": " ".join(x for x in (i.get("item", ""), i.get("size", "")) if x),
                          "qty": i.get("qty") or None, "unit": i.get("unit", "")} for i in rd.items]
            plate = normalise_plate(emirate if emirate in EMIRATES else resolve_emirate_full(emirate), code, number, uncertain)
            plate.update(source=("mulkiya" if cards and not truck else "truck_photo" if number else "none"),
                         emirate_basis=("card_issue_place" if cards and emirate else "plate_design" if emirate else "unknown"))
            d = {"photos": [], "plate": plate,
                 "vehicle": {"type": vtype.title(), "make": "", "model": "",
                             "is_plant": bool(PLANT_WORDS.search(vtype)), "on_lowbed": False},
                 "driver": {"name": name[1] if name else "", "source": ("licence" if name and name[0] == "dl" else
                                                                         "emirates_id" if name else "none")},
                 "material": items, "material_basis": "text" if items else "none", "uncertain": uncertain,
                 "expiry": expiry, "engine": self.name, "offline": True}
            return finalize(d)
        except Exception as e:
            self.log(f"smartread: local read failed ({type(e).__name__})")
            return None
        finally:
            self.last_seconds = time.monotonic() - t0

    def _vision(self, paths, scan) -> dict | None:
        """The first photo OCR took for a mulkiya (else none), read by the local vision model."""
        for p in paths:
            try:
                got = docread.validate(self.vision(docread.PROMPT, p, 7))
            except Exception:
                continue
            if got and "vl_front" in got["faces"]:
                return got
        return None


def resolve_emirate_full(code: str) -> str:
    """resolve.parse_plate's short names (RAK, UAQ) back to the schema's full names; '' for anything else."""
    return R.get_map("emirates.short_to_full").get(code, code if code in EMIRATES else "")


# ---------------------------------------------------------------- the reader: engines in order, one cache
class SmartReader:
    """read(paths, text) -> Draft dict | None. Engines are tried in order (claude, then local); the first Draft wins and
    is cross-checked against the OCR pre-pass (`prepass(paths) -> view`, optional). Cached by the photo shas IN ORDER (the
    Draft's photo indexes refer to that order) plus the text and the engines; an offline Draft is never cached; the cache
    hands out deep copies."""

    def __init__(self, engines: list, prepass=None, log=None, today=None):
        self.engines = list(engines)
        self.prepass = prepass
        self.log = log or (lambda m: None)
        self.today = today or date.today
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()
        self.reads = 0

    @staticmethod
    def key(shas: list[str], text: str, engines: list) -> str:
        h = hashlib.sha256()
        h.update("|".join(shas).encode())              # order matters: Draft["photos"][i]["index"] is a position
        h.update(b"#" + hashlib.sha256((text or "").strip().encode()).hexdigest().encode())
        h.update(b"#" + ",".join(e.name for e in engines).encode())
        return h.hexdigest()

    def read(self, paths, text: str = "") -> dict | None:
        every, every_shas = select_photos(paths, None)
        keep, shas = every[:MAX_PHOTOS], every_shas[:MAX_PHOTOS]
        if not keep:
            return None
        k = self.key(shas, text, self.engines)
        with self._lock:
            hit = self._cache.get(k)
        if hit is not None:
            return {**copy.deepcopy(hit), "cached": True}
        d = None
        for eng in self.engines:
            d = eng.read(keep, text, self.today())
            if d is not None:
                break
            self.log(f"smartread: engine {eng.name} gave no Draft")
        if d is None:
            return None
        self.reads += 1
        if len(every) > MAX_PHOTOS:                       # distinct readable photos, not the length of the list
            d = flag(d, "photos_truncated")
        if self.prepass is not None and not d.get("offline"):
            try:
                d = crosscheck(d, self.prepass(keep))
            except Exception:
                pass
        if not d.get("offline"):                          # an offline read must not stand in for a Claude read later
            with self._lock:
                if len(self._cache) >= CACHE_MAX:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[k] = copy.deepcopy(d)
        return d


def make_reader(cfg: dict | None, jsoncall=None, log=None, lines_fn=None, vision=None, lessons=None) -> SmartReader | None:
    """gatepass.smart_read: {"enabled": false (the default: OFF unless exactly true), "engine": "claude" | "local", "model": "sonnet", "timeout_s": null,
    "ocr_prepass": true}. Claude first, local behind it as the offline fallback (rapidocr). No local model is ever started
    from config: the optional `vision` of LocalEngine exists only when a caller injects one (bench / tests). `lessons`: a
    callable returning the few-shot block of the sender's earlier corrections (correct.LessonLog.hint), put into the Claude
    prompt; the cache key does not include it."""
    gp = (cfg or {}).get("gatepass") if isinstance((cfg or {}).get("gatepass"), dict) else {}
    s = gp.get("smart_read", {})
    s = s if isinstance(s, dict) else {"enabled": s}
    if s.get("enabled", False) is not True:
        return None
    local = LocalEngine(lines_fn, vision, log)
    engines = []
    if (s.get("engine") or "claude") == "claude" and jsoncall is not None:
        engines.append(ClaudeEngine(jsoncall.images, str(s.get("model") or "sonnet"), s.get("timeout_s"), log, lessons))
    engines.append(local)
    prepass = None
    if s.get("ocr_prepass", True) is not False:
        prepass = lambda paths: scan_view(ocr_scan(paths, date.today(), lines_fn))   # noqa: E731
    return SmartReader(engines, prepass, log)
