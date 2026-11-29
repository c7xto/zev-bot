"""Stdlib-only .xlsx reader (zip + xml). Read-only; callers pass a temporary COPY of the workbook.

read_workbook(path) -> [(sheet_name, [(row_number, {col_index: value}), ...]), ...]
Only visible sheets. Rows hidden by hand are skipped; rows hidden only by an active AutoFilter
(e.g. the owner filtering a log by company) are real records and are kept. Shared/inline strings -> str, booleans -> bool,
date-formatted numbers -> 'YYYY-MM-DD' (or 'HH:MM' for time-only), other numbers -> int/float.
Formulas give their cached value.
"""
from __future__ import annotations

import datetime as _dt
import re
import xml.etree.ElementTree as ET
import zipfile

_M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS = {"m": _M}
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_DATE_IDS = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))
_COL_RE = re.compile(r"([A-Z]+)")


def _col(ref: str) -> int:
    n = 0
    for ch in _COL_RE.match(ref).group(1):
        n = n * 26 + ord(ch) - 64
    return n


def _is_date_code(code: str) -> bool:
    c = re.sub(r'"[^"]*"|\[[^\]]*\]|\.', "", code or "").lower()
    return bool(re.search(r"[dmyhs]", c)) and not re.fullmatch(r"[0#,.%_ ()*\-?@;]*", c)


def _styles(z: zipfile.ZipFile) -> list[bool]:
    try:
        root = ET.fromstring(z.read("xl/styles.xml"))
    except KeyError:
        return []
    custom = {int(n.get("numFmtId")): n.get("formatCode") for n in root.findall("m:numFmts/m:numFmt", NS)}
    out = []
    for xf in root.findall("m:cellXfs/m:xf", NS):
        fid = int(xf.get("numFmtId") or 0)
        out.append(fid in _DATE_IDS or (fid in custom and _is_date_code(custom[fid])))
    return out


def _text(si) -> str:
    """Text of a shared/inline string: plain <t> and rich-text runs <r><t>, never phonetic runs."""
    parts = [t.text or "" for t in si.findall("m:t", NS)]
    parts += [t.text or "" for r in si.findall("m:r", NS) for t in r.findall("m:t", NS)]
    return "".join(parts)


def _shared(z: zipfile.ZipFile) -> list[str]:
    try:
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return [_text(si) for si in root.findall("m:si", NS)]


def _serial(v: str) -> str:
    f = float(v)
    base = _dt.datetime(1899, 12, 30) + _dt.timedelta(days=f)
    return base.strftime("%H:%M") if f < 1 else base.strftime("%Y-%m-%d")


def _filter_rows(ref: str | None):
    """AutoFilter range 'A10:M129' -> (header_row, last_row); None when absent or unreadable."""
    m = re.fullmatch(r"\$?[A-Z]+\$?(\d+):\$?[A-Z]+\$?(\d+)", ref or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def read_workbook(path) -> list[tuple[str, list[tuple[int, dict]]]]:
    with zipfile.ZipFile(path) as z:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = {r.get("Id"): r.get("Target") for r in rels}
        dates, strings, out = _styles(z), _shared(z), []
        for sh in wb.findall("m:sheets/m:sheet", NS):
            if (sh.get("state") or "visible") != "visible":
                continue
            t = target[sh.get(_R)].lstrip("/")
            t = t if t.startswith("xl/") else "xl/" + t
            rows, hidden, filt, depth = [], [], None, 0
            with z.open(t) as fh:
                for ev, el in ET.iterparse(fh, events=("start", "end")):
                    if ev == "start":
                        depth += 1
                        continue
                    depth -= 1
                    if el.tag == "{%s}autoFilter" % _M:
                        # an ACTIVE sheet filter only: a direct child of <worksheet> with criteria. A bare
                        # autoFilter (dropdowns, nothing filtered) or one in a customSheetView hides nothing.
                        # a filterColumn counts only with criteria inside (filters, customFilters, top10 ...)
                        if depth == 1 and any(len(fc) for fc in el.findall("m:filterColumn", NS)):
                            filt = _filter_rows(el.get("ref"))
                        continue
                    if el.tag != "{%s}row" % _M:
                        continue
                    is_hidden = el.get("hidden") in ("1", "true")
                    vals = {}
                    for c in el.findall("m:c", NS):
                        typ, v = c.get("t"), c.find("m:v", NS)
                        if typ == "inlineStr":
                            is_ = c.find("m:is", NS)
                            val = _text(is_) if is_ is not None else ""
                        elif v is None or v.text is None:
                            continue
                        elif typ == "s":
                            val = strings[int(v.text)]
                        elif typ in ("str", "e"):
                            val = v.text
                        elif typ == "b":
                            val = v.text == "1"
                        else:
                            s = int(c.get("s") or 0)
                            if s < len(dates) and dates[s]:
                                val = _serial(v.text)
                            else:
                                f = float(v.text)
                                val = int(f) if f.is_integer() else f
                        if val != "":
                            vals[_col(c.get("r"))] = val
                    if vals:
                        (hidden if is_hidden else rows).append((int(el.get("r")), vals))
                    el.clear()
            if filt and hidden:
                rows = sorted(rows + [r for r in hidden if filt[0] < r[0] <= filt[1]], key=lambda r: r[0])
            out.append((sh.get("name"), rows))
    return out
