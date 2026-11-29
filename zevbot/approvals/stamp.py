"""Stamp the company stamp and the CM / RE signatures onto page 1 of a draft gate pass PDF.

Boxes are found from the printed anchor texts; a missing anchor REFUSES (StampRefused) instead of guessing.
Signature images are read only here, from approvals.signatures_dir (must be outside Git), by path; they
are never copied, logged or put in an error message. Output files are written atomically next to the
draft; the input file is never edited. The approval log goes into the PDF metadata (keywords); the only
visible addition next to a signature is the approval date.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from zevbot.dc.cutoff import DUBAI

ANCHOR = {"cm": "COORDINATOR(CONTRACTOR)", "re": "APPROVED BY CONSULTANT"}
SIG_ANCHOR = "SIGNATURE:"
STAMP_ANCHOR = "STAMP (CONTRACTOR)"
REQUIRED_ANCHORS = (ANCHOR["cm"], ANCHOR["re"], SIG_ANCHOR)
HALF_W = {"cm": 60, "re": 60}
DXB = DUBAI


class StampRefused(RuntimeError):
    """Raised with a short reason; never carries a path or image detail."""


def _pymupdf():
    try:
        import pymupdf
    except ImportError:  # older installs
        import fitz as pymupdf  # type: ignore
    return pymupdf


def missing_anchors(pdf_path, need=REQUIRED_ANCHORS) -> list[str]:
    pm = _pymupdf()
    try:
        with pm.open(pdf_path) as d:
            if d.page_count < 1:
                return list(need)
            p = d[0]
            return [a for a in need if not p.search_for(a)]
    except Exception:
        return list(need)


def safe_image(folder, name) -> Path:
    """Resolve an image strictly inside a configured folder that is outside the Git repo."""
    from zevbot.config import REPO
    if not folder or not name:
        raise StampRefused("image folder or file not configured")
    base = Path(folder).resolve()
    p = (base / name).resolve()
    if base != p.parent and base not in p.parents:
        raise StampRefused("image path escapes its folder")
    repo = REPO.resolve()
    if p == repo or repo in p.parents:
        raise StampRefused("image folder must be outside Git")
    if not p.is_file():
        raise StampRefused("image file missing")
    return p


def _save(doc, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + f".{os.getpid()}.tmp")
    doc.save(str(tmp), garbage=3, deflate=True)
    os.replace(tmp, out)


def _meta_log(doc, entry: dict) -> None:
    meta = dict(doc.metadata or {})
    try:
        log = json.loads(meta.get("keywords") or "[]")
        log = log if isinstance(log, list) else []
    except ValueError:
        log = []
    log.append(entry)
    meta["keywords"] = json.dumps(log, ensure_ascii=False)
    doc.set_metadata(meta)


BOX_KEY = {"cm": "coordinator", "re": "consultant"}
DATE_ROW_H = 18.0


def template_boxes():
    """The gate pass engine's exported boxes (builder.SIGNATURE_BOXES, APPROVAL_BOTTOM), or None when the
    engine is not installed; then the boxes are derived from the anchor texts (synthetic drafts)."""
    try:
        from zevbot.gatepass import builder
    except ImportError:
        return None
    except Exception:                       # a damaged form template: never guess where a signature goes
        raise StampRefused("gate pass form settings are damaged") from None
    boxes = getattr(builder, "SIGNATURE_BOXES", None)
    if not isinstance(boxes, dict):
        return None
    return {"boxes": boxes, "bottom": getattr(builder, "APPROVAL_BOTTOM", None)}


_boxes_provider = template_boxes   # tests may swap this


def _center_x(r):
    return r.x0 + r.width / 2


def _sig_geometry(pm, p, role):
    """-> (signature rect, date cell rect). Refuses when the anchors are missing or do not sit in the boxes."""
    hit, sig = p.search_for(ANCHOR[role]), p.search_for(SIG_ANCHOR)
    if not hit or not sig:
        raise StampRefused(f"signature box for {role} not found")
    tb = _boxes_provider()
    if tb and BOX_KEY[role] in tb["boxes"]:
        x0, y0, x1, y1 = tb["boxes"][BOX_KEY[role]]
        if not (x0 <= _center_x(hit[0]) <= x1) or not any(y0 <= s.y0 <= y1 for s in sig):
            raise StampRefused("pass layout does not match the gate pass boxes")
        bottom = tb["bottom"] if tb["bottom"] else y1 + DATE_ROW_H
        return pm.Rect(x0 + 3, y0 + 2, x1 - 3, y1 - 2), pm.Rect(x0 + 1, y1 + 1, x1 - 1, bottom - 1)
    cx, top, hw = _center_x(hit[0]), sig[0].y0 - 6, HALF_W[role]
    return pm.Rect(cx - hw, top - 6, cx + hw, top + 20), pm.Rect(cx - hw, top + 21, cx + hw, top + 31)


def _stamp_rect(pm, p, size):
    hit = p.search_for(STAMP_ANCHOR)
    if not hit:
        raise StampRefused("company stamp box not found")
    lab = hit[0]
    tb = _boxes_provider()
    if tb and "stamp" in tb["boxes"]:
        x0, y0, x1, y1 = tb["boxes"]["stamp"]
        if not (x0 <= _center_x(lab) <= x1 and y0 <= lab.y0 <= y1):
            raise StampRefused("pass layout does not match the gate pass boxes")
        labels = [r.x0 for t in ("NAME:", SIG_ANCHOR) for r in p.search_for(t) if x0 < r.x0 < x1 and y0 <= r.y0 <= y1]
        right = min([x1] + labels) - 4                     # keep clear of the NAME: / SIGNATURE: labels
        return pm.Rect(x0 + 4, lab.y1 + 2, right, y1 - 2)
    cx, top = _center_x(lab), lab.y1 + 6
    return pm.Rect(cx - size / 2, top, cx + size / 2, top + size)


def _date_cell(pm, p, rect, date: str) -> str:
    """One rule: each signer's date cell shows the date that signer approved (Dubai). The draft prints its
    build date in the cell; same day -> kept as printed (never written twice); other day -> the printed
    date is covered and the approval date written; empty cell -> written."""
    existing = " ".join(p.get_textbox(rect).split())
    if existing == date:
        return "kept"
    state = "written"
    if existing:                 # remove the printed date's text (not only hide it); lines and images stay
        p.add_redact_annot(rect, fill=(1, 1, 1))
        p.apply_redactions(images=pm.PDF_REDACT_IMAGE_NONE, graphics=getattr(pm, "PDF_REDACT_LINE_ART_NONE", 0))
        state = "replaced"
    w = pm.get_text_length(date, fontsize=7)
    p.insert_text(pm.Point(rect.x0 + (rect.width - w) / 2, rect.y0 + rect.height / 2 + 2.5), date, fontsize=7,
                  overlay=True)
    return state


def stamp_company(pdf_in, pdf_out, stamp_image: Path, at: float | None = None, pass_no: str = "",
                  size: float = 80) -> Path:
    """Company stamp into the STAMP (CONTRACTOR) cell. Refuses a file that already carries a stamp or a signature."""
    pm = _pymupdf()
    with pm.open(pdf_in) as d:
        p = d[0]
        rect = _stamp_rect(pm, p, size)
        if pdf_log_doc(d):
            raise StampRefused("pass already stamped or signed")
        p.insert_image(rect, filename=str(stamp_image), keep_proportion=True, overlay=True)
        when = datetime.fromtimestamp(at, DXB).isoformat(timespec="seconds") if at is not None else ""
        _meta_log(d, {"role": "company_stamp", "at": when, "pass": str(pass_no)})
        _save(d, Path(pdf_out))
    return Path(pdf_out)


def stamp_signature(pdf_in, pdf_out, role: str, sig_image: Path, at: float, pass_no: str, label: str,
                    extra: dict | None = None) -> Path:
    """role 'cm' (coordinator/contractor box) or 're' (consultant box); date cell per _date_cell's rule."""
    if role not in ANCHOR:
        raise StampRefused("role must be cm or re")
    pm = _pymupdf()
    with pm.open(pdf_in) as d:
        p = d[0]
        sig_rect, date_rect = _sig_geometry(pm, p, role)
        p.insert_image(sig_rect, filename=str(sig_image), keep_proportion=True, overlay=True)
        when = datetime.fromtimestamp(at, DXB)
        date_state = _date_cell(pm, p, date_rect, when.strftime("%d/%m/%Y"))
        entry = {"role": role, "who": label, "at": when.isoformat(timespec="seconds"), "pass": str(pass_no),
                 "date_cell": date_state}
        entry.update(extra or {})
        _meta_log(d, entry)
        _save(d, Path(pdf_out))
    return Path(pdf_out)


def pdf_log_doc(doc) -> list:
    try:
        log = json.loads((doc.metadata or {}).get("keywords") or "[]")
        return log if isinstance(log, list) else []
    except ValueError:
        return []


def pdf_log(pdf_path) -> list:
    pm = _pymupdf()
    with pm.open(pdf_path) as d:
        return pdf_log_doc(d)


WATERMARK_TEXT = "TEST – NOT VALID"


def watermark(pdf_in, pdf_out, pass_no: str = "", text: str = WATERMARK_TEXT) -> Path:
    """Test mode: large semi-transparent diagonal text on EVERY page, written into the page content on top of
    everything already there (form, company stamp, signatures), three parallel bands so the signature and
    stamp area is always crossed. PDF title says TEST. Never edits pdf_in."""
    import math
    pm = _pymupdf()
    font = pm.Font("helv")                                   # TextWriter keeps the real en dash
    with pm.open(pdf_in) as d:
        for p in d:
            w, h = p.rect.width, p.rect.height
            ang = math.degrees(math.atan2(h, w))                # bottom-left -> top-right
            fs = 0.62 * math.hypot(w, h) / font.text_length(text, fontsize=1)
            tw = font.text_length(text, fontsize=fs)
            ux, uy = math.cos(math.radians(ang)), -math.sin(math.radians(ang))   # along the text (y down)
            nx, ny = -uy, ux                                                     # across the text
            for off in (-h / 3, 0.0, h / 3):
                cx, cy = w / 2 + nx * off, h / 2 + ny * off
                start = pm.Point(cx - ux * tw / 2 + nx * fs * 0.35, cy - uy * tw / 2 + ny * fs * 0.35)
                wr = pm.TextWriter(p.rect, opacity=0.28, color=(0.85, 0.05, 0.05))
                wr.append(start, text, font=font, fontsize=fs)
                wr.write_text(p, overlay=True, morph=(start, pm.Matrix(ang)))
        meta = dict(d.metadata or {})
        meta["title"] = f"TEST – NOT VALID – pass {pass_no}".strip()
        meta["subject"] = "Test-mode approval copy. Not a valid gate pass."
        d.set_metadata(meta)
        _save(d, Path(pdf_out))
    return Path(pdf_out)


def has_watermark(pdf_path, text: str = WATERMARK_TEXT) -> list[bool]:
    """One bool per page: does the page text contain the watermark."""
    pm = _pymupdf()
    norm = " ".join(text.split())
    with pm.open(pdf_path) as d:
        return [norm in " ".join(p.get_text().split()) for p in d]
