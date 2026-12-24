"""PDF builder for UNSIGNED gate pass drafts (PyMuPDF; no Word, no LibreOffice).

Material Exit Pass, A4 landscape, 2 pages, reproducing the earlier form (the earlier gate pass bot's build_pass.py and
the scanned samples): page 1 header, contractor / scope, vehicle registration, type of vehicle, driver
name, contact number, description with quantity (+ the best truck+load photo), reason, the approval block
and the security out-post block; page 2 the driver's 6 cards in a fixed 3x2 grid (fronts on top: driving
licence, Emirates ID, vehicle licence; backs below) and up to 3 more photos in a third row.

Signature and stamp boxes are left EMPTY, with the same anchor labels as the legacy bot's template
('COORDINATOR(CONTRACTOR)', 'APPROVED BY CONSULTANT', 'SIGNATURE:') so the separate approvals helper can
find them. This module never loads, draws or stamps a signature image. Photos are embedded as they are
(only scaled to fit; the source files are opened read-only and never changed).

The wording is profile data (gatepass.form). The layout numbers (column edges, row heights, colours, line widths, font
sizes) are the form template: templates/gatepass_form.json, or the file the profile names with `form_template` (a path
inside the profile folder). It is read once, at import; only the drawing stays here.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pymupdf

from zevbot import profile as P
from zevbot.config import REPO
from zevbot.gatepass.ledger import atomic_write_bytes

# The wording of the form (titles, labels, column heads, the anchor labels the approvals helper looks for) is profile
# data (gatepass.form).
_F = P.get_map("gatepass.form")
_ME = _F["material_exit"]
_AC = _F["access"]

DEFAULT_TEMPLATE = REPO / "templates" / "gatepass_form.json"


def _same_shape(got, want, at: str) -> None:
    """A profile's own template has every key and every list length of the shipped one, with numbers where it has
    numbers: a half-written template fails when the bot starts, not in the middle of a pass."""
    def fail(why):
        raise P.ProfileError(f"gate pass form template: {why} at {at or 'the top'!r}")

    if isinstance(want, dict):
        if not isinstance(got, dict) or set(want) - set(got):
            fail("missing keys")
        for k, v in want.items():
            _same_shape(got[k], v, f"{at}.{k}" if at else k)
    elif isinstance(want, list):
        if not isinstance(got, list) or len(got) != len(want):
            fail(f"expected a list of {len(want)}")
        for i, (g, w) in enumerate(zip(got, want)):
            _same_shape(g, w, f"{at}[{i}]")
    elif isinstance(got, bool) or not isinstance(got, (int, float)):
        fail("expected a number")


def load_template(profile: P.Profile) -> P.Profile:
    """The layout of the form for this profile (read-only, dotted access): its `form_template` file, else the shipped
    template."""
    data = json.loads(DEFAULT_TEMPLATE.read_text(encoding="utf-8"))
    _same_shape(data, data, "")                     # the shipped file itself: numbers everywhere
    if profile.has("form_template"):
        try:
            own = json.loads(profile.text(profile.get_str("form_template")))
        except ValueError:
            raise P.ProfileError(f"profile {profile.name!r}: the form template is not readable JSON") from None
        _same_shape(own, data, "")
        data = own
    return P.Profile(profile.name, profile.root, data)


_T = load_template(P.active())
_PAGE, _COL, _TXT, _FR, _HD = (_T.get_map(k) for k in ("page", "colors", "text", "frame", "header"))
_MX, _CP, _AX = (_T.get_map(k) for k in ("material_exit", "cards_page", "access"))
_LINE = _T.get_float("line_width")

PAGE_W, PAGE_H = _PAGE["width"], _PAGE["height"]
GREEN, ORANGE, NAVY, GREY = _COL["title"], _COL["page_box"], _COL["card_title_bar"], _COL["muted"]
X = list(_MX["columns"])                        # column edges of the form (from the samples)
L, R = X[0], X[-1]
ROW_BODY = _MX["body"]                          # description / reason body
_AP = _MX["approval"]
APPROVAL_TOP, NAME_Y, SIG_Y, DATE_Y, APPROVAL_BOTTOM = (_AP[k] for k in ("top", "name_y", "signature_y", "date_y",
                                                                         "bottom"))
PHOTO_BOX = _MX["photo_box"]                    # page-1 truck+load photo (inside the description cell)
# Empty boxes the approvals helper fills later (PDF points, top-left origin): x0, y0, x1, y1
SIGNATURE_BOXES = {
    "stamp": (X[0], APPROVAL_TOP, X[1], APPROVAL_BOTTOM),
    "coordinator": (X[1], SIG_Y, X[2], DATE_Y),
    "consultant": (X[2], SIG_Y, X[3], DATE_Y),
    "client": (X[3], SIG_Y, X[4], DATE_Y),
}
APPROVAL_AREA = (X[0], APPROVAL_TOP, X[4], APPROVAL_BOTTOM)
ANCHORS = (_ME["coordinator"], _ME["consultant"], _ME["signature"])
GRID_ORDER = (("dl_front", "eid_front", "vl_front"), ("dl_back", "eid_back", "vl_back"))
CARD_W, CARD_H = _CP["card"]                    # ID-1 ratio, as in the legacy bot's grid
(GRID_X0, GRID_Y0), GRID_COL, GRID_ROW = _CP["grid_origin"], _CP["column_width"], _CP["row_height"]


def card_slots() -> dict:
    """face -> (x0, y0, x1, y1) of its own slot on page 2 (a picture that shows both faces of a card fills the column)."""
    return {f"{k}_{side}": _cell(c, r) for c, (k, _) in enumerate(COLUMNS) for r, side in enumerate(("front", "back"))}


def extra_slots(n: int) -> list[tuple]:
    """The photo slots of the third row, centred as a group (one in the middle, two side by side in the middle)."""
    cols = _CP["extra_columns"].get(str(min(n, 3)), ())
    y0 = GRID_Y0 + 2 * GRID_ROW
    return [(GRID_X0 + c * GRID_COL + CELL_PAD, y0 + LABEL_H, GRID_X0 + (c + 1) * GRID_COL - CELL_PAD,
             y0 + GRID_ROW - _CP["cell_bottom_pad"]) for c in cols]


# Page 2 is three columns (driving licence, Emirates ID, vehicle licence) of front over back, then the truck / load
# photos. A photo appears ONCE: one file holding both faces of a card fills the column; the same file or the same
# picture under two faces is placed once. A face that was never sent is a small grey "not provided" tile.
COLUMNS = tuple(tuple(c) for c in _ME["columns"])
CELL_PAD, LABEL_H = _CP["cell_pad"], _CP["label_height"]


def _cell(col, row, rows: int = 1) -> tuple:
    return (GRID_X0 + col * GRID_COL + CELL_PAD, GRID_Y0 + row * GRID_ROW + LABEL_H,
            GRID_X0 + (col + 1) * GRID_COL - CELL_PAD, GRID_Y0 + (row + rows) * GRID_ROW - _CP["cell_bottom_pad"])


def _ident(path) -> str:
    """The picture's identity: its bytes (the same photo saved twice is one photo)."""
    import hashlib
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return str(path)


def card_tiles(cards: dict) -> list[dict]:
    """[{box, label, path | None, note}] for page 2's card area. cards: face -> picture path."""
    ident = {f: _ident(p) for f, p in cards.items() if p}
    order = [f"{k}_{side}" for k, _ in COLUMNS for side in ("front", "back")]
    title = dict(COLUMNS)
    tiles, done = [], set()
    for c, (kind, name) in enumerate(COLUMNS):
        for r, side in enumerate(("front", "back")):
            face = f"{kind}_{side}"
            if face in done:
                continue
            if face not in ident:
                other = f"{kind}_{'back' if side == 'front' else 'front'}"
                if other in ident and ident[other] == ident.get(face):
                    continue
                tiles.append({"box": _cell(c, r), "label": f"{name} - {side.upper()}", "path": None,
                              "note": _ME["tile_not_provided"]})
                continue
            same = [f for f in order if ident.get(f) == ident[face]]
            done.update(same)
            kinds = [k for k, _ in COLUMNS if any(f.startswith(k + "_") for f in same)]
            sides = sorted({f.split("_")[1] for f in same}, key=("front", "back").index)
            mate = f"{kind}_{'back' if side == 'front' else 'front'}"
            tall = r == 0 and ident.get(mate) == ident[face]       # one picture holds both faces of this column
            label = " + ".join(title[k] for k in kinds) + " - " + " + ".join(x.upper() for x in sides)
            tiles.append({"box": _cell(c, 0, 2) if tall else _cell(c, r), "label": label, "path": cards[face], "note": ""})
            for f in same:                  # the other faces this one picture covers, in other columns
                k2 = f.split("_")[0]
                if k2 != kind:
                    c2, r2 = [k for k, _ in COLUMNS].index(k2), 0 if f.endswith("front") else 1
                    tiles.append({"box": _cell(c2, r2), "label": f"{title[k2]} - {f.split('_')[1].upper()}", "path": None,
                                  "note": _ME["tile_in_photo_beside"]})
    return tiles


# ---------------------------------------------------------------- drawing helpers
def _font(bold: bool) -> str:
    return "hebo" if bold else "helv"


def _w(text: str, size: float, bold=False) -> float:
    return pymupdf.get_text_length(text, fontname=_font(bold), fontsize=size)


def _text(page, x, y, text, size=_TXT["size"], bold=False, color=(0, 0, 0), align="left", width=0.0):
    text = str(text or "")
    if not text:
        return
    pad = _TXT["fit_pad"]
    if width and _w(text, size, bold) > width - pad:               # shrink to fit the cell, never clip
        size = max(_TXT["min_size"], size * (width - pad) / max(_w(text, size, bold), 1))
    if align == "center" and width:
        x = x + (width - _w(text, size, bold)) / 2
    page.insert_text((x, y), text, fontsize=size, fontname=_font(bold), color=color)


def _wrap(text: str, width: float, size: float, bold=False) -> list[str]:
    words, lines, cur = str(text or "").split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if _w(t, size, bold) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _rect(page, x0, y0, x1, y1, width=_LINE, color=(0, 0, 0), fill=None):
    page.draw_rect(pymupdf.Rect(x0, y0, x1, y1), color=color, width=width, fill=fill)


def _vline(page, x, y0, y1, width=_LINE):
    page.draw_line((x, y0), (x, y1), width=width)


def _image_bytes(path, max_px=1600, crop=None) -> tuple[bytes, int, int]:
    """In-memory JPEG of the photo (EXIF orientation honoured, scaled down only when huge); crop=True first cuts the empty
    edges round a card. The source file is opened read-only and is never modified."""
    from PIL import Image, ImageOps
    with Image.open(Path(path)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    if crop:                                       # a tighter frame round the card, cut from the original pixels
        x0, y0, x1, y1 = (max(0, int(crop[0])), max(0, int(crop[1])), min(im.width, int(crop[2])), min(im.height, int(crop[3])))
        if x1 - x0 > 40 and y1 - y0 > 40:
            im = im.crop((x0, y0, x1, y1))
    if max(im.size) > max_px:
        im.thumbnail((max_px, max_px), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=92)
    return b.getvalue(), im.width, im.height


def _place(page, path, box, crop=None) -> tuple | None:
    """Fit the image inside box keeping its aspect, centred. Returns the rect used."""
    data, w, h = _image_bytes(path, crop=crop)
    x0, y0, x1, y1 = box
    r = min((x1 - x0) / w, (y1 - y0) / h)
    dw, dh = w * r, h * r
    rect = pymupdf.Rect(x0 + (x1 - x0 - dw) / 2, y0 + (y1 - y0 - dh) / 2,
                        x0 + (x1 - x0 + dw) / 2, y0 + (y1 - y0 + dh) / 2)
    page.insert_image(rect, stream=data, keep_proportion=True)
    return tuple(rect)


def _frame(page, page_no: int, pass_no: str):
    _rect(page, *_FR["rect"], width=_FR["width"])
    at, code, box, num = _FR["pass_no"], _FR["code"], _FR["page_box"], _FR["page_no"]
    _text(page, at["x"], at["y"], f"{_F['pass_no_label']} {pass_no}", size=at["size"], bold=True)
    _text(page, code["x"], code["y"], _F["frame_code"], size=code["size"])
    _rect(page, *box, width=0, color=None, fill=ORANGE)
    _text(page, box[0], num["y"], str(page_no), size=num["size"], color=_COL["on_fill"], align="center",
          width=box[2] - box[0])


HEADER_CY = _HD["center_y"]                     # one vertical centre line for both logos and the title
LOGO_LEFT_MAX, LOGO_RIGHT_MAX = _HD["logo_left_max"], _HD["logo_right_max"]   # the largest box each logo may fill (w, h)
TITLE_SIZE, TITLE_MIN, TITLE_GAP = _HD["title_size"], _HD["title_min_size"], _HD["title_gap"]
CAP = 0.718                                     # Helvetica-Bold cap height / font size: caps centred on the line


def _logo_rect(path, max_wh, x_edge, align):
    """The logo's rect: as large as max_wh allows (aspect kept), centred on HEADER_CY, flush with x_edge
    (its left edge for align='left', its right edge for 'right')."""
    from PIL import Image
    with Image.open(Path(path)) as im:
        w, h = im.size
    r = min(max_wh[0] / w, max_wh[1] / h)
    dw, dh = w * r, h * r
    x0 = x_edge if align == "left" else x_edge - dw
    return pymupdf.Rect(x0, HEADER_CY - dh / 2, x0 + dw, HEADER_CY + dh / 2)


def header_layout(title: str, s: dict, l: float = L, r: float = R) -> dict:
    """Where the header goes: {left: (kind, rect / (x, y, size, text)), right: ..., title: (x, y, size)}. Both logos
    on one centre line, flush with the table's edges l and r; the title centred across l..r on the same line,
    shrunk so it never reaches either logo."""
    out = {}
    left, right = s.get("logo_left"), s.get("logo_right")
    if left and Path(left).is_file():
        rect = _logo_rect(left, LOGO_LEFT_MAX, l, "left")
        out["left"], lx1 = ("image", rect), rect.x1
    else:
        t, size = s.get("brand_left_text", ""), _HD["brand_left_size"]
        out["left"], lx1 = ("text", (l, HEADER_CY + CAP * size / 2, size, t)), l + (_w(t, size, True) if t else 0)
    if right and Path(right).is_file():
        rect = _logo_rect(right, LOGO_RIGHT_MAX, r, "right")
        out["right"], rx0 = ("image", rect), rect.x0
    else:
        t, size = s.get("brand_right_text", ""), _HD["brand_right_size"]
        w = _w(t, size, True) if t else 0
        out["right"], rx0 = ("text", (r - w, HEADER_CY + CAP * size / 2, size, t)), r - w
    cx = (l + r) / 2
    half = max(min(cx - lx1, rx0 - cx) - TITLE_GAP, 1)
    size = TITLE_SIZE
    while size > TITLE_MIN and _w(title, size, True) / 2 > half:
        size -= _HD["title_size_step"]
    out["title"] = (cx - _w(title, size, True) / 2, HEADER_CY + CAP * size / 2, size)
    return out


def _header(page, title: str, s: dict, l: float = L, r: float = R):
    lay = header_layout(title, s, l, r)
    for side, path in (("left", s.get("logo_left")), ("right", s.get("logo_right"))):
        kind, v = lay[side]
        if kind == "image":
            page.insert_image(v, filename=str(path), keep_proportion=True)
        elif v[3]:
            page.insert_text((v[0], v[1]), v[3], fontsize=v[2], fontname=_font(True))
    x, y, size = lay["title"]
    page.insert_text((x, y), title, fontsize=size, fontname=_font(True), color=GREEN)


# ---------------------------------------------------------------- Material Exit Pass
def material_exit_pdf(d: dict, s: dict) -> bytes:
    """d: pass_no, date, plate, vehicle_type, driver_name, contact, lines[], reason, page1_photo (path|None),
    page2_photos [paths], cards {face: path}. s: gatepass settings (names, brand). Returns PDF bytes."""
    doc = pymupdf.open()
    try:
        p = doc.new_page(width=PAGE_W, height=PAGE_H)
        _frame(p, 1, d["pass_no"])
        _header(p, _ME["title"], s)
        info = _MX["info_row"]
        y, h = info["y"], info["height"]
        _rect(p, L, y, R, y + h)
        _vline(p, X[2], y, y + h)
        _text(p, L + info["pad"], y + info["baseline"], f"{_ME['contractor_label']} {s.get('contractor_name', '')}",
              size=info["size"], bold=True, width=X[2] - L)
        _text(p, X[2] + info["pad"], y + info["baseline"], f"{_ME['scope_label']} {s.get('scope_of_works', '')}",
              size=info["size"], bold=True, width=R - X[2])
        y += h
        veh = _MX["vehicle_table"]
        heads = list(_ME["heads"])
        vals = [d.get("plate", ""), d.get("vehicle_type", ""), d.get("driver_name", ""), d.get("contact", "")]
        for h, row, bold in ((veh["head_height"], heads, True), (veh["value_height"], vals, False)):
            _rect(p, L, y, R, y + h)
            for i in range(4):
                if i:
                    _vline(p, X[i], y, y + h)
                _text(p, X[i], y + h - veh["baseline_from_bottom"], row[i], size=veh["size"], bold=bold, align="center",
                      width=X[i + 1] - X[i])
            y += h
        title = _MX["title_rows"]
        h, base, size = title["height"], title["baseline"], title["size"]
        _rect(p, L, y, R, y + h)
        _text(p, L, y + base, _ME["material_description"], size=size, bold=True, align="center", width=R - L)
        y += h
        _rect(p, L, y, R, y + h)
        _vline(p, X[3], y, y + h)
        _text(p, L, y + base, _ME["description_quantity"], size=size, bold=True, align="center",
              width=X[3] - L)
        _text(p, X[3], y + base, _ME["reason"], size=size, bold=True, align="center", width=R - X[3])
        top, bottom = ROW_BODY
        _rect(p, L, top, R, bottom)
        _vline(p, X[3], top, bottom)
        photo_rect = _place(p, d["page1_photo"], PHOTO_BOX) if d.get("page1_photo") else None
        it = _MX["items"]
        _items(p, d.get("lines") or [], L + it["pad_left"],
               (PHOTO_BOX[0] - it["pad_right"]) if photo_rect else (X[3] - it["pad_right"]), top, bottom)
        why = _MX["reason"]
        size, lh = why["size"], why["line_height"]
        reason_lines = _wrap(d.get("reason", ""), R - X[3] - why["pad"], size, bold=True)
        ry = top + (bottom - top - lh * len(reason_lines)) / 2 + size
        for ln in reason_lines:
            _text(p, X[3], ry, ln, size=size, bold=True, align="center", width=R - X[3])
            ry += lh
        _approval_block(p, d, s)
        _security_block(p)
        p2 = doc.new_page(width=PAGE_W, height=PAGE_H)
        _frame(p2, 2, d["pass_no"])
        _page2(p2, d.get("cards") or {}, list(d.get("page2_photos") or [])[:3], d.get("card_crops"))
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def _page2(page, cards: dict, extras: list, crops: dict | None = None):
    """Page 2: the card tiles (each picture once, labelled) and the truck / load photos in the row below."""
    lab, miss = _CP["label"], _CP["missing"]
    for t in card_tiles(cards):
        x0, y0, x1, y1 = t["box"]
        _text(page, x0, y0 - lab["above"], t["label"], size=lab["size"], bold=True, width=x1 - x0)
        if t["path"]:
            _place(page, t["path"], t["box"], crop=(crops or {}).get(str(t["path"])))
        else:
            _rect(page, x0, y0, x1, y1, width=miss["line_width"], color=GREY)
            _text(page, x0, (y0 + y1) / 2 + miss["below_middle"], t["note"], size=miss["size"], color=GREY,
                  align="center", width=x1 - x0)
    boxes = extra_slots(len(extras))
    for i, (path, box) in enumerate(zip(extras, boxes), 1):
        _text(page, box[0], box[1] - lab["above"],
              f"{_ME['photo_label']} {i}" if len(extras) > 1 else _ME["photo_label"],
              size=lab["size"], bold=True, width=box[2] - box[0])
        _place(page, path, box)


def _items(page, lines: list[str], x0: float, x1: float, top: float, bottom: float):
    it = _MX["items"]
    n = len(lines)
    size = next((s for limit, s in it["sizes_by_count"] if n <= limit), it["size_many"])
    while True:
        wrapped = [w for ln in lines for w in (_wrap(ln, x1 - x0, size) or [""])]
        lh = size * it["line_factor"]
        if lh * len(wrapped) <= bottom - top - it["vertical_pad"] or size <= it["min_size"]:
            break
        size -= it["size_step"]
    y = top + (bottom - top - lh * len(wrapped)) / 2 + size
    for ln in wrapped:
        _text(page, x0, y, ln, size=size)
        y += lh


def _approval_block(p, d: dict, s: dict):
    y = APPROVAL_TOP
    head = _AP["head_height"]
    _rect(p, L, y, R, y + head)
    for i in range(1, 4):
        _vline(p, X[i], y, y + head)
    stamp, by, coord, party = _AP["stamp"], _AP["approved_by"], _AP["coordinator"], _AP["parties"]
    _text(p, L + stamp["dx"], y + stamp["baseline"], _ME["stamp"], size=stamp["size"], bold=True)
    _text(p, X[1], y + by["baseline"], _ME["approved_by_pass"], size=by["size"], bold=True, align="center",
          width=X[2] - X[1])
    _text(p, X[1], y + coord["baseline"], _ME["coordinator"], size=coord["size"], bold=True, align="center",
          width=X[2] - X[1])
    _text(p, X[2], y + party["baseline"], _ME["consultant"], size=party["size"], bold=True, align="center",
          width=X[3] - X[2])
    _text(p, X[3], y + party["baseline"], _ME["client"], size=party["size"], bold=True, align="center", width=R - X[3])
    y = NAME_Y
    row = _AP["row_label"]
    for h, label in zip(_AP["row_heights"], (_ME["name"], _ME["signature"], "")):
        _rect(p, L, y, R, y + h)
        for i in range(1, 4):
            _vline(p, X[i], y, y + h)
        if label:
            _text(p, L + row["dx"], y + h / 2 + row["below_middle"], label, size=row["size"], bold=True)
        y += h
    val = _AP["value"]
    base, size = val["baseline"], val["size"]
    _text(p, X[1], NAME_Y + base, s.get("coordinator_name", ""), size=size, align="center", width=X[2] - X[1])
    _text(p, X[2], NAME_Y + base, s.get("consultant_name", ""), size=size, align="center", width=X[3] - X[2])
    _text(p, X[1], DATE_Y + base, d.get("date", ""), size=size, align="center", width=X[2] - X[1])   # legacy: date in both cells
    _text(p, X[2], DATE_Y + base, d.get("date", ""), size=size, align="center", width=X[3] - X[2])


def _security_block(p):
    sec = _MX["security"]
    size = sec["size"]
    y = APPROVAL_BOTTOM
    _rect(p, L, y, R, y + sec["title_height"])
    _text(p, L, y + sec["title_baseline"], _ME["security_title"], size=size, bold=True, align="center", width=R - L)
    y += sec["title_height"]
    for h, labels in zip(sec["row_heights"], (list(_ME["security_heads"]), ["", "", "", ""])):
        _rect(p, L, y, R, y + h)
        for i in range(4):
            if i:
                _vline(p, X[i], y, y + h)
            _text(p, X[i], y + sec["baseline"], labels[i], size=size, bold=True, align="center", width=X[i + 1] - X[i])
        y += h


# ---------------------------------------------------------------- Gate Access Pass
ACCESS_COLS = [tuple(c) for c in _AC["columns"]]            # (heading, width): profile data
ACCESS_ROWS = _AX["table"]["rows"]
ACCESS_SIGNATURE_BOXES = dict(_AX["signature_boxes"])
ACCESS_CARD_COLS = tuple(tuple(c) for c in _AC["card_columns"])


def access_card_slots() -> dict:
    page = _AX["card_page"]
    front, back = page["card_rows_y"]
    out = {}
    for c, (_, k) in enumerate(ACCESS_CARD_COLS):
        x0 = page["left"] + c * page["column_width"] + page["card_inset"]
        out[f"{k}_front"] = (x0, front, x0 + CARD_W, front + CARD_H)
        out[f"{k}_back"] = (x0, back, x0 + CARD_W, back + CARD_H)
    return out


def gate_access_pdf(d: dict, s: dict) -> bytes:
    """Port of the legacy bot's gate_access.py / fill_access_pass.py as one PDF: page 1 the ACCESS PASS REQUEST
    APPLICATION (one row per person, applied-by, the same date in all three date cells, empty signature
    boxes); page 2 the card set (navy title, DL / EID / vehicle licence columns, front over back).
    d: pass_no, date, people [{name, designation, contact, emirate, plate_code, plate_number, vehicle_type,
    make, model, colour, applied_for, cards {face: path}}]."""
    doc = pymupdf.open()
    try:
        p = doc.new_page(width=PAGE_W, height=PAGE_H)
        _frame(p, 1, d["pass_no"])
        _header(p, _AC["title"], s, L, L + sum(w for _, w in ACCESS_COLS))   # flush with this form's own table
        app = _AX["application"]
        _text(p, L, app["y"], f"{_AC['application']} - {d['pass_no']}", size=app["size"], bold=True, align="center",
              width=app["right"] - L)
        xs = [L]
        for _, w in ACCESS_COLS:
            xs.append(xs[-1] + w)
        tab = _AX["table"]
        y, head = tab["y"], tab["head_height"]
        _rect(p, L, y, xs[-1], y + head, fill=_COL["table_head_fill"])
        for i, (h, _) in enumerate(ACCESS_COLS):
            if i:
                _vline(p, xs[i], y, y + head)
            _text(p, xs[i], y + tab["head_baseline"], h, size=tab["head_size"], bold=True, align="center",
                  width=xs[i + 1] - xs[i])
        y += head
        people = d.get("people") or []
        keys = ["designation", "contact", "emirate", "plate_code", "plate_number", "vehicle_type", "make", "model",
                "colour", "applied_for"]
        rh = tab["row_height"]
        for r in range(max(ACCESS_ROWS, len(people))):
            _rect(p, L, y, xs[-1], y + rh)
            for i in range(1, len(ACCESS_COLS)):
                _vline(p, xs[i], y, y + rh)
            if r < len(people):
                pr = people[r]
                vals = [str(r + 1), pr.get("name", "")] + [str(pr.get(k, "") or "") for k in keys]
                for i, v in enumerate(vals):
                    _text(p, xs[i], y + tab["row_baseline"], v, size=tab["size"], align="center", width=xs[i + 1] - xs[i])
            y += rh
        sign = _AX["sign"]
        y, size = sign["y"], sign["size"]
        heads = list(_AC["sign_heads"])
        cols = sign["columns"]
        for h, row in zip(sign["row_heights"], (heads, None, None, None)):
            _rect(p, cols[0], y, cols[-1], y + h)
            for i in range(1, 3):
                _vline(p, cols[i], y, y + h)
            if row:
                for i in range(3):
                    _text(p, cols[i], y + sign["head_baseline"], row[i], size=size, bold=True, align="center",
                          width=cols[i + 1] - cols[i])
            y += h
        dx, value_dx = sign["label_dx"], sign["value_dx"]
        for i in range(3):
            _text(p, cols[i] + dx, sign["name_y"], _AC["name"], size=size, bold=True)
            _text(p, cols[i] + dx, sign["signature_y"], _AC["signature"], size=size, bold=True)
            _text(p, cols[i] + dx, sign["date_y"], _AC["date"], size=size, bold=True)
            _text(p, cols[i] + value_dx, sign["date_y"], d.get("date", ""), size=size)   # legacy: the same date in all three
        _text(p, cols[0] + value_dx, sign["name_y"], s.get("applied_by", ""), size=size)
        page = _AX["card_page"]
        bar, bar_title, col, miss = page["bar"], page["bar_title"], page["column_title"], page["missing"]
        for pr in people:
            pg = doc.new_page(width=PAGE_W, height=PAGE_H)
            _frame(pg, doc.page_count, d["pass_no"])
            _rect(pg, *bar, width=0, color=None, fill=NAVY)
            _text(pg, bar[0], bar_title["baseline_y"], f"{_AC['card_page_title']} - {pr.get('name', '')}",
                  size=bar_title["size"], bold=True, color=_COL["on_fill"], align="center", width=bar_title["width"])
            for c, (title, _) in enumerate(ACCESS_CARD_COLS):
                _text(pg, page["left"] + c * page["column_width"], col["y"], title, size=col["size"], bold=True,
                      align="center", width=page["column_width"])
            cards = pr.get("cards") or {}
            for face, box in access_card_slots().items():
                if cards.get(face):
                    _place(pg, cards[face], box)
                else:
                    _rect(pg, *box, width=miss["line_width"], color=GREY)
                    _text(pg, box[0], (box[1] + box[3]) / 2 + miss["below_middle"],
                          f"[{face.replace('_', ' ').upper()} MISSING]",
                          size=miss["size"], color=GREY, align="center", width=box[2] - box[0])
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def write_pdf(path: Path, data: bytes) -> None:
    atomic_write_bytes(path, data)


def page_count(data_or_path) -> int:
    doc = pymupdf.open(stream=data_or_path, filetype="pdf") if isinstance(data_or_path, bytes) else pymupdf.open(data_or_path)
    try:
        return doc.page_count
    finally:
        doc.close()
