"""The gate pass PDFs draw exactly as before the layout numbers moved to the form template.

tests/fixtures/gatepass_form_golden.json holds the page content streams (the drawing operations: lines, boxes, colours,
text with font, size and position, picture placements) of synthetic passes, rendered by the builder BEFORE the move,
under the demo profile. Content streams hold no timestamp and no document ID. Re-capture only when the form is changed
on purpose: `python -m tests.zevbot.test_gatepass_form_golden --capture`. Synthetic data only.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf
from PIL import Image

from zevbot import profile as P
from zevbot.gatepass import builder as B

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests" / "fixtures" / "gatepass_form_golden.json"
FACES = ("dl_front", "dl_back", "eid_front", "eid_back", "vl_front", "vl_back")


def _picture(folder: Path, name: str, size, colour) -> str:
    p = folder / name
    Image.new("RGB", size, colour).save(p, "PNG")
    return str(p)


def _cases(folder: Path) -> dict:
    cards = {f: _picture(folder, f"{f}.png", (428, 270), (20 * i, 100, 200 - 20 * i)) for i, f in enumerate(FACES)}
    photos = [_picture(folder, f"photo{i}.png", (640, 480), (200, 40 * i, 40)) for i in range(3)]
    both = _picture(folder, "both.png", (428, 540), (10, 10, 10))
    left = _picture(folder, "left.png", (600, 100), (0, 120, 0))
    right = _picture(folder, "right.png", (300, 220), (0, 0, 120))
    text = {"brand_left_text": "SYNTHETIC ONE", "brand_right_text": "SYNTHETIC TWO", "logo_left": "", "logo_right": "",
            "contractor_name": "ALPHA CONTRACTING", "scope_of_works": "SYNTHETIC WORKS", "coordinator_name": "BRAVO",
            "consultant_name": "CHARLIE", "applied_by": "DELTA"}
    logos = {**text, "logo_left": left, "logo_right": right,
             "contractor_name": "A VERY LONG SYNTHETIC CONTRACTOR NAME THAT HAS TO SHRINK TO FIT ITS CELL " * 2}
    base = {"pass_no": "TEST-1", "date": "01/01/2030", "plate": "DUBAI A 90001", "vehicle_type": "PICKUP",
            "driver_name": "ECHO FOXTROT", "contact": "0000000000", "reason": "FINISH AGREEMENT"}
    line = "SYNTHETIC MATERIAL ITEM WITH A LONG ENOUGH NAME TO WRAP INSIDE THE DESCRIPTION CELL"
    exit_cases = {
        "exit_text_brand_all_cards": ({**base, "lines": ["1) Wood: 5", "2) Pipe: 3"], "page1_photo": photos[0],
                                       "cards": cards, "page2_photos": photos}, text),
        "exit_logos_no_photo": ({**base, "lines": [f"{i}) {line}" for i in range(1, 6)], "reason":
                                 "A LONG SYNTHETIC REASON THAT WRAPS ON MORE THAN ONE LINE", "cards": {},
                                 "page2_photos": []}, logos),
        "exit_two_photos_shared_card": ({**base, "lines": [line] * 14, "cards": {"dl_front": both, "dl_back": both,
                                         "eid_front": cards["eid_front"], "vl_front": cards["eid_front"]},
                                         "page2_photos": photos[:2],
                                         "card_crops": {cards["eid_front"]: (0, 0, 300, 200)}}, text),
        "exit_one_extra_empty": ({**base, "lines": [], "reason": "", "page2_photos": photos[:1]}, text),
        "exit_seven_lines": ({**base, "lines": [f"item {i}" for i in range(7)]}, text),
        "exit_nine_lines": ({**base, "lines": [f"item {i}" for i in range(9)]}, text),
    }
    person = {"name": "GOLF HOTEL", "designation": "DRIVER", "contact": "0000000000", "emirate": "DUBAI",
              "plate_code": "A", "plate_number": "90002", "vehicle_type": "PICKUP", "make": "MAKE", "model": "MODEL",
              "colour": "WHITE", "applied_for": "NEW"}
    access_cases = {
        "access_two_people": ({"pass_no": "TEST-2", "date": "01/01/2030", "people": [
            {**person, "cards": cards}, {**person, "name": "INDIA JULIETT", "cards": {"dl_front": cards["dl_front"]}}]},
            text),
        "access_six_people_logos": ({"pass_no": "TEST-3", "date": "01/01/2030", "people": [person] * 6}, logos),
        "access_nobody": ({"pass_no": "TEST-4", "date": "", "people": []}, text),
    }
    return {**{k: (B.material_exit_pdf, v) for k, v in exit_cases.items()},
            **{k: (B.gate_access_pdf, v) for k, v in access_cases.items()}}


def _drawing(data: bytes) -> list[dict]:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return [{"size": [round(page.rect.width, 3), round(page.rect.height, 3)],
                 "ops": page.read_contents().decode("latin-1")} for page in doc]


def _round(v):
    if isinstance(v, (list, tuple)):
        return [_round(x) for x in v]
    if isinstance(v, dict):
        return {k: _round(x) for k, x in v.items()}
    return round(v, 4) if isinstance(v, float) else v


def snapshot() -> dict:
    with tempfile.TemporaryDirectory() as td:
        pdfs = {name: _drawing(fn(*args)) for name, (fn, args) in _cases(Path(td)).items()}
    boxes = {n: getattr(B, n) for n in ("PAGE_W", "PAGE_H", "X", "L", "R", "ROW_BODY", "APPROVAL_TOP", "NAME_Y", "SIG_Y",
                                        "DATE_Y", "APPROVAL_BOTTOM", "PHOTO_BOX", "SIGNATURE_BOXES", "APPROVAL_AREA",
                                        "CARD_W", "CARD_H", "GRID_X0", "GRID_Y0", "GRID_COL", "GRID_ROW", "CELL_PAD",
                                        "LABEL_H", "ACCESS_ROWS", "ACCESS_SIGNATURE_BOXES", "HEADER_CY",
                                        "LOGO_LEFT_MAX", "LOGO_RIGHT_MAX", "TITLE_SIZE", "TITLE_MIN", "TITLE_GAP")}
    boxes.update(card_slots=B.card_slots(), access_card_slots=B.access_card_slots(),
                 extra_slots=[B.extra_slots(n) for n in range(5)],
                 colours=[B.GREEN, B.ORANGE, B.NAVY, B.GREY])
    return json.loads(json.dumps({"boxes": _round(boxes), "pdfs": pdfs}))


@unittest.skipUnless(P.active().name == "demo", "the golden file holds the demo profile's form wording")
class FormDrawsAsBefore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.want = json.loads(GOLDEN.read_text(encoding="utf-8"))
        cls.got = snapshot()

    def test_boxes_and_exported_numbers(self):
        self.assertEqual(self.got["boxes"], self.want["boxes"])

    def test_every_page_draws_the_same_operations(self):
        self.assertEqual(sorted(self.got["pdfs"]), sorted(self.want["pdfs"]))
        for name, pages in self.want["pdfs"].items():
            self.assertEqual(len(self.got["pdfs"][name]), len(pages), name)
            for n, (got, want) in enumerate(zip(self.got["pdfs"][name], pages), 1):
                with self.subTest(case=name, page=n):
                    self.assertEqual(got["size"], want["size"])
                    self.assertEqual(got["ops"].splitlines(), want["ops"].splitlines())


class FormTemplate(unittest.TestCase):
    """The profile key `form_template`: absent -> the shipped file; present -> a complete file in the profile folder."""

    def _profile(self, folder: str, template=None, key="templates/gatepass_form.json"):
        data = {} if template is None else {"form_template": key}
        if template is not None and key.startswith("templates/"):
            (Path(folder) / "templates").mkdir()
            (Path(folder) / key).write_text(template, encoding="utf-8")
        return P.Profile("synthetic", Path(folder), data)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.shipped = json.loads(B.DEFAULT_TEMPLATE.read_text(encoding="utf-8"))

    def test_no_key_means_the_shipped_template(self):
        got = B.load_template(self._profile(self.tmp.name))
        self.assertEqual(got.get("material_exit.columns"), tuple(self.shipped["material_exit"]["columns"]))

    def test_a_profile_template_wins(self):
        self.shipped["frame"]["width"] = 5
        got = B.load_template(self._profile(self.tmp.name, json.dumps(self.shipped)))
        self.assertEqual(got.get("frame.width"), 5)

    def test_a_half_written_or_unreadable_template_fails_at_load(self):
        del self.shipped["access"]["sign"]["date_y"]
        short = json.loads(B.DEFAULT_TEMPLATE.read_text(encoding="utf-8"))
        short["material_exit"]["columns"] = [72, 278]
        words = json.loads(B.DEFAULT_TEMPLATE.read_text(encoding="utf-8"))
        words["frame"]["width"] = "wide"
        for n, text in enumerate((json.dumps(self.shipped), json.dumps(short), json.dumps(words), "{not json")):
            with self.subTest(n), tempfile.TemporaryDirectory() as td, self.assertRaises(P.ProfileError):
                B.load_template(self._profile(td, text))

    def test_the_path_stays_inside_the_profile_folder(self):
        with self.assertRaises(P.ProfileError):
            B.load_template(self._profile(self.tmp.name, "{}", key="../outside.json"))


if __name__ == "__main__":
    if "--capture" in sys.argv:
        snap = snapshot()
        assert snap == snapshot(), "the rendering is not deterministic"
        GOLDEN.write_text(json.dumps(snap, indent=1) + "\n", encoding="utf-8", newline="\n")
        print("captured", sum(len(p) for p in snap["pdfs"].values()), "pages")
    else:
        unittest.main()
