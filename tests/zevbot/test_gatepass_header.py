"""Gate pass header (owner request, TEST-44): both logos on one vertical centre line, flush with the table's
left / right edges, the title centred across the table on the same line and never over a logo. Synthetic logos
(plain coloured PNGs) only."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import pymupdf
from PIL import Image

from zevbot.gatepass import builder as B


def _png(path, size, colour):
    Image.new("RGB", size, colour).save(path)
    return str(path)


class HeaderCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gp-header-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.s = {"logo_left": _png(self.tmp / "left.png", (600, 110), (10, 10, 10)),      # a wide word mark
                  "logo_right": _png(self.tmp / "right.png", (300, 240), (60, 60, 60))}    # a near-square mark

    @staticmethod
    def _page1(data):
        doc = pymupdf.open(stream=data, filetype="pdf")
        return doc, doc[0]

    def _check(self, data, l, r, title):
        doc, p = self._page1(data)
        try:
            boxes = sorted((p.get_image_bbox(i) for i in p.get_images(full=True)), key=lambda b: b.x0)
            self.assertEqual(len(boxes), 2)
            left, right = boxes
            self.assertAlmostEqual((left.y0 + left.y1) / 2, (right.y0 + right.y1) / 2, delta=1)    # one centre line
            self.assertAlmostEqual(left.x0, l, delta=1)                                           # flush with L
            self.assertAlmostEqual(right.x1, r, delta=1)                                          # flush with R
            words = [w for w in p.get_text("words") if w[3] < 100 and w[1] > 40 and w[4] in title.split()]
            x0, x1 = min(w[0] for w in words), max(w[2] for w in words)
            self.assertAlmostEqual((x0 + x1) / 2, (l + r) / 2, delta=2)                           # centred on the table
            self.assertGreater(x0, left.x1)                                                       # never over a logo
            self.assertLess(x1, right.x0)
            cy = (left.y0 + left.y1) / 2
            span = [s for b in p.get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]
                    if s["text"].strip() == title]
            self.assertTrue(span)
            cap_mid = span[0]["origin"][1] - B.CAP * span[0]["size"] / 2
            self.assertAlmostEqual(cap_mid, cy, delta=1)                                          # caps on that line
        finally:
            doc.close()

    def test_material_exit_pass(self):
        data = B.material_exit_pdf({"pass_no": "TEST-1", "date": "15/11/2026", "lines": ["x"], "reason": "R",
                                    "page1_photo": None}, self.s)
        self._check(data, B.L, B.R, "MATERIAL EXIT PASS")

    def test_access_pass_uses_its_own_table_edges(self):
        data = B.gate_access_pdf({"pass_no": "TEST-2", "date": "15/11/2026", "people": [{"name": "P", "cards": {}}]},
                                 self.s)
        self._check(data, B.L, B.L + sum(w for _, w in B.ACCESS_COLS), "ACCESS PASS")

    def test_a_long_title_shrinks_instead_of_reaching_a_logo(self):
        title = "MATERIAL EXIT AND RETURN PASS FOR SITE"
        lay = B.header_layout(title, self.s)
        x, _, size = lay["title"]
        self.assertLess(size, B.TITLE_SIZE)
        self.assertGreaterEqual(x, lay["left"][1].x1 + B.TITLE_GAP - 0.5)
        self.assertLessEqual(x + B._w(title, size, True), lay["right"][1].x0 - B.TITLE_GAP + 0.5)
        self.assertAlmostEqual(x + B._w(title, size, True) / 2, (B.L + B.R) / 2, delta=0.5)

    def test_no_logo_files_use_the_brand_text_on_the_same_line(self):
        s = {"brand_left_text": "LEFTCO", "brand_right_text": "RIGHTCO"}
        lay = B.header_layout("MATERIAL EXIT PASS", s)
        (lx, ly, ls, _), (rx, ry, rs, _) = lay["left"][1], lay["right"][1]
        self.assertAlmostEqual(lx, B.L)
        self.assertAlmostEqual(rx + B._w("RIGHTCO", rs, True), B.R)
        for y, size in ((ly, ls), (ry, rs), (lay["title"][1], lay["title"][2])):
            self.assertAlmostEqual(y - B.CAP * size / 2, B.HEADER_CY, delta=0.01)


if __name__ == "__main__":
    unittest.main()
