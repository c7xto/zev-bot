"""The draft PDF: 2 pages, layout anchors, card slots, page-1 photo, EMPTY signature boxes (synthetic)."""
from __future__ import annotations

import json
import re
import unittest

import pymupdf

from zevbot.gatepass import builder, rules
from tests.fixtures.gatepass_synthetic import KEY, GatepassEnv

ITEMS = [{"name": "ledger 1.7", "quantity": "680"}, {"name": "scrap rebar (quantity not stated)", "quantity": "not stated"},
         {"name": "forklift"}]
PHOTOS = ["truck_blurry.jpg", "truck_sharp.jpg", "truck_sharp_again.jpg", "extra1.jpg", "card_photo.jpg"]


def inside(rect, box, tol=0.5) -> bool:
    return rect[0] >= box[0] - tol and rect[1] >= box[1] - tol and rect[2] <= box[2] + tol and rect[3] <= box[3] + tol


def overlaps(rect, box) -> bool:
    return not (rect[2] <= box[0] or rect[0] >= box[2] or rect[3] <= box[1] or rect[1] >= box[3])


class TestMaterialExitPdf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = GatepassEnv()
        cls.env.ocr.register(cls.env.photo("truck_sharp.jpg"), [("DUBAI", 0.9), ("Z 9OOO1", 0.92)])
        cls.res = cls.env.service().prepare({"photo_ids": PHOTOS, "items": ITEMS}, KEY)
        cls.pdf_path = cls.env.out_dir / KEY / f"{cls.res['draft_id']}.pdf"
        cls.doc = pymupdf.open(cls.pdf_path)
        cls.text = [pg.get_text() for pg in cls.doc]

    @classmethod
    def tearDownClass(cls):
        cls.doc.close()
        cls.env.close()

    def test_draft_ready_two_pages(self):
        self.assertEqual(self.res["status"], "draft_ready", self.res)
        self.assertEqual(self.doc.page_count, 2)
        self.assertEqual(self.doc[0].rect.width, builder.PAGE_W)          # A4 landscape

    def test_form_fields_present(self):
        t = self.text[0]
        for s in ("MATERIAL EXIT PASS", "CONTRACTOR NAME: SYNTHETIC CONTRACTOR LLC", "SCOPE OF WORKS: SYNTHETIC PROJECT",
                  "VEHICLE REGISTRATION", "TYPE OF VEHICLE", "DRIVER NAME", "CONTACT NUMBER", "DUBAI-Z-90001",
                  "TEST TRUCK", "ALPHA TESTER", "000 000 0001", "MATERIAL DESCRIPTION",
                  "DESCRIPTION WITH QUANTITY (ATTACH PHOTO ALSO)", "REASON", "FINISH AGREEMENT", "STAMP (CONTRACTOR)",
                  "APPROVED BY CLIENT", "COORDINATOR PLACEHOLDER", "CONSULTANT PLACEHOLDER",
                  "TO BE FILLED BY SECURITY OUT POST", "CHECKED BY (NAME)", "TIME OUT",
                  f"PASS NO. {self.res['draft_id']}", "09/11/2026"):
            self.assertIn(s, t)
        self.assertEqual(t.count("09/11/2026"), 2)                         # legacy: date in both date cells
        self.assertIn(f"PASS NO. {self.res['draft_id']}", self.text[1])

    def test_item_lines_and_blank_quantity(self):
        t = self.text[0]
        self.assertIn("1) Ledger (1.70m): 680", t)
        self.assertRegex(t, r"2\) Scrap rebar\s*\n")                       # item name only, quantity left empty
        self.assertRegex(t, r"3\) Forklift\s*\n")

    def test_never_quantity_not_stated_in_pdf(self):
        for t in self.text:
            self.assertFalse(rules.contains_banned(t), t)
            self.assertNotRegex(t.lower(), r"not\s+stated|no\s+quantity|1 truck load|1 no\.")

    def test_signature_anchors_present_and_boxes_empty(self):
        t = self.text[0]
        for a in builder.ANCHORS:
            self.assertIn(a, t)
            self.assertTrue(self.doc[0].search_for(a), a)
        for info in self.doc[0].get_image_info():                         # the approval block is on page 1
            self.assertFalse(overlaps(info["bbox"], builder.APPROVAL_AREA), info["bbox"])
            for box in builder.SIGNATURE_BOXES.values():
                self.assertFalse(overlaps(info["bbox"], box))
        sig_row = pymupdf.Rect(builder.X[1], builder.SIG_Y, builder.X[3], builder.DATE_Y)
        self.assertEqual(self.doc[0].get_text(clip=sig_row).strip(), "")   # no text in the signature cells either

    def test_page1_has_exactly_the_best_photo(self):
        imgs = self.doc[0].get_image_info()
        self.assertEqual(len(imgs), 1)
        self.assertTrue(inside(imgs[0]["bbox"], builder.PHOTO_BOX))
        self.assertEqual((imgs[0]["width"], imgs[0]["height"]), (1200, 900))   # truck_sharp.jpg, not the blurry one
        self.assertEqual(self.res["summary"]["photos"]["page1"], "truck_sharp.jpg")

    def test_card_slots_filled(self):
        imgs = self.doc[1].get_image_info()
        for face, box in builder.card_slots().items():
            hits = [i for i in imgs if inside(i["bbox"], box)]
            self.assertEqual(len(hits), 1, face)
        self.assertNotIn("MISSING", self.text[1])
        self.assertEqual(self.res["summary"]["cards"], "6 of 6")

    def test_other_photos_on_page2_once_card_photo_never(self):
        imgs = self.doc[1].get_image_info()
        extras = [i for i in imgs if i["bbox"][1] >= builder.GRID_Y0 + 2 * builder.GRID_ROW - 1]
        self.assertEqual(sorted((i["width"], i["height"]) for i in extras), [(900, 700), (1000, 750)])
        self.assertEqual(self.res["summary"]["photos"]["page2"], ["extra1.jpg", "truck_blurry.jpg"])
        sizes = [(i["width"], i["height"]) for pg in self.doc for i in pg.get_image_info()]
        self.assertEqual(sizes.count((1200, 900)), 1)                       # the resent copy is not repeated
        self.assertNotIn((1300, 820), sizes)                                 # the card photo is not a truck photo

    def test_file_name_and_metadata(self):
        self.assertRegex(self.pdf_path.name, r"^GP-\d+\.pdf$")
        self.assertEqual(self.pdf_path.parent.name, KEY)
        meta = json.loads(self.pdf_path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertFalse(meta["signed"])
        self.assertEqual(meta["pages"], 2)
        self.assertNotIn("000 000 0001", json.dumps(meta))
        self.assertEqual(meta["sha256"], rules.sha256_file(self.pdf_path))

    def test_missing_faces_are_labelled_not_filled(self):
        res = self.env.service().prepare({"driver_name": "golf partial", "items": ["blocks"]}, KEY)
        with pymupdf.open(self.env.out_dir / KEY / f"{res['draft_id']}.pdf") as doc:
            t = doc[1].get_text()
            imgs = doc[1].get_image_info()
        self.assertIn("DRIVING LICENCE - BACK", t)                      # a face never sent: a labelled grey "not provided" tile
        self.assertIn("VEHICLE LICENCE - BACK", t)
        self.assertEqual(t.count("not provided"), 2)
        self.assertNotIn("MISSING", t)                                  # never a raw "[DL BACK MISSING]" placeholder
        self.assertEqual(len(imgs), 4)
        self.assertIn("Card faces not on file: dl back, vl back", res["warnings"])      # log only, never in the chat


class TestGateAccessPdf(unittest.TestCase):
    def test_access_pass_layout(self):
        with GatepassEnv() as env:
            res = env.service().access_prepare({"plate": "dxb z 90001", "applied_for": "site delivery"}, KEY)
            self.assertEqual(res["status"], "draft_ready", res)
            with pymupdf.open(env.out_dir / KEY / f"{res['draft_id']}.pdf") as doc:
                self.assertEqual(doc.page_count, 2)
                t0, t1 = doc[0].get_text(), doc[1].get_text()
                self.assertEqual(doc[0].get_image_info(), [])               # application page: no images at all
                imgs = doc[1].get_image_info()
            for s in ("ACCESS PASS REQUEST APPLICATION", "DESIGNATION", "DRIVER", "APPLIED BY", "APPROVED BY CM",
                      "APPROVED BY CONSULTANT", "SIGNATURE:", "APPLICANT PLACEHOLDER", "site delivery", "DUBAI", "90001"):
                self.assertIn(s, t0)
            self.assertEqual(t0.count("09/11/2026"), 3)                       # legacy: same date in all three cells
            self.assertIn("GATEPASS - ALPHA TESTER", t1)
            for face, box in builder.access_card_slots().items():
                self.assertEqual(len([i for i in imgs if inside(i["bbox"], box)]), 1, face)

    def test_render_has_no_signature_source(self):
        from pathlib import Path
        text = Path(builder.__file__).read_text(encoding="utf-8")
        self.assertFalse(re.search(r"sig(nature)?_?\w*\.png|signatures/", text, re.I))


if __name__ == "__main__":
    unittest.main()
