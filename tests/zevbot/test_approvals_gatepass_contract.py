"""Contract with the gate pass engine: GP-<n> drafts + .json sidecar, builder.SIGNATURE_BOXES placement,
one date rule (the printed build date is never written twice), ledger numbers."""
from __future__ import annotations

import json
import unittest

import pymupdf

from zevbot.approvals import engine as E
from zevbot.approvals import stamp as S
from zevbot.approvals.engine import ApprovalError
from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import CM, LAYOUT, RE, REQ2, at

try:
    from zevbot.gatepass import builder as GB   # present once the gate pass engine is merged
except ImportError:
    GB = None


def words_in(path, rect):
    with pymupdf.open(path) as d:
        return " ".join(d[0].get_textbox(pymupdf.Rect(*rect)).split())


class TestSidecar(Base):
    def test_gp_draft_id_and_sidecar_accepted(self):
        self.env.draft(1043, warnings=[])
        acts = self.e.create_pass("GP-1043", REQ2, "req1", now=at(0))
        self.assertTrue(acts[0]["text"].startswith("📄 Pass: *GP-1043*\n"))
        self.assertIn("✅ YES — send for approval", acts[0]["text"])
        self.assertTrue(self.rec("1043")["files"]["draft"].endswith("GP-1043.pdf"))

    def test_missing_sidecar_refused(self):
        self.env.draft(1044).with_suffix(".json").unlink()
        with self.assertRaises(ApprovalError):
            self.e.create_pass(1044, REQ2, "req1", now=at(0))

    def test_signed_or_changed_draft_refused(self):
        self.env.draft(1045, signed=True)
        with self.assertRaises(ApprovalError):
            self.e.create_pass(1045, REQ2, "req1", now=at(0))
        pdf = self.env.draft(1046)
        with open(pdf, "ab") as f:
            f.write(b"\n%changed")
        with self.assertRaises(ApprovalError):
            self.e.create_pass(1046, REQ2, "req1", now=at(0))

    def test_expired_warning_in_sidecar_holds_the_pass(self):
        self.env.draft(1047, warnings=["WARNING: vehicle registration expired on 01/10/2026"])
        self.e.create_pass(1047, REQ2, "req1", now=at(0))
        self.send(REQ2, "yes", 1)
        self.assertEqual(self.state("1047"), E.AWAIT_PROCEED)
        self.assertEqual(self.rec("1047")["meta"]["expired"], ["vehicle_registration"])


class TestTemplateBoxes(Base):
    def setUp(self):
        super().setUp()
        old = S._boxes_provider
        S._boxes_provider = lambda: LAYOUT
        self.addCleanup(setattr, S, "_boxes_provider", old)

    def _flow(self, n, printed, cm_min, re_min):
        self.env.draft(n, printed=printed)
        self.e.create_pass(n, REQ2, "req1", now=at(0))
        self.send(REQ2, "yes", 1)
        self.send(CM, "ok", cm_min)
        self.send(RE, "ok", re_min)
        return self.rec(str(n))

    def test_printed_date_kept_same_day_replaced_next_day(self):
        r = self._flow(1050, "03/11/2026", 2, 24 * 60)        # CM same day, RE next day
        final = r["files"]["final"]
        self.assertEqual(words_in(final, (181, 401, 329, 417)), "03/11/2026", "never written twice")
        self.assertEqual(words_in(final, (331, 401, 479, 417)), "04/11/2026")
        self.assertEqual([x.get("date_cell") for x in S.pdf_log(final)], [None, "kept", "replaced"])

    def test_empty_date_cell_written(self):
        r = self._flow(1051, "", 2, 3)
        self.assertEqual(words_in(r["files"]["final"], (181, 401, 329, 417)), "03/11/2026")

    def test_signatures_inside_their_boxes(self):
        r = self._flow(1052, "03/11/2026", 2, 3)
        with pymupdf.open(r["files"]["final"]) as d:
            rects = {}
            for img in d[0].get_images():
                for rc in d[0].get_image_rects(img[0]):
                    rects[img[0]] = rc
        boxes = [pymupdf.Rect(*b) for b in LAYOUT["boxes"].values()]
        self.assertEqual(len(rects), 3)
        for rc in rects.values():
            self.assertTrue(any(b.contains(rc) for b in boxes), rc)

    def test_layout_mismatch_refused(self):
        S._boxes_provider = lambda: {"boxes": {"stamp": (35, 330, 180, 425), "coordinator": (500, 375, 600, 400),
                                               "consultant": (330, 375, 480, 400)}, "bottom": 418}
        self.env.draft(1053)
        self.e.create_pass(1053, REQ2, "req1", now=at(0))
        self.send(REQ2, "yes", 1)
        self.send(CM, "ok", 2)
        self.assertEqual(self.state("1053"), E.AWAIT_CM)
        self.assertIsNone(self.rec("1053")["files"]["cm"])


@unittest.skipIf(GB is None, "gate pass engine not merged into this branch yet")
class TestRealBuilder(Base):
    def setUp(self):
        super().setUp()
        old = S._boxes_provider
        S._boxes_provider = S.template_boxes      # the engine's real boxes, not the synthetic anchors
        self.addCleanup(setattr, S, "_boxes_provider", old)

    def test_real_draft_stamped_in_engine_boxes(self):
        import hashlib
        n = 1060
        pdf = GB.material_exit_pdf({"pass_no": f"GP-{n}", "date": "03/11/2026", "plate": "TEST 1", "driver_name": "TEST",
                                    "lines": ["Item: 1"], "reason": "FINISH AGREEMENT"}, {})
        path = self.env.drafts / "req1" / f"GP-{n}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pdf)
        path.with_suffix(".json").write_text(json.dumps({"signed": False, "sha256": hashlib.sha256(pdf).hexdigest(),
                                                         "date": "03/11/2026", "warnings": []}), encoding="utf-8")
        self.e.create_pass(n, REQ2, "req1", now=at(0))
        self.send(REQ2, "yes", 1)
        self.send(CM, "ok", 2)
        self.send(RE, "ok", 3)
        r = self.rec(str(n))
        self.assertEqual(r["state"], E.DONE)
        boxes = [pymupdf.Rect(*b) for b in GB.SIGNATURE_BOXES.values()]
        with pymupdf.open(r["files"]["final"]) as d:
            rects = [rc for img in d[0].get_images() for rc in d[0].get_image_rects(img[0])]
        added = [rc for rc in rects if any(b.intersects(rc) for b in boxes)]
        self.assertEqual(len(added), 3)
        for rc in added:
            self.assertTrue(any(b.contains(rc) for b in boxes), rc)


if __name__ == "__main__":
    unittest.main()
