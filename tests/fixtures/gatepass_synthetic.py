"""SYNTHETIC gate pass fixtures: invented drivers, invented plates, Pillow-made cards and truck photos.

Nothing here comes from a real registry. Names are phonetic-alphabet placeholders, plates use the 9000x
series, contacts are all zeros. A fake OCR engine stands in for RapidOCR.
"""
from __future__ import annotations

import datetime as _dt
import json
import random
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from zevbot.gatepass import ocr
from zevbot.gatepass.registry import FACES

KEY = "a" * 32            # requester keys are keyed hashes: 32 hex chars
OTHER_KEY = "b" * 32
TODAY = _dt.date(2026, 11, 9)
ALL_VALID = {"dl": "01/01/2030", "eid": "01/01/2030", "vl": "01/01/2030"}

DRIVERS = {
    "ALPHA TESTER": {"name": "ALPHA TESTER", "aliases": ["ALFA"], "plate": "DUBAI-Z-90001", "vehicle_type": "TEST TRUCK",
                     "contact": "000 000 0001", "family": "equipment", "passes": 3, "first_pass": "2026-05-01",
                     "last_pass": "2026-10-20", "last_lines": ["Test item: 1"],
                     "plates_seen": [{"plate": "DUBAI-Z-90001", "last_seen": "2026-10-20"}], "flags": [],
                     "has_cards": "all", "faces_stored": list(FACES), "faces_missing": [], "cards_lowres": False,
                     "expiry": dict(ALL_VALID), "name_on_cards": "ALPHA TESTER", "vehicle_owner": "OWNER PLACEHOLDER"},
    "BRAVO SAMPLE": {"name": "BRAVO SAMPLE", "aliases": [], "plate": "SHARJAH-7-90002", "vehicle_type": "TEST FLATBED",
                     "contact": "000 000 0002", "passes": 1, "last_pass": "2026-09-01", "has_cards": "all",
                     "expiry": dict(ALL_VALID)},
    "CHARLIE DEMO": {"name": "CHARLIE DEMO", "aliases": ["CHUCK"], "plate": "SHARJAH-7-90002", "vehicle_type": "TEST FLATBED",
                     "contact": "000 000 0003", "passes": 2, "last_pass": "2026-10-15", "has_cards": "all",
                     "flags": ["PLATE_SHARED_WITH: BRAVO SAMPLE"], "expiry": dict(ALL_VALID)},
    "DELTA EXAMPLE": {"name": "DELTA EXAMPLE", "plate": "DUBAI-90003", "vehicle_type": "TEST PICKUP",
                      "contact": "000 000 0004", "last_pass": "2026-08-01", "expiry": dict(ALL_VALID)},
    "ECHO PLACEHOLDER": {"name": "ECHO PLACEHOLDER", "plate": "SHARJAH-90003", "vehicle_type": "TEST PICKUP",
                         "contact": "000 000 0005", "last_pass": "2026-08-02", "expiry": dict(ALL_VALID)},
    "FOXTROT EXPIRED": {"name": "FOXTROT EXPIRED", "plate": "AJMAN-B-90004", "vehicle_type": "TEST CRANE",
                        "contact": "000 000 0006", "last_pass": "2026-07-01", "has_cards": "all",
                        "expiry": {"dl": "01/01/2026", "eid": "01/01/2030", "vl": "15/11/2026"}},
    "GOLF PARTIAL": {"name": "GOLF PARTIAL", "plate": "DUBAI-Q-90005", "vehicle_type": "TEST TRUCK",
                     "contact": "000 000 0007", "last_pass": "2026-06-01", "has_cards": "partial",
                     "faces_missing": ["dl_back", "vl_back"], "cards_lowres": True,
                     "flags": ["CARDS: missing dl_back, vl_back", "MULTIPLE_PLATES_SEEN - confirm"], "expiry": {}},
    "HOTEL ONE": {"name": "HOTEL ONE", "aliases": ["HOTEL"], "plate": "DUBAI-H-90007", "vehicle_type": "TEST VAN",
                  "contact": "000 000 0008", "expiry": dict(ALL_VALID)},
    "HOTEL TWO": {"name": "HOTEL TWO", "aliases": ["HOTEL"], "plate": "DUBAI-H-90008", "vehicle_type": "TEST VAN",
                  "contact": "000 000 0009", "expiry": dict(ALL_VALID)},
    "INDIA TIE": {"name": "INDIA TIE", "plate": "DUBAI-K-90006", "vehicle_type": "TEST VAN", "contact": "000 000 0010",
                  "last_pass": "2026-10-01", "expiry": dict(ALL_VALID)},
    "JULIET TIE": {"name": "JULIET TIE", "plate": "DUBAI-K-90006", "vehicle_type": "TEST VAN", "contact": "000 000 0011",
                   "last_pass": "2026-10-01", "expiry": dict(ALL_VALID)},
    "KILO OLDPLATE": {"name": "KILO OLDPLATE", "plate": "DUBAI-M-90010", "vehicle_type": "TEST TRUCK",
                      "contact": "000 000 0012", "last_pass": "2026-10-05",
                      "plates_seen": [{"plate": "DUBAI-M-90009", "last_seen": "2026-05-01"}], "expiry": dict(ALL_VALID)},
}
HISTORY = [
    {"file": "synthetic-1.pdf", "plate": "DUBAI-Z-90001", "vtype": "TEST TRUCK", "driver": "ALPHA TESTER",
     "contact": "000 000 0001", "material": "Test item: 1", "reason": "FINISH AGREEMENT", "coord": "PLACEHOLDER",
     "date": "2026-10-20", "imgs": 7, "mtime": 1800000000.0},
]
CARD_DRIVERS = {"ALPHA TESTER": FACES, "CHARLIE DEMO": FACES, "BRAVO SAMPLE": FACES, "FOXTROT EXPIRED": FACES,
                "GOLF PARTIAL": ("dl_front", "eid_front", "vl_front", "eid_back")}
CONTACTS = [d["contact"] for d in DRIVERS.values()]
PERSONAL_STRINGS = ([d["name"] for d in DRIVERS.values()] + [d["plate"] for d in DRIVERS.values()] + CONTACTS
                    + ["90001", "90002", "90003", "90004", "90005", "OWNER PLACEHOLDER"])


def card_image(path: Path, label: str, size=(856, 540)):
    im = Image.new("RGB", size, (235, 240, 250))
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, size[0] - 10, size[1] - 10], outline=(30, 60, 120), width=6)
    d.text((40, 40), "SYNTHETIC CARD", fill=(30, 60, 120))
    d.text((40, 90), label, fill=(0, 0, 0))
    im.save(path, "JPEG", quality=85)


def truck_photo(path: Path, size, sharp=True, seed=1, brightness=1.0):
    rnd = random.Random(seed)
    im = Image.new("RGB", size, (int(120 * brightness), int(130 * brightness), int(110 * brightness)))
    d = ImageDraw.Draw(im)
    for _ in range(400 if sharp else 40):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        c = tuple(int(rnd.randrange(256) * brightness) for _ in range(3))
        d.rectangle([x, y, x + rnd.randrange(4, 40), y + rnd.randrange(4, 40)], fill=c)
    if not sharp:
        im = im.filter(ImageFilter.GaussianBlur(12))
    im.save(path, "JPEG", quality=90)


class FakeOCR:
    """Stands in for RapidOCR: answers by the (downscaled) image shape registered for each photo."""

    def __init__(self):
        self.by_shape = {}
        self.calls = 0

    def register(self, path, lines):
        arr, _ = ocr._load(path)
        self.by_shape[arr.shape[:2]] = lines

    def __call__(self, arr):
        self.calls += 1
        out = []
        for i, (text, conf) in enumerate(self.by_shape.get(arr.shape[:2], [])):
            h = 80 - i * 10
            out.append([[[10, 10 + i * 100], [300, 10 + i * 100], [300, 10 + i * 100 + h], [10, 10 + i * 100 + h]], text, conf])
        return out, 0.01


class UnavailableOCR:
    def __call__(self, arr):
        raise ocr.OCRUnavailable("no engine")


class GatepassEnv:
    """A complete synthetic setup in a temp folder. Call close() (or use as a context manager)."""

    def __init__(self, **overrides):
        self.root = Path(tempfile.mkdtemp(prefix="gp_synth_"))
        self.registry_dir, self.cards_dir = self.root / "registry", self.root / "cards"
        self.out_dir, self.work_dir = self.root / "out", self.root / "work"
        self.ledger_path = self.root / "state" / "ledger.json"
        for d in (self.registry_dir, self.cards_dir, self.out_dir, self.work_dir / KEY, self.work_dir / OTHER_KEY):
            d.mkdir(parents=True, exist_ok=True)
        (self.registry_dir / "drivers.json").write_text(json.dumps(DRIVERS, indent=1), encoding="utf-8")
        (self.registry_dir / "history_passes.json").write_text(json.dumps(HISTORY, indent=1), encoding="utf-8")
        for key, faces in CARD_DRIVERS.items():
            (self.cards_dir / key).mkdir()
            for f in faces:
                card_image(self.cards_dir / key / f"{f}.jpg", f"{f.upper()} PLACEHOLDER")
        w = self.work_dir / KEY
        truck_photo(w / "truck_sharp.jpg", (1200, 900), sharp=True, seed=1)
        truck_photo(w / "truck_blurry.jpg", (1000, 750), sharp=False, seed=2, brightness=0.4)
        shutil.copyfile(w / "truck_sharp.jpg", w / "truck_sharp_again.jpg")
        for i, size in enumerate([(900, 700), (800, 600), (700, 520), (640, 480)], 1):
            truck_photo(w / f"extra{i}.jpg", size, sharp=False, seed=10 + i, brightness=0.6)
        card_image(w / "card_photo.jpg", "DRIVING LICENCE", size=(1300, 820))
        truck_photo(self.work_dir / OTHER_KEY / "theirs.jpg", (600, 450), seed=99)
        self.cfg = {"gatepass": {
            "registry_dir": str(self.registry_dir), "cards_dir": str(self.cards_dir), "out_dir": str(self.out_dir),
            "work_dir": str(self.work_dir), "ledger_path": str(self.ledger_path), "number_start": 500000,
            "number_block": 100, "contractor_name": "SYNTHETIC CONTRACTOR LLC", "scope_of_works": "SYNTHETIC PROJECT",
            "coordinator_name": "COORDINATOR PLACEHOLDER", "consultant_name": "CONSULTANT PLACEHOLDER",
            "applied_by": "APPLICANT PLACEHOLDER", "doc_read": False, "material_read": False, **overrides}}   # vision reads: own tests
        self.ocr = FakeOCR()
        self.ocr.register(w / "card_photo.jpg", [("UNITED ARAB EMIRATES", 0.95), ("DRIVING LICENCE", 0.93),
                                                 ("90001", 0.99), ("EXPIRY", 0.9)])

    def photo(self, name, key=KEY) -> Path:
        return self.work_dir / key / name

    def service(self, **kw):
        from zevbot.gatepass.service import GatepassService
        kw.setdefault("ocr_engine", self.ocr)
        kw.setdefault("today", lambda: TODAY)
        kw.setdefault("clock", lambda: 1_800_000_000.0)
        return GatepassService(self.cfg, **kw)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
