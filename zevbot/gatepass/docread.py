"""Every gate pass photo is READ and understood before the draft is prepared (owner, GP-1101: "the AI reads every
document, every ID, understands it properly and then prepares").

One vision call per photo, in parallel, strict JSON (schema below), validated field by field, one retry on an invalid
answer. The reader says what the photo is (truck, mulkiya, Emirates ID, driving licence, material list, other; a photo
of two cards lists both faces) and reads the key fields. Then `crosscheck` compares the documents with each other and
with the pass: the plate on the truck vs the mulkiya, the name on the Emirates ID vs the licence, expired documents.

Who sees what: mismatches are "Review:" notes for the approvers (CM / RE) only; the requester sees nothing technical,
at most ONE friendly line asking for a clearer photo of a document that was sent but cannot be read.

Backends (no paid API): "claude" = the owner's subscription CLI (zevbot/llm.py JsonCall.image), "local" = Ollama on
localhost (qwen3.5:4b). Any failure of a read -> None for that photo, and the OCR result stands (never blocks a pass).
"""
from __future__ import annotations

import base64
import io
import json
import re
import time
import urllib.request
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date
from pathlib import Path

from zevbot import region as R

FACES = ("dl_front", "dl_back", "eid_front", "eid_back", "vl_front", "vl_back")
CARD_KINDS = ("mulkiya", "emirates_id", "driving_licence", "id_and_licence")
KINDS = ("truck", "mulkiya", "emirates_id", "driving_licence", "id_and_licence", "material_list", "other")
EMIRATES = (*R.get_strs("emirates.full"), "")
FIELDS = ("plate_emirate", "plate_code", "plate_number", "mulkiya_owner", "mulkiya_expiry", "eid_name", "eid_number",
          "eid_expiry", "licence_name", "licence_number", "licence_expiry")

PROMPT = R.fill("""You check documents for a construction-site gate pass in <<country>>. Look at this ONE photo and return JSON only.

kind: truck (a vehicle photo), mulkiya (vehicle licence / registration card), emirates_id, driving_licence,
id_and_licence (one photo holding an <<id_card>> AND a driving licence), material_list, other.
faces: every card face visible: <<card_faces>>. Empty list for a truck or other photo.
Fields (empty string when not visible or not readable; copy exactly, never guess):
plate_emirate, plate_code, plate_number: the number plate (truck photo or <<reg_card>> <<plate_label>>), emirate one of
""" + ", ".join(EMIRATES[:-1]) + """; code = letter(s) or digits before the number.
mulkiya_owner, mulkiya_expiry: owner name and Exp. Date on the <<reg_card>>.
eid_name, eid_number, eid_expiry: name, ID number (<<id_number_format>>) and expiry on the <<id_card>>.
licence_name, licence_number, licence_expiry: name, licence no. and expiry on the driving licence.
Dates as DD/MM/YYYY.
unreadable: list of faces you can see but cannot read (blurred, cut, glare).""")

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "faces": {"type": "array", "items": {"type": "string", "enum": list(FACES)}},
        "unreadable": {"type": "array", "items": {"type": "string", "enum": list(FACES)}},
        **{f: {"type": "string"} for f in FIELDS}},
    "required": ["kind", "faces", "unreadable", *FIELDS]}

_DATE = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})$")
_MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}
_DATE_MON = re.compile(r"^(\d{1,2})[\-/ ]([A-Za-z]{3})[\-/ ](\d{2,4})$")
_EID = R.rx("id_number.full_rx")
_PLATE_NO = re.compile(r"^\d{1,5}$")
_CODE = re.compile(r"^[A-Z0-9]{0,3}$")
FACE_WORDS = {"dl_front": "driving licence (front)", "dl_back": "driving licence (back)",
              "eid_front": "Emirates ID (front)", "eid_back": "Emirates ID (back)",
              "vl_front": "vehicle licence (front)", "vl_back": "vehicle licence (back)"}
CLEARER_PREFIX = "Please send a clearer photo of the"   # the one requester line (an action note on the draft card)
REVIEW_PREFIX = "Review:"                              # approver-only notes (CM / RE request), never the requester


def parse_date(s: str) -> date | None:
    s = str(s or "").strip()
    m = _DATE.match(s)
    try:
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        m = _DATE_MON.match(s)
        if m and m.group(2).upper() in _MONTHS:
            y = int(m.group(3))
            return date(y + 2000 if y < 100 else y, _MONTHS[m.group(2).upper()], int(m.group(1)))
    except ValueError:
        return None
    return None


def validate(p) -> dict | None:
    """The answer as a clean dict, or None when it is not the schema (then the call is retried once). A field that
    does not look like what it should be (a date that is no date, an ID number not in the region's format) is emptied,
    never trusted."""
    if not isinstance(p, dict) or p.get("kind") not in KINDS:
        return None
    if not isinstance(p.get("faces"), list) or not all(f in FACES for f in p["faces"]):
        return None
    out = {"kind": p["kind"], "faces": sorted(set(p["faces"]), key=FACES.index),
           "unreadable": sorted({f for f in p.get("unreadable") or [] if f in FACES}, key=FACES.index)}
    for f in FIELDS:
        v = p.get(f, "")
        if not isinstance(v, str):
            return None
        out[f] = " ".join(v.split()).strip()[:80]
    out["plate_emirate"] = out["plate_emirate"].upper() if out["plate_emirate"].upper() in EMIRATES else ""
    out["plate_code"] = out["plate_code"].upper() if _CODE.match(out["plate_code"].upper()) else ""
    out["plate_number"] = out["plate_number"] if _PLATE_NO.match(out["plate_number"]) else ""
    out["eid_number"] = out["eid_number"] if _EID.match(out["eid_number"].replace(" ", "")) else ""
    for f in ("mulkiya_expiry", "eid_expiry", "licence_expiry"):
        out[f] = out[f] if parse_date(out[f]) else ""
    if out["kind"] == "truck":
        out["faces"] = []
    return out


# ---------------------------------------------------------------- backends
def _jpeg_b64(path, max_px=1280) -> str:
    from PIL import Image, ImageOps
    with Image.open(Path(path)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((max_px, max_px))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return base64.b64encode(b.getvalue()).decode()


def ollama_call(model="qwen3.5:4b", url="http://127.0.0.1:11434/api/chat", timeout=40.0, post=None):
    """call(prompt, path, seed) -> dict | None, through Ollama on localhost (schema-constrained output)."""
    def _post(body):
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:        # localhost only
            return json.loads(r.read())
    post = post or _post

    def call(prompt, path, seed=7):
        body = {"model": model, "stream": False, "think": False, "keep_alive": "10m", "format": SCHEMA,
                "messages": [{"role": "user", "content": prompt, "images": [_jpeg_b64(path)]}],
                "options": {"temperature": 0.1, "seed": seed, "num_ctx": 4096, "num_predict": 400}}
        d = post(body)
        return json.loads(((d or {}).get("message") or {}).get("content") or "null")
    return call


def claude_call(image_fn, model="sonnet", timeout=60.0):
    """call(prompt, path, seed) -> dict | None through the subscription CLI (zevbot/llm.py JsonCall.image)."""
    def call(prompt, path, seed=7):
        return image_fn(prompt + "\nReturn one JSON object with exactly these keys: kind, faces, unreadable, "
                        + ", ".join(FIELDS) + ".", path, model=model, timeout_s=timeout)
    return call


DEADLINE_S = 45.0          # the whole read of one request; what is not back by then is left to OCR
CACHE_MAX = 300            # reads kept by photo content (a plate answer or EDIT does not read the photos again)


class DocReader:
    """read_all([(photo_id, path)]) -> {photo_id: read | None}. call(prompt, path, seed) -> raw dict | None."""

    def __init__(self, call, workers: int = 5, log=None, clock=time.monotonic, deadline_s: float = DEADLINE_S):
        self.call = call
        self.workers = max(1, int(workers))
        self.log = log or (lambda m: None)
        self.clock = clock
        self.deadline_s = float(deadline_s)
        self.timings: dict[str, float] = {}
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()

    def read(self, path) -> dict | None:
        """One photo. Retried ONCE only when an answer came back that is not the schema; no answer (timeout, backend
        down: the call gives None or raises) is not retried."""
        for k in range(2):
            try:
                raw = self.call(PROMPT, path, 7 + k)
            except Exception:
                return None
            if raw is None:
                return None
            got = validate(raw)
            if got is not None:
                return got
        return None

    def cached(self, photos: list) -> bool:
        """Every photo already read (so a re-prepare is quick)."""
        try:
            keys = [_sha(p) for _, p in photos]
        except OSError:
            return False
        with self._lock:
            return all(k in self._cache for k in keys)

    def read_all(self, photos: list) -> dict:
        """Every photo at once (workers in parallel), cached by content, the whole read capped at deadline_s."""
        out, todo = {}, []
        for pid, path in photos:
            try:
                key = _sha(path)
            except OSError:
                out[pid] = None
                continue
            with self._lock:
                hit = self._cache.get(key)
            if hit is not None:
                out[pid] = hit
            else:
                todo.append((pid, path, key))
        if todo:
            ex = ThreadPoolExecutor(max_workers=min(self.workers, len(todo)))
            start = self.clock()
            futs = {ex.submit(self._timed, pid, path): (pid, key) for pid, path, key in todo}
            done, late = wait(futs, timeout=self.deadline_s)
            for f in done:
                pid, key = futs[f]
                try:
                    r = f.result()
                except Exception:
                    r = None
                out[pid] = r
                if r is not None:
                    with self._lock:
                        if len(self._cache) >= CACHE_MAX:
                            self._cache.pop(next(iter(self._cache)))
                        self._cache[key] = r
            for f in late:                          # past the deadline: OCR decides for these photos
                out[futs[f][0]] = None
            ex.shutdown(wait=False, cancel_futures=True)
            if late:
                self.log(f"gatepass docread: {len(late)} photo(s) not read in {self.clock() - start:.0f} s")
        self.log(f"gatepass docread: {sum(1 for v in out.values() if v)}/{len(out)} photos read")
        return out

    def _timed(self, pid, path):
        t = self.clock()
        r = self.read(path)
        self.timings[pid] = self.clock() - t
        return r


def _sha(path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def make_reader(cfg: dict | None, image_fn=None, log=None) -> DocReader | None:
    """gatepass.doc_read: {"enabled": true, "engine": "claude" | "local", "model": ..., "workers": 3, "timeout_s": ...}.
    On by default with the subscription CLI (Sonnet); "engine": "local" uses Ollama; "enabled": false switches it off."""
    gp = (cfg or {}).get("gatepass") if isinstance((cfg or {}).get("gatepass"), dict) else {}
    s = gp.get("doc_read", {})
    s = s if isinstance(s, dict) else {"enabled": s}
    if s.get("enabled", True) is False:
        return None
    engine = s.get("engine") or "claude"           # benchmark (GP-1101): Claude read all 9 photos right, the local model 5/9
    if engine == "claude":
        if not callable(image_fn):
            return None
        call = claude_call(image_fn, str(s.get("model") or "sonnet"), float(s.get("timeout_s") or 60))
    else:
        call = ollama_call(str(s.get("model") or "qwen3.5:4b"), timeout=float(s.get("timeout_s") or 40))
    return DocReader(call, int(s.get("workers") or 5), log)


# ---------------------------------------------------------------- understanding the set
def _name_tokens(n: str) -> list[str]:
    return [t for t in re.sub(r"[^A-Z ]", " ", str(n or "").upper()).split() if len(t) >= 2]


def names_agree(a: str, b: str) -> bool:
    """Two readings of one person's name. Every word of the shorter name must be in the other (exactly, as a run of the
    other's words joined, 'SAMIULLAH' = 'SAMI ULLAH', or with one OCR slip in a long word); a name of 4+ words may miss
    one word. 'MUHAMMAD ALI KHAN' vs 'MUHAMMAD ASIF KHAN' differ."""
    from difflib import SequenceMatcher
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return True                     # nothing to compare
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    joined = "".join(big)

    def found(t):
        return (t in big or (len(t) >= 6 and t in joined)
                or any(len(t) >= 5 and SequenceMatcher(None, t, w).ratio() >= 0.88 for w in big))
    misses = sum(1 for t in small if not found(t))
    return misses <= (1 if len(small) >= 4 else 0)


def _plate_key(emirate: str, code: str, number: str) -> tuple:
    return (emirate or "").upper(), (code or "").upper().lstrip("0"), (number or "").lstrip("0")


def crosscheck(reads: dict, today: date, pass_plate: str = "") -> dict:
    """reads: {photo_id: read | None}. -> {"faces": {photo_id: [faces]}, "fields": merged fields,
    "review": ["Review: ..."] for the approvers, "ask": one friendly line for the requester or ""}."""
    ok = {pid: r for pid, r in reads.items() if r}
    fields = {f: "" for f in FIELDS}
    for r in ok.values():
        for f in FIELDS:
            if r[f] and not fields[f] and not f.startswith("plate_"):
                fields[f] = r[f]
    review: list[str] = []
    trucks = [r for r in ok.values() if r["kind"] == "truck" and r["plate_number"]]
    cards = [r for r in ok.values() if ({"vl_front"} & set(r["faces"])) and r["plate_number"]]
    if trucks:
        fields.update(plate_emirate=trucks[0]["plate_emirate"], plate_code=trucks[0]["plate_code"],
                      plate_number=trucks[0]["plate_number"])
    elif cards:
        fields.update(plate_emirate=cards[0]["plate_emirate"], plate_code=cards[0]["plate_code"],
                      plate_number=cards[0]["plate_number"])
    if trucks and cards:
        t, c = trucks[0], cards[0]
        if t["plate_number"].lstrip("0") != c["plate_number"].lstrip("0") or (
                t["plate_emirate"] and c["plate_emirate"] and t["plate_emirate"] != c["plate_emirate"]):
            review.append(f"{REVIEW_PREFIX} truck plate {_show(t)} does not match the mulkiya plate {_show(c)}")
    if pass_plate and cards:
        digits = re.sub(r"\D", "", pass_plate).lstrip("0")
        if digits and cards[0]["plate_number"].lstrip("0") != digits:
            review.append(f"{REVIEW_PREFIX} the pass plate {pass_plate.replace('-', ' ')} is not the mulkiya plate "
                          f"{_show(cards[0])}")
    if fields["eid_name"] and fields["licence_name"] and not names_agree(fields["eid_name"], fields["licence_name"]):
        review.append(f"{REVIEW_PREFIX} the name on the Emirates ID and on the driving licence differ")
    for label, f in (("Emirates ID", "eid_expiry"), ("driving licence", "licence_expiry"),
                     ("vehicle licence (mulkiya)", "mulkiya_expiry")):
        d = parse_date(fields[f])
        if d and d < today:
            review.append(f"{REVIEW_PREFIX} the {label} expired on {d.strftime('%d/%m/%Y')}")
    seen = {f for r in ok.values() for f in r["faces"]}
    unreadable = [f for r in ok.values() for f in r["unreadable"] if f not in seen or all(
        f in x["unreadable"] for x in ok.values() if f in x["faces"])]
    ask = f"{CLEARER_PREFIX} {FACE_WORDS[unreadable[0]]}." if unreadable else ""
    return {"faces": {pid: list(r["faces"]) for pid, r in ok.items()}, "fields": fields, "review": review, "ask": ask}


_REVIEW_AR = (
    (re.compile(r"^truck plate (.+) does not match the mulkiya plate (.+)$"), "لوحة الشاحنة {0} لا تطابق لوحة الملكية {1}"),
    (re.compile(r"^the pass plate (.+) is not the mulkiya plate (.+)$"), "لوحة التصريح {0} ليست لوحة الملكية {1}"),
    (re.compile(r"^the name on the Emirates ID and on the driving licence differ$"),
     "الاسم في الهوية الإماراتية يختلف عن الاسم في رخصة القيادة"),
    (re.compile(r"^the Emirates ID expired on (.+)$"), "الهوية الإماراتية منتهية منذ {0}"),
    (re.compile(r"^the driving licence expired on (.+)$"), "رخصة القيادة منتهية منذ {0}"),
    (re.compile(r"^the vehicle licence \(mulkiya\) expired on (.+)$"), "الملكية منتهية منذ {0}"),
)


def review_ar(note: str) -> str:
    """A 'Review:' note in Arabic for an Arabic approver (the English note when the pattern is not known)."""
    body = str(note).split(":", 1)[1].strip() if ":" in str(note) else str(note)
    for rx, ar in _REVIEW_AR:
        m = rx.match(body)
        if m:
            return ar.format(*m.groups())
    return body


def expired_kinds(warnings) -> set:
    """The approvals engine's 'expired' meta from the reader's notes: 'licence' / 'vehicle_registration'."""
    out = set()
    for w in warnings or []:
        w = str(w)
        if w.startswith(f"{REVIEW_PREFIX} the driving licence expired"):
            out.add("licence")
        elif w.startswith(f"{REVIEW_PREFIX} the vehicle licence (mulkiya) expired"):
            out.add("vehicle_registration")
    return out


def person_name(r: dict | None) -> str:
    """The driver's name the reader saw on a licence or an Emirates ID (upper case), or ''."""
    if not r:
        return ""
    n = r.get("licence_name") or r.get("eid_name") or ""
    words = re.sub(r"[^A-Za-z .'-]", " ", n).split()
    return " ".join(words).upper() if len(words) >= 2 else ""


def _show(r: dict) -> str:
    return " ".join(x for x in (r["plate_emirate"], r["plate_code"], r["plate_number"]) if x)
