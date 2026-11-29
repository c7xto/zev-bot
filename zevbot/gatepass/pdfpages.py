"""PDFs sent with a gate pass request: pages rendered to JPEG 'photos' and their text extracted.

Called only by trusted pilot code, for a PDF the media store saved inside the sender's own folder; the output
goes into the sender's gate pass work folder. The gate pass engine then treats the pages exactly like photos
(OCR for the plate, page-1 truck photo, load photos). Never a path from the model.
"""
from __future__ import annotations

import re
from pathlib import Path

from zevbot import region as R

MAX_PAGES = 5
DPI = 150
MAX_PIXELS = 4000 * 4000          # a huge page is scaled down, never rendered at full size
MAX_TEXT = 600
SAFE_STEM = re.compile(r"[^A-Za-z0-9_-]")


class PdfRefused(ValueError):
    """Unreadable, encrypted or not a PDF. The message carries no path or content."""


def inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve(strict=True).relative_to(folder.resolve(strict=True))
        return True
    except (OSError, ValueError):
        return False


def render(src: Path, dest_dir: Path, stem: str, max_pages: int = MAX_PAGES, dpi: int = DPI) -> tuple[list[str], str]:
    """-> (ids of the written page images, extracted text). Existing page images are reused."""
    import pymupdf
    stem = SAFE_STEM.sub("_", stem)[:60] or "pdf"
    try:
        doc = pymupdf.open(str(src), filetype="pdf")
    except Exception:
        raise PdfRefused("pdf not readable") from None
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            raise PdfRefused("pdf is encrypted")
        ids, texts = [], []
        dest_dir.mkdir(parents=True, exist_ok=True)
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            name = f"{stem}_p{i + 1}.jpg"
            out = dest_dir / name
            if not out.exists():
                zoom = dpi / 72.0
                w, h = page.rect.width * zoom, page.rect.height * zoom
                if w * h > MAX_PIXELS:
                    zoom *= (MAX_PIXELS / (w * h)) ** 0.5
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                tmp = out.with_name(out.name + ".tmp")
                tmp.write_bytes(pix.tobytes("jpg", jpg_quality=85))
                tmp.replace(out)
            ids.append(name)
            texts.append(page.get_text("text") or "")
    text = " / ".join(" ".join(t.split()) for t in texts if t.strip())
    return ids, text[:MAX_TEXT]


# ---- delivery-note tables (I9) -------------------------------------------------------------------------------
MAX_TABLE_ROWS = 40               # rows read per PDF; the flow shows about 6 and "+N more"
MAX_CELL = 80
# the column headings and total rows of a delivery note, as written in the region (region pack: tables)
_DESC_RX = R.rx("tables.description_rx", re.I)
_ITEM_RX = R.rx("tables.item_rx", re.I)       # weaker: used only when no description column
_QTY_RX = R.rx("tables.qty_rx", re.I)
_UNIT_RX = R.rx("tables.unit_rx", re.I)
_TOTAL_RX = R.rx("tables.total_rx", re.I)
_NUM_RX = re.compile(r"^\d[\d,]*(?:\.\d+)?$")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")


class PdfText(str):
    """The text extracted from the PDFs of one request, carrying the table rows found in them (`items`)."""

    def __new__(cls, text: str = "", items=None):
        obj = super().__new__(cls, text)
        obj.items = list(items or [])
        return obj


def _cell(v) -> str:
    return " ".join(str(v or "").split())[:MAX_CELL]


def rows_from_table(rows: list[list]) -> list[dict]:
    """One table (a list of rows of cells) -> [{name, quantity, verbatim}, ...] ('Timber' / '5 pcs'). Needs a header
    row naming a description column (a bare 'Item' column only when there is no description one; 'Name' never
    counts); a quantity (and unit) column is optional. A row without a readable quantity has an empty quantity:
    nothing is ever invented, and the name is never reparsed for one. Total rows, serial-number-only rows and empty rows are skipped."""
    grid = [[_cell(c) for c in r] for r in rows or [] if isinstance(r, (list, tuple))]
    for h, head in enumerate(grid[:4]):
        desc = next((i for i, c in enumerate(head) if _DESC_RX.match(c.strip(" .:"))), None)
        if desc is None:
            desc = next((i for i, c in enumerate(head) if _ITEM_RX.match(c.strip(" .:"))), None)
        if desc is None:
            continue
        qty = next((i for i, c in enumerate(head) if _QTY_RX.match(c.strip(" .:"))), None)
        unit = next((i for i, c in enumerate(head) if _UNIT_RX.match(c.strip(" .:"))), None)
        out = []
        for r in grid[h + 1:h + 1 + MAX_TABLE_ROWS * 2]:
            name = r[desc].strip(" -:") if desc < len(r) else ""
            if not name or _NUM_RX.match(name.translate(_ARABIC_DIGITS)) or _TOTAL_RX.match(name):
                continue
            q = r[qty].translate(_ARABIC_DIGITS).strip() if qty is not None and qty < len(r) else ""
            u = r[unit].strip() if unit is not None and unit < len(r) else ""
            good = bool(_NUM_RX.match(q)) and float(q.replace(",", "")) > 0
            out.append({"name": name, "quantity": " ".join(x for x in (q, u) if x) if good else "", "verbatim": True})
            if len(out) >= MAX_TABLE_ROWS:
                break
        if out:
            return out
    return []


def table_items(src: Path, max_pages: int = MAX_PAGES) -> list[dict]:
    """The item rows of the first delivery-note-like table in the PDF (see rows_from_table); [] when there is none
    or the PDF cannot be read (the caller falls back to the first words of the text)."""
    import pymupdf
    try:
        doc = pymupdf.open(str(src), filetype="pdf")
    except Exception:
        return []
    out: list[dict] = []
    with doc:
        if doc.needs_pass or doc.is_encrypted:
            return []
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            try:
                tables = page.find_tables().tables
            except Exception:
                continue
            for t in tables:
                try:
                    out = rows_from_table(t.extract())
                except Exception:
                    continue
                if out:                       # the first table that reads as an item list, and only that one
                    break
            if out:
                break
    return out[:MAX_TABLE_ROWS]
