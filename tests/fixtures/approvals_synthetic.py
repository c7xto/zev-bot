"""Synthetic fixtures for the approval tests: fake ids, dummy draft PDFs with the gate pass anchors, DUMMY
signature / stamp images drawn with Pillow. No real signature, ID card, number or chat log anywhere.
"""
from __future__ import annotations

import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REQ = "000000000001@s.whatsapp.net"       # requester and owner (plays the user)
OWNER2 = "000000000002@s.whatsapp.net"    # second owner
CM = "000000000003@s.whatsapp.net"
RE = "000000000004@s.whatsapp.net"
REQ2 = "000000000005@s.whatsapp.net"      # a second requester (not an owner)
STRANGER = "000000000099@s.whatsapp.net"
CM_FIRST, RE_FIRST = "سامر", "خالد"         # invented first names
DXB = timezone(timedelta(hours=4))
T0 = datetime(2026, 11, 3, 11, 0, tzinfo=DXB).timestamp()


def at(minutes: float) -> float:
    return T0 + minutes * 60


# Box geometry matching make_draft's layout, shaped like builder.SIGNATURE_BOXES (x0, y0, x1, y1)
LAYOUT = {"boxes": {"stamp": (35, 330, 180, 425), "coordinator": (180, 375, 330, 400),
                    "consultant": (330, 375, 480, 400)}, "bottom": 418}


def make_draft(path: Path, anchors: bool = True, salt: str = "", printed_date: str = "", pages: int = 1) -> Path:
    import pymupdf
    path.parent.mkdir(parents=True, exist_ok=True)
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    p.insert_text((40, 60), "MATERIAL EXIT PASS (SYNTHETIC TEST) " + salt, fontsize=12)
    if anchors:
        p.insert_text((40, 340), "STAMP (CONTRACTOR)", fontsize=7)
        p.insert_text((190, 340), "COORDINATOR(CONTRACTOR)", fontsize=6.3)
        p.insert_text((350, 340), "APPROVED BY CONSULTANT", fontsize=7)
        p.insert_text((150, 388), "SIGNATURE:", fontsize=7)
        if printed_date:                     # the engine prints its build date in both date cells
            for x0, x1 in ((180, 330), (330, 480)):
                w = pymupdf.get_text_length(printed_date, fontsize=7)
                p.insert_text((x0 + (x1 - x0 - w) / 2, 412), printed_date, fontsize=7)
    for i in range(1, pages):                 # e.g. the card page of a real pass
        d.new_page(width=595, height=842).insert_text((40, 60), f"PAGE {i + 1} (SYNTHETIC)", fontsize=12)
    d.save(str(path))
    d.close()
    return path


def make_image(path: Path, label: str, color=(20, 40, 160, 255)) -> Path:
    from PIL import Image, ImageDraw
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (240, 80), (255, 255, 255, 0))
    dr = ImageDraw.Draw(img)
    dr.line([(10, 60), (60, 15), (110, 62), (170, 18), (230, 55)], fill=color, width=4)
    dr.text((80, 30), label, fill=color)
    img.save(path)
    return path


class Env:
    """Temp folders: state, drafts (<drafts>/<key>/<n>.pdf), a signatures folder outside the repo."""

    def __init__(self, **over):
        # Synthetic drafts carry the anchors but not the engine's layout: place by anchors, as without the
        # engine. The real-builder contract test opts back into builder.SIGNATURE_BOXES itself.
        from zevbot.approvals import stamp as S
        self._old_boxes = S._boxes_provider
        S._boxes_provider = lambda: None
        self.tmp = Path(tempfile.mkdtemp(prefix="apv_test_"))
        self.drafts = self.tmp / "drafts"
        self.sigs = self.tmp / "secure_sigs"
        make_image(self.sigs / "cm_dummy.png", "DUMMY CM")
        make_image(self.sigs / "re_dummy.png", "DUMMY RE", (160, 20, 40, 255))
        make_image(self.sigs / "stamp_dummy.png", "DUMMY STAMP", (10, 120, 10, 255))
        apv = {
            "enabled": True,
            "store_dir": str(self.tmp / "state"),
            "drafts_dir": str(self.drafts),
            "signatures_dir": str(self.sigs),
            "stamp_image": "stamp_dummy.png",
            "mode": "live",   # synthetic CM / RE ids are not owners; test mode is checked separately
            "approvers": {
                "cm": {"jids": [CM], "name": "CM Test", "first_name_ar": CM_FIRST, "signature_file": "cm_dummy.png"},
                "re": {"jids": [RE], "name": "RE Test", "first_name_ar": RE_FIRST, "signature_file": "re_dummy.png"},
            },
            "owners": [REQ, OWNER2],
        }
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(apv.get(k), dict):
                apv[k].update(v)
            else:
                apv[k] = v
        self.cfg = {"approvals": apv}

    def draft(self, n, key="req1", anchors=True, warnings=(), signed=False, date="03/11/2026",
              printed="", pages=1) -> Path:
        """Like the gate pass engine: <drafts>/<key>/GP-<n>.pdf plus GP-<n>.json (signed false, sha256)."""
        import hashlib
        import json
        pdf = make_draft(self.drafts / key / f"GP-{n}.pdf", anchors=anchors, salt=str(n), printed_date=printed,
                         pages=pages)
        meta = {"draft_id": f"GP-{n}", "pass_type": "material_exit", "date": date, "warnings": list(warnings),
                "pages": 1, "signed": signed, "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}
        pdf.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
        return pdf

    def cleanup(self):
        from zevbot.approvals import stamp as S
        if getattr(self, "_old_boxes", None) is not None:
            S._boxes_provider, self._old_boxes = self._old_boxes, None
        shutil.rmtree(self.tmp, ignore_errors=True)


class FakeOutbox:
    """Records what would be queued; supports recipient classes like the media worktree's outbox."""

    def __init__(self):
        self.items = []

    def enqueue(self, recipient, text, key, origin_ts, klass=None, origin=None):
        self.items.append({"to": recipient, "text": text, "key": key, "klass": klass, "file": None})
        return {"status": "dry_run"}

    def enqueue_file(self, recipient, path, key, origin_ts, klass=None, origin=None, caption=""):
        self.items.append({"to": recipient, "text": caption, "key": key, "klass": klass, "file": path})
        return {"status": "dry_run"}


class PlainOutbox:
    """Today's outbox shape: no recipient classes."""

    def __init__(self):
        self.items = []

    def enqueue(self, recipient, text, key, origin_ts):
        self.items.append(recipient)
        return {"status": "queued"}
