"""PDFs in a gate pass request (flow v2): pages rendered (max 5) into the sender's gate pass folder and used as
photos, the PDF text used as the material when none was typed, never a PDF outside the sender's folder."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pymupdf
from PIL import Image

from zevbot.gatepass import pdfpages
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.gp_texts import MATERIAL, PHOTOS, PREPARING


def make_pdf(pages=2, text="", seed=1) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        p = doc.new_page(width=400, height=300)
        buf = io.BytesIO()
        Image.new("RGB", (320, 180), (40 + 20 * i + seed, 90, 120)).save(buf, "JPEG")
        p.insert_image(pymupdf.Rect(40, 20, 360, 200), stream=buf.getvalue())
        if text and i == 0:
            p.insert_text((40, 240), text, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


class TestPdfInRequest(FlowCase):
    def staged(self):
        key = self.model.sender_key(OWNER)
        return sorted(p.name for p in (self.gp.work_dir / key).glob("*_p*.jpg"))

    def register_plate(self, data, plate="90001"):
        """The fake OCR reads the plate from the rendered first page."""
        probe = self.tmp / "probe"
        probe.mkdir(exist_ok=True)
        (probe / "x.pdf").write_bytes(data)
        page, _ = pdfpages.render(probe / "x.pdf", probe, f"x{len(list(probe.iterdir()))}")
        self.gp.ocr.register(probe / page[0], [(plate, 0.97)])

    def sidecar(self, n=4):
        return json.loads((self.gp.out_dir / self.model.sender_key(OWNER) / f"TEST-{n}.json").read_text(encoding="utf-8"))

    def test_pdf_with_caption_gives_one_pdf(self):
        data = make_pdf(1, seed=3)
        self.register_plate(data)
        self.pdf(data, caption="gate pass, Wood 5 logs")
        self.assertEqual([f for f, _ in self.transcript()], ["", "TEST-4.pdf"])
        self.assertEqual(self.texts(), [PREPARING])
        self.assertEqual(len(self.staged()), 1, "the page is a photo for the service")

    def test_pdf_only_asks_material_then_builds(self):
        data = make_pdf(2, seed=4)
        self.register_plate(data)
        self.pdf(data)
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("Steel bars 5")
        self.assertEqual(self.sidecar()["items"], ["Steel Bars: 5"])
        self.assertEqual(len(self.staged()), 2)

    def test_pdf_text_supplies_the_material(self):
        data = make_pdf(1, text="Steel Bars 5", seed=5)
        self.register_plate(data)
        self.pdf(data)
        self.assertEqual(self.texts(), [PREPARING], "no material question: the PDF had it")
        self.assertIn("Steel Bars", self.sidecar()["items"][0])

    def test_multi_page_pdf_capped_at_five(self):
        self.pdf(make_pdf(8, seed=6))
        self.assertEqual(len(self.staged()), 5)

    def test_photo_and_pdf_mixed_in_one_request(self):
        self.photo(run=False)
        self.pdf(make_pdf(1, seed=7), run=False)
        self.settle()
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("Wood, 5 logs")
        self.assertEqual([f for f, _ in self.transcript() if f], ["TEST-4.pdf"])

    def test_unreadable_pdf_is_skipped_quietly(self):
        self.pdf(b"%PDF-1.4\n% broken\n")
        self.assertEqual(self.staged(), [])
        self.assertEqual(self.texts(), [PHOTOS], "a broken PDF gives no photo")


class TestPdfIsolation(FlowCase):
    def test_pdf_outside_own_folder_never_opened(self):
        other = Path(self.work) / "senders" / self.state.hid(SECOND) / "2026-11-10"
        other.mkdir(parents=True)
        (other / "theirs.pdf").write_bytes(make_pdf(1))
        rel = (other / "theirs.pdf").relative_to(self.work).as_posix()
        att = [{"status": "saved", "kind": "document", "rel_path": rel}]
        ids, text = self.p._stage_gatepass(OWNER, self.model.sender_key(OWNER), att)
        self.assertEqual((ids, text), ([], ""))

    def test_inside_helper(self):
        base = Path(self.work)
        base.mkdir(parents=True, exist_ok=True)
        f = base / "a.pdf"
        f.write_bytes(b"x")
        self.assertTrue(pdfpages.inside(f, base))
        self.assertFalse(pdfpages.inside(f, base / "senders"))
        self.assertFalse(pdfpages.inside(base / "missing.pdf", base))
