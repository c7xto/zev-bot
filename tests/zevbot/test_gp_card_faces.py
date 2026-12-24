"""GP-1101 (first real gate pass, 20 Nov): card faces told apart (driving licence vs Emirates ID vs mulkiya, front vs back),
every picture once on page 2, no raw placeholders, no internal warnings in the requester's chat, and an album followed by
the material text = ONE draft. Synthetic lines / images only."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pymupdf
from PIL import Image

from zevbot.approvals import engine as E
from zevbot.gatepass import builder, ocr
from zevbot.gatepass.service import _fill_missing_faces

from tests.zevbot.flow_support import FlowCase
from tests.zevbot.gp_texts import MATERIAL, PREPARING
from tests.zevbot.helpers import OWNER


def L(*texts, conf=0.9):
    return [{"text": t, "confidence": conf} for t in texts]


DL_FRONT = L("United Arab Emirates", "Driving License", "License No.", "Place of Issue", "Date of Birth")
DL_BACK = L("Traffic Code No.", "1234567890", "Permitted Vehicles", "Light", "Vehicle", "Give way to ambulance, civil defence",
            "and police vehicles", "UAE")
EID_FRONT = L("UNITED ARAB EMIRATES", "FEDERAL AUTHORITY FOR IDENTITY", "Resident Identity Card", "784-1990-1234567-1")
EID_BACK = L("Card Number", "123456789", "Occupation: Driver", "Employer: Synthetic Co", "Issuing Place: Ajman",
             "ILARE1438745824784199012345670", "9001011M2702250PAK<<<<<<<<<<<2")
MULKIYA = L("UNITED ARAB EMIRATES", "Vehicle License", "Traffic Plate No.", "Reg. Date", "Ins. Exp.", "Policy No.",
            "Vehicle Information", "Chassis No.", "Empty Weight")


class TestCardFaces(unittest.TestCase):
    def test_every_face_is_told_apart(self):
        self.assertEqual(ocr.card_faces(DL_FRONT), {"dl_front"})
        self.assertEqual(ocr.card_faces(DL_BACK), {"dl_back"})              # 'Permitted Vehicles' is no mulkiya
        self.assertEqual(ocr.card_faces(EID_FRONT), {"eid_front"})
        self.assertEqual(ocr.card_faces(EID_BACK), {"eid_back"})            # its MRZ holds the 784 number: still the back
        self.assertEqual(ocr.card_faces(MULKIYA), {"vl_front", "vl_back"})   # both faces in one photo

    def test_one_photo_of_two_cards_gives_both_faces(self):
        self.assertEqual(ocr.card_faces(DL_FRONT + EID_FRONT), {"dl_front", "eid_front"})
        self.assertEqual(ocr.card_faces(DL_BACK + EID_BACK), {"dl_back", "eid_back"})

    def test_a_badly_read_licence_is_still_a_card(self):
        lines = L("FnitedArabEmirates", "Drning Linrase", "123456", "SYNTHETIC NAME", "PAKISTAN", "01-01-2000", "Ajman")
        self.assertEqual(ocr.card_faces(lines), {"dl_front"})
        self.assertTrue(ocr.looks_like_card(lines))                          # it was put on the pass as a truck photo

    def test_a_truck_photo_has_no_faces(self):
        self.assertEqual(ocr.card_faces(L("MIT", "23198", "AJMAN", "Wednesday 20 November")), set())
        self.assertFalse(ocr.looks_like_card(L("MIT", "23198")))


class TestFillFaces(unittest.TestCase):
    def test_each_face_gets_its_own_photo_a_single_photo_beats_a_two_card_photo(self):
        snaps = [(frozenset({"dl_front", "eid_front"}), Path("both_fronts")),
                 (frozenset({"dl_back", "eid_back"}), Path("both_backs")),
                 (frozenset({"dl_back"}), Path("dl_back_alone")),
                 (frozenset({"eid_front"}), Path("eid_front_alone")),
                 (frozenset({"eid_back"}), Path("eid_back_alone")),
                 (frozenset({"vl_front", "vl_back"}), Path("mulkiya")),
                 (frozenset(), Path("unknown"))]
        out, used = _fill_missing_faces({}, snaps)
        self.assertEqual(out, {"dl_front": Path("both_fronts"), "eid_front": Path("eid_front_alone"),
                               "vl_front": Path("mulkiya"), "dl_back": Path("dl_back_alone"),
                               "eid_back": Path("eid_back_alone"), "vl_back": Path("mulkiya")})
        self.assertEqual(used, 6)

    def test_stored_cards_are_never_replaced_and_a_licence_is_never_an_id(self):
        out, used = _fill_missing_faces({"dl_front": Path("stored")}, [(frozenset({"eid_front"}), Path("eid"))])
        self.assertEqual(out, {"dl_front": Path("stored"), "eid_front": Path("eid")})
        self.assertEqual(used, 1)


def _img(path: Path, size, colour):
    Image.new("RGB", size, colour).save(path, "JPEG")
    return path


class TestPage2Layout(unittest.TestCase):
    def build(self, cards, extras=()):
        data = {"pass_no": "GP-1", "date": "20/11/2026", "plate": "X", "vehicle_type": "T", "driver_name": "D",
                "contact": "", "lines": ["Generator"], "reason": "R", "cards": cards, "page1_photo": None,
                "page2_photos": list(extras)}
        with pymupdf.open(stream=builder.material_exit_pdf(data, {}), filetype="pdf") as doc:
            return doc[1].get_text(), doc[1].get_image_info()

    def test_a_mulkiya_photo_of_both_faces_is_placed_once_and_nothing_is_missing(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            m = _img(t / "mulkiya.jpg", (600, 900), "grey")
            cards = {f: _img(t / f"{f}.jpg", (500, 320), (40 + 20 * i, 90, 160)) for i, f in enumerate(
                ["dl_front", "dl_back", "eid_front", "eid_back"])}
            cards.update({"vl_front": m, "vl_back": m})
            text, imgs = self.build(cards, [_img(t / "truck.jpg", (900, 600), "blue")])
            tiles = builder.card_tiles(cards)
        self.assertEqual(len(imgs), 6)                       # 4 cards + the mulkiya ONCE + the truck photo
        self.assertNotIn("MISSING", text)
        self.assertNotIn("not provided", text)
        self.assertIn("VEHICLE LICENCE - FRONT + BACK", text)
        self.assertEqual(len(tiles), 5)

    def test_the_same_picture_saved_twice_or_under_two_faces_is_one_tile(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            a = _img(t / "a.jpg", (400, 300), "red")
            b = t / "b.jpg"
            b.write_bytes(a.read_bytes())                      # the same photo, another file
            tiles = builder.card_tiles({"eid_front": a, "dl_front": b})
        self.assertEqual([x["label"] for x in tiles if x["path"]], ["DRIVING LICENCE + EMIRATES ID - FRONT"])
        self.assertEqual([x["note"] for x in tiles if x["note"] == "in the photo beside"], ["in the photo beside"])

    def test_tiles_never_overlap_and_stay_inside_the_frame(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            cards = {f: _img(t / f"{f}.jpg", (500, 320), "green") for f in ("dl_front", "eid_back")}
            tiles = builder.card_tiles(cards) + [{"box": b} for b in builder.extra_slots(2)]
        for i, a in enumerate(tiles):
            self.assertTrue(46 < a["box"][0] and a["box"][2] < 796 and a["box"][3] < 512, a["box"])
            for b in tiles[i + 1:]:
                x = min(a["box"][2], b["box"][2]) - max(a["box"][0], b["box"][0])
                y = min(a["box"][3], b["box"][3]) - max(a["box"][1], b["box"][1])
                self.assertFalse(x > 0 and y > 0, (a["box"], b["box"]))

    def test_a_face_never_sent_is_a_labelled_grey_tile_not_a_raw_placeholder(self):
        with tempfile.TemporaryDirectory() as t:
            text, imgs = self.build({"dl_front": _img(Path(t) / "d.jpg", (500, 320), "green")})
        self.assertNotIn("MISSING", text)
        self.assertEqual(text.count("not provided"), 5)
        self.assertEqual(len(imgs), 1)


class TestCardCrop(unittest.TestCase):
    def test_frame_follows_the_text_and_never_cuts_it(self):
        lines = [{"text": "t", "confidence": 0.9, "box": [300, 700, 700, 740 + 40 * i]} for i in range(6)]
        f = ocr.card_frame(lines, (900, 1600))
        self.assertTrue(f[0] < 300 and f[1] < 700 and f[2] > 700 and f[3] > 940)     # the text is inside, with a margin
        self.assertLess((f[2] - f[0]) * (f[3] - f[1]), 0.5 * 900 * 1600)             # the empty table is cut away

    def test_no_frame_when_the_text_is_too_little_or_everywhere(self):
        self.assertIsNone(ocr.card_frame(L("a", "b"), (900, 1600)))
        wide = [{"text": "t", "confidence": 0.9, "box": [0, 0, 900, 1600]}] * 5
        self.assertIsNone(ocr.card_frame(wide, (900, 1600)))

    def test_with_the_photo_the_whole_card_is_kept_even_beyond_its_text(self):
        """GP-1101: the licence's emblem (no text) sat outside the text frame and was cut. The card's own edges count."""
        from PIL import ImageDraw
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "card.jpg"
            im = Image.new("RGB", (900, 1600), (150, 150, 152))                     # grey table
            d = ImageDraw.Draw(im)
            d.rounded_rectangle((60, 560, 860, 1060), 30, fill=(236, 232, 225))      # the card
            d.ellipse((700, 600, 830, 730), fill=(200, 170, 60))                      # an emblem, no text
            for i in range(6):                                                        # text only on the left
                d.rectangle((110, 640 + 60 * i, 560, 670 + 60 * i), fill=(30, 30, 30))
            im.save(p, "JPEG", quality=95)
            lines = [{"text": "t", "confidence": 0.9, "box": [110, 640 + 60 * i, 560, 670 + 60 * i]} for i in range(6)]
            f = ocr.card_frame(lines, (900, 1600), p)
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("OpenCV not installed")
        self.assertTrue(f[0] <= 60 and f[1] <= 560 and f[2] >= 860 and f[3] >= 1060, f)    # every edge of the card
        self.assertLess(f[3] - f[1], 700)                                                  # the table is cut away

    def test_the_crop_is_cut_from_the_original_pixels(self):
        with tempfile.TemporaryDirectory() as t:
            p = _img(Path(t) / "c.jpg", (900, 1600), "white")
            full = builder._image_bytes(p)
            cut = builder._image_bytes(p, crop=(100, 500, 800, 1000))
        self.assertEqual(full[1:], (900, 1600))
        self.assertEqual(cut[1:], (700, 500))


class TestNothingInternalInTheChat(unittest.TestCase):
    def test_new_vehicle_new_driver_and_missing_faces_are_not_action_warnings(self):
        warnings = ["New vehicle (not in the register yet)", "New driver (not in the register), name read from the ID card",
                    "Card faces not on file: dl front, dl back", "Missing card faces: dl front", "Please check: item 7"]
        self.assertEqual(E.action_warnings(warnings), ["Please check: item 7"])


class TestAlbumThenMaterial(FlowCase):
    material_grace = 30

    def drafts(self):
        return [f for f, _ in self.transcript(OWNER) if f.endswith(".pdf")]

    def test_album_then_the_material_text_makes_one_draft_and_no_question(self):
        for _ in range(3):
            self.photo(run=False)
        self.settle()                                          # the album closes: nothing is asked yet
        self.assertEqual(self.texts(), [])
        self.say("generator", step=20)                         # typed 20 s later
        self.assertEqual(self.texts(), [PREPARING])           # ONE draft (and the line before it), never "Material needed"
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])
        self.clock.t += 60
        self.p.tick()
        self.assertEqual(self.texts(), [PREPARING])           # the held question was cancelled by the text

    def test_no_material_text_the_question_comes_once_after_the_wait(self):
        for _ in range(3):
            self.photo(run=False)
        self.settle()
        self.p.tick()
        self.assertEqual(self.texts(), [])
        self.clock.t += 31
        self.p.tick()
        self.assertEqual(self.texts(), [MATERIAL])
        self.clock.t += 60
        self.p.tick()
        self.assertEqual(self.texts(), [MATERIAL])             # not repeated
        self.say("Wood, 5 logs")
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])


if __name__ == "__main__":
    unittest.main()
