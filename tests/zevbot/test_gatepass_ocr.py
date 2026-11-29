"""Plate OCR behind read_plates(): fake engine for the logic, one optional smoke test on the real engine."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from zevbot.gatepass import ocr, rules
from tests.fixtures.gatepass_synthetic import FakeOCR, card_image, truck_photo


class TestReadPlatesFake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gp_ocr_"))
        self.truck = self.tmp / "truck.jpg"
        truck_photo(self.truck, (2200, 1650))            # downscaled to 1100 px before OCR
        self.engine = FakeOCR()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_interface_confidence_and_order(self):
        self.engine.register(self.truck, [("DUBAI Z 9OOO1", 0.91), ("LONG VEHICLE", 0.97), ("4567", 0.40),
                                          ("050 000 0000 CALL", 0.95)])
        out = ocr.read_plates(self.truck, engine=self.engine)
        self.assertEqual([o["text"] for o in out], ["DUBAI Z 9OOO1", "050 000 0000 CALL"])   # 0.40 rejected
        self.assertEqual(set(out[0]), {"text", "confidence", "box"})
        self.assertEqual(out[0]["confidence"], 0.91)
        x0, y0, x1, y1 = out[0]["box"]
        self.assertEqual((x0, y0), (20, 20))                                 # boxes back in original pixels
        self.assertGreater(x1, x0)

    def test_min_confidence_is_configurable(self):
        self.engine.register(self.truck, [("90001", 0.6)])
        self.assertEqual(ocr.read_plates(self.truck, engine=self.engine, min_confidence=0.7), [])
        self.assertEqual(len(ocr.read_plates(self.truck, engine=self.engine)), 1)

    def test_card_photo_gives_no_plate(self):
        card = self.tmp / "card.jpg"
        card_image(card, "X", size=(1300, 820))
        self.engine.register(card, [("UNITED ARAB EMIRATES", 0.9), ("DRIVING LICENCE", 0.9), ("90001", 0.99)])
        self.assertEqual(ocr.read_plates(card, engine=self.engine), [])

    def test_arabic_digits(self):
        self.engine.register(self.truck, [("٩٠٠٠١", 0.9)])
        self.assertEqual(ocr.read_plates(self.truck, engine=self.engine)[0]["text"], "90001")

    def test_photo_not_modified(self):
        before = rules.sha256_file(self.truck)
        self.engine.register(self.truck, [("90001", 0.9)])
        ocr.read_plates(self.truck, engine=self.engine)
        self.assertEqual(before, rules.sha256_file(self.truck))

    def test_unavailable_engine_is_reported(self):
        saved = list(ocr._engine)
        try:
            ocr._engine.clear()
            import builtins
            real = builtins.__import__

            def no_rapid(name, *a, **k):
                if name.startswith("rapidocr"):
                    raise ImportError(name)
                return real(name, *a, **k)
            builtins.__import__ = no_rapid
            try:
                with self.assertRaises(ocr.OCRUnavailable):
                    ocr.get_engine()
            finally:
                builtins.__import__ = real
        finally:
            ocr._engine[:] = saved


@unittest.skipUnless(ocr.available(), "RapidOCR engine not available on this machine")
class TestRealEngineSmoke(unittest.TestCase):
    """Optional: draws a synthetic plate with Pillow and reads it with the installed RapidOCR."""

    def test_reads_synthetic_plate(self):
        tmp = Path(tempfile.mkdtemp(prefix="gp_ocr_real_"))
        try:
            p = tmp / "plate.png"
            im = Image.new("RGB", (900, 300), "white")
            d = ImageDraw.Draw(im)
            try:
                font = ImageFont.truetype("arial.ttf", 150)
            except OSError:
                font = ImageFont.load_default(size=150)
            d.text((60, 70), "Z 90001", fill="black", font=font)
            im.save(p)
            out = ocr.read_plates(p)
            self.assertTrue(any("90001" in o["text"].replace(" ", "") for o in out), out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
