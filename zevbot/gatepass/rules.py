"""The legacy bot's carried-over gate pass rules as pure functions (each one has a test).

Sources: the earlier bot's decisions log and the earlier gate pass bot's skill (SKILL.md, build_pass.py, run_pass.py,
photos.py). Every rule here is enforced in code, not left to a prompt.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import re
from pathlib import Path

from zevbot import profile as P
from zevbot.messages import msg, words

MATERIAL_EXIT = "material_exit"
GATE_ACCESS = "gate_access"
PASS_NAMES = dict(P.get_map("gatepass.pass_names"))            # pass type -> its title (profile)
MAX_ASK_ITEMS = 3
PAGE2_PHOTOS = 3

# ---------------------------------------------------------------- pass type (legacy bot 2026-10-26)
_MATERIAL_WORDS = re.compile(r"\b(gate\s*pass|material\s*(exit\s*)?pass|exit\s*pass|material\s+exit)\b", re.I)
_ACCESS_WORDS = re.compile(r"\b(access\s*pass|site\s*access|gate\s*access|register(ed|ing|ation)?)\b", re.I)


def detect_pass_type(text, items_leaving: bool = False) -> str:
    """'gate pass' / 'material pass' / 'exit pass' / anything leaving -> Material Exit Pass.
    Gate Access Pass only for 'access pass' / 'site access' / 'register' with nothing leaving."""
    t = str(text or "")
    if items_leaving or _MATERIAL_WORDS.search(t):
        return MATERIAL_EXIT
    if _ACCESS_WORDS.search(t):
        return GATE_ACCESS
    return MATERIAL_EXIT


# ---------------------------------------------------------------- quantities (legacy bot 2026-10-02, 10-12, 10-26)
# the phrases are regex patterns in the message catalogue (gatepass.rx.*), applied in this order
NO_QTY = [re.compile(p, re.I) for p in words("gatepass.rx.no_qty")]
BANNED_RE = re.compile("|".join(words("gatepass.rx.banned")), re.I)
_BLANK_QTY = {"", "-", "--", "?", "n/a", "na", "none", "nil", "null", "unknown", "not known", "not stated",
              "not given", "not mentioned", "not specified", "0?"}


def contains_banned(text) -> bool:
    """True if the 'quantity not stated' phrase family appears anywhere in the text."""
    return bool(BANNED_RE.search(str(text or "")))


def clean_text(s) -> str:
    """Strip the 'quantity not stated' family from free text (item names, reasons, replies)."""
    out = str(s or "")
    for rx in NO_QTY:
        out = rx.sub("", out)
    return re.sub(r"\s{2,}", " ", out).strip(" ,;:-")


def clean_quantity(q) -> str:
    """A quantity exactly as typed, or '' when it is a placeholder (never invented, never rounded)."""
    s = clean_text("" if q is None else str(q)).strip()
    return "" if s.lower() in _BLANK_QTY else s


SIZED = dict(P.get_map("gatepass.sized_items"))      # trade items whose size is shown, with their decimals (profile)


def _title(item: str) -> str:
    return " ".join(w[:1].upper() + w[1:].lower() for w in item.strip(" -:").split())


def _fmt_size(val: str, item: str) -> str:
    dec = SIZED.get(item.lower().split()[0] if item else "", 1)
    given = len(str(val).split(".")[1]) if "." in str(val) else 0   # never round a typed size, only pad
    return f"{float(val):.{max(dec, given)}f}m"


_QTY = r"\d{1,3}(?:,\d{3})+|\d+"


def normalise_line(s: str) -> str:
    """The legacy bot's build_pass.normalise_line: free text -> house style; numbers never change; text it cannot
    parse comes back unchanged. 'ledger 1.7 680' -> 'Ledger (1.70m): 680', '5 power floats' -> '5 Power floats'."""
    s = re.sub(r"^\s*\d+\s*[\).]\s+", "", s.strip().rstrip("."))
    m = re.match(rf"^(?P<item>[A-Za-z][A-Za-z .\-]*?)\s*\(\s*(?P<size>\d+(?:\.\d+)?)\s*m?\s*\)\s*[:=\-x]?\s*(?P<qty>{_QTY})$", s, re.I)
    if m:
        it = _title(m["item"])
        return f"{it} ({_fmt_size(m['size'], it)}): {m['qty']}"
    m = re.match(rf"^(?P<qty>{_QTY})\s*(?:x|nos\.?|pcs\.?)?\s+(?P<item>[A-Za-z][A-Za-z .\-]*)$", s, re.I)
    if m:
        item = m["item"].strip()
        return f"{m['qty']} {item[:1].upper() + item[1:].lower()}"
    m = re.match(rf"^(?P<item>[A-Za-z][A-Za-z .\-]*?)\s*[:=\-x]?\s*(?:(?P<size>\d+(?:\.\d+)?)\s*m?\s*[:=\-x]?\s+)?"
                 rf"(?P<qty>{_QTY})\s*(?:nos\.?|pcs\.?)?$", s, re.I)
    if m:
        it = _title(m["item"])
        return f"{it} ({_fmt_size(m['size'], it)}): {m['qty']}" if m["size"] else f"{it}: {m['qty']}"
    return s


def format_item(name, quantity=None) -> str:
    """One pass line. No quantity -> the item name only, quantity left empty (legacy bot 2026-10-26)."""
    n = clean_text(name)
    if not n:
        return ""
    q = clean_quantity(quantity)
    if not q:
        out = normalise_line(n)
        return out[:1].upper() + out[1:]
    raw = f"{n} {q}"
    out = normalise_line(raw)
    if out == raw.strip().rstrip("."):
        out = f"{n[:1].upper() + n[1:]}: {q}"
    return out


def format_items(items) -> list[str]:
    """[{name, quantity?}] -> numbered house-style lines ('1) ...' when more than one)."""
    lines, more = [], ""
    for it in items or []:
        if isinstance(it, dict) and it.get("verbatim"):        # a table row: the name is the name, the quantity as read
            n, q = clean_text(it.get("name")), clean_quantity(it.get("quantity"))
            line = (n[:1].upper() + n[1:] + (f": {q}" if q else "")) if n else ""
        elif isinstance(it, dict):
            line = format_item(it.get("name"), it.get("quantity"))
        else:
            line = format_item(it)
        if re.fullmatch(r"\+\d{1,4} more", line):         # "+3 more" closes a capped table: not an item, not numbered
            more = line
        elif line:
            lines.append(line)
    if len(lines) > 1:
        lines = [f"{i}) {ln}" for i, ln in enumerate(lines, 1)]
    return lines + ([more] if more else [])


# ---------------------------------------------------------------- expiry (warn by default, block by policy)
DOC_KEYS = {
    "licence": ("dl", "licence", "license", "driving_licence", "driving_license", "dl_expiry"),
    "vehicle_registration": ("vl", "mulkiya", "vehicle_licence", "vehicle_license", "vehicle_registration",
                             "registration", "vr"),
    "emirates_id": ("eid", "emirates_id", "id_card"),
}
DOC_LABELS = {"licence": "driving licence", "vehicle_registration": "vehicle registration",
              "emirates_id": "Emirates ID"}
BLOCKING_DOCS = ("licence", "vehicle_registration")


def parse_date(s) -> _dt.date | None:
    t = str(s or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return _dt.datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def fmt_date(d: _dt.date) -> str:
    return f"{d.day} {d:%b %Y}"


def doc_type(key) -> str:
    k = str(key or "").strip().lower().replace(" ", "_")
    for doc, keys in DOC_KEYS.items():
        if k in keys:
            return doc
    return k


def expiry_findings(expiry, today: _dt.date, soon_days: int = 30) -> list[dict]:
    """[{doc, kind: expired|soon|unreadable, date}] for every card date on file."""
    out = []
    for key, val in (expiry or {}).items():
        if val in (None, ""):
            continue
        doc, d = doc_type(key), parse_date(val)
        if d is None:
            out.append({"doc": doc, "kind": "unreadable", "date": None})
        elif d < today:
            out.append({"doc": doc, "kind": "expired", "date": d})
        elif (d - today).days < soon_days:
            out.append({"doc": doc, "kind": "soon", "date": d})
    return out


def expiry_decision(findings: list[dict], policy: str = "warn") -> tuple[list[str], bool]:
    """(warning lines, blocked). Expired licence or vehicle registration: a WARNING, or a block when the
    policy is 'block'. Other expired cards, cards expiring soon and unreadable dates only warn."""
    warnings, blocked = [], False
    for f in findings:
        label = DOC_LABELS.get(f["doc"], f["doc"].replace("_", " "))
        if f["kind"] == "expired":
            warnings.append(f"WARNING: {label} expired on {fmt_date(f['date'])}")
            if f["doc"] in BLOCKING_DOCS and policy == "block":
                blocked = True
        elif f["kind"] == "soon":
            warnings.append(f"{label[:1].upper() + label[1:]} expires on {fmt_date(f['date'])}")
        else:
            warnings.append(f"The {label} expiry date on file is not readable")
    return warnings, blocked


# ---------------------------------------------------------------- asking for missing input (legacy bot 2026-10-05)
# input code -> its question (catalogue gatepass.ask.*, English)
MISSING_QUESTIONS = {code: msg("gatepass.ask." + code.replace(" ", "_"))
                     for code in ("material items", "plate or driver name", "plate number", "driver name",
                                  "vehicle type", "photos")}


def missing_line(items) -> str:
    """One short question per missing item (at most 3, one per line), minimal style, no explanation."""
    items = [str(i).strip() for i in items or [] if str(i).strip()]
    items = list(dict.fromkeys(items))[:MAX_ASK_ITEMS]
    return "\n".join(MISSING_QUESTIONS.get(i) or msg("gatepass.ask.other", item=i[:1].upper() + i[1:]) for i in items)


# ---------------------------------------------------------------- photos (legacy bot 2026-10-01, 10-05, 10-09)
def sha256_file(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def photo_score(path, plate_readable: bool = False) -> float:
    """The legacy bot's photos.score: sharpness (Laplacian variance) + resolution + exposure + plate bonus.
    The file is opened read-only; nothing is written."""
    import numpy as np
    from PIL import Image, ImageOps
    with Image.open(Path(path)) as im:
        im = ImageOps.exif_transpose(im)
        mp = im.width * im.height / 1e6
        g = im.convert("L")
    s = 640 / max(g.size)
    if s < 1:
        g = g.resize((max(1, round(g.width * s)), max(1, round(g.height * s))))
    a = np.asarray(g, dtype=np.float64)
    if a.shape[0] < 3 or a.shape[1] < 3:
        return 0.0
    lap = a[1:-1, :-2] + a[1:-1, 2:] + a[:-2, 1:-1] + a[2:, 1:-1] - 4 * a[1:-1, 1:-1]
    sharp, mean = float(lap.var()), float(a.mean())
    expo = 1.0 - min(1.0, abs(mean - 120) / 120)
    score = min(sharp, 400) / 400 * 50 + min(mp, 8) / 8 * 15 + expo * 20 + (15 if plate_readable else 0)
    return round(score, 2)


def plan_photos(photos: list[dict], preferred: str | None = None) -> dict:
    """photos: [{id, sha256, score, card, plate_closeup}] in the order sent. The photos are used as they are:
    never created, edited, duplicated or re-dated. The same picture sent twice appears once; a card photo (the
    user's snap of an ID / licence / vehicle card) and a close-up of the number plate are for reading only and
    never go on the pass as truck / load photos (a plate close-up is used only when there is no other photo);
    page 1 gets the best truck+load photo (or the one named), page 2 up to 3 more, best first.
    -> {page1: id|None, page2: [ids], unused: [ids], duplicates: [ids], cards: [ids], plate_closeups: [ids]}"""
    seen, unique, dups, cards, closeups = set(), [], [], [], []
    for p in photos:
        if p["sha256"] in seen:
            dups.append(p["id"])
            continue
        seen.add(p["sha256"])
        (cards if p.get("card") else closeups if p.get("plate_closeup") else unique).append(p)
    if not unique:                       # nothing but plate close-ups: the best one still shows the truck's plate
        unique, closeups = closeups[:1], closeups[1:]
    ranked = sorted(unique, key=lambda p: -p.get("score", 0))     # stable: ties keep the order sent
    if preferred and any(p["id"] == preferred for p in ranked):
        ranked = [p for p in ranked if p["id"] == preferred] + [p for p in ranked if p["id"] != preferred]
    ids = [p["id"] for p in ranked]
    return {"page1": ids[0] if ids else None, "page2": ids[1:1 + PAGE2_PHOTOS], "unused": ids[1 + PAGE2_PHOTOS:],
            "duplicates": dups, "cards": [p["id"] for p in cards], "plate_closeups": [p["id"] for p in closeups]}
