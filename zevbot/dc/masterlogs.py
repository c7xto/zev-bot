"""MASTER LOGS workbook: safe read (byte-copy -> parse the copy -> delete the copy) and row index.

The original workbook is only ever opened for reading by shutil.copyfile; it is never written to,
renamed or locked. Changes are checked at most every `check_seconds` (mtime + size).

Each message starts a fresh process, so the parsed rows are also cached on disk (`cache_path`, by
default .sessions/dc_index.json, gitignored and local only), keyed by the workbook's path hash,
mtime and size plus a format version. Any change to the workbook invalidates the cache.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from zevbot import profile as P
from zevbot.dc.refs import collapse_extra_zero, parse_refs, rev_num
from zevbot.dc.xlsx import read_workbook

# (field, regex on the normalised header text); first match wins per column, earlier fields first.
# The schema is the owner's workbook layout, so it is profile data (masterlogs.columns, masterlogs.skip_sheet_rx);
# the parsing below stays here.
_HDR = [(f, rx) for f, rx in P.get_list("masterlogs.columns")]
_COLS_ID = hashlib.sha256(json.dumps(_HDR).encode("utf-8")).hexdigest()[:12]     # new column rules: parse again
_SKIP_SHEET = re.compile(P.get_str("masterlogs.skip_sheet_rx"))
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                         "nov", "dec"), 1)}


def _norm_hdr(v) -> str:
    return re.sub(r"\s+", " ", str(v or "").replace("\n", " ")).strip().lower().rstrip(":")


def map_header(rows):
    """First row in the top 15 with a ref column -> (row_no, {field: col}). A sub-header row fills gaps."""
    for idx, (rn, cells) in enumerate(rows[:15]):
        hdr = {c: _norm_hdr(v) for c, v in cells.items() if v not in (None, "")}
        if not any(re.match(_HDR[0][1], h) for h in hdr.values()):
            continue
        if idx + 1 < len(rows):
            for c, v in rows[idx + 1][1].items():
                h = _norm_hdr(v)
                if h and (c not in hdr or re.search(r"corrective|close\s*out", hdr.get(c, ""))):
                    hdr[c] = h
        mapping = {}
        for c in sorted(hdr):
            for field, rx in _HDR:
                if re.search(rx, hdr[c]):
                    if field == "return" and "return" in mapping and re.match(r"^closed?\s*(out|date)", hdr[c]):
                        mapping["return_close"] = c
                    elif field not in mapping:
                        mapping[field] = c
                    break
        return rn, mapping
    return None, {}


def to_iso(v) -> str:
    """A cell date -> 'YYYY-MM-DD', or '' when it is not a readable date."""
    if v is None or v == "" or isinstance(v, bool):
        return ""
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    try:
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
        if m:
            return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        m = re.match(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$", s)
        if m:
            y = int(m.group(3))
            return _dt.date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1))).isoformat()
        m = re.match(r"^(\d{1,2})[\s\-/]([A-Za-z]{3})[A-Za-z]*[\s\-/,]+(\d{2,4})$", s)
        if m and m.group(2).lower() in _MONTHS:
            y = int(m.group(3))
            return _dt.date(y + 2000 if y < 100 else y, _MONTHS[m.group(2).lower()], int(m.group(1))).isoformat()
    except ValueError:
        return ""
    return ""


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


_STRAY_SPACE = re.compile(r"(?<=\S)-\s+(?=\S)|(?<=\S)\s+-(?=\S)")


def ref_parts(raw: str) -> tuple[str, list[dict]]:
    """(reference as shown, parse_refs result). A ONE-sided stray space inside a reference is closed
    ("XX-YY-MS-STR- AA-BB-0002" is one reference); a " - " separator ("...-0042 - 01", "... - RESUBMISSION")
    is left alone, and so is a gap right after a complete reference ("...-0042 -01"). When closing spaces
    breaks the parse ("...-0042 -R1"), the raw text is used."""
    raw = raw or ""

    def close(m):
        # a gap right after a complete reference is a suffix ("...-0042 -01", "...-0042 -<other ref>"), not a
        # stray space: keep it. Only a gap inside an unfinished reference ("...-MS-STR- AA-...") is closed.
        left = raw[:m.start()].split()
        return m.group(0) if left and parse_refs(left[-1].rstrip("-")) else "-"
    clean = _STRAY_SPACE.sub(close, raw)
    if clean != raw:
        parsed = parse_refs(clean)
        if parsed:
            return clean, parsed
    return raw, parse_refs(raw)


def parse_masterlogs(sheets) -> list[dict]:
    """[(sheet, [(row_no, {col: value})])] -> row dicts. Continuation rows inherit ref/title.
    Every sheet and every rev is kept; conflicting rows are kept apart, never merged."""
    out = []
    for name, rows in sheets:
        if _SKIP_SHEET.search(name or ""):
            continue
        hrow, m = map_header(rows)
        if not hrow or "ref" not in m:
            continue
        sent_source = "submitted"
        if "sent" not in m and "consultant_received" in m:
            # MT/MS/SD/TEC sheets log only "<consultant> Received Date" (the consultant's hard-copy stamp). It is the
            # sheet's one submission date, so it is the submitted date for answers and mail comparison.
            m = {**m, "sent": m["consultant_received"]}
            m.pop("consultant_received")
            sent_source = "consultant_received"
        has_sent, has_return = "sent" in m, "return" in m or "return_close" in m
        cur_ref = cur_title = cur_disc = None
        for rn, cells in rows:
            if rn <= hrow:
                continue

            def g(f, cells=cells):
                return _fmt(cells.get(m[f])) if f in m else ""

            ref, title = g("ref"), g("title")
            if re.match(r"(?i)^([a-z]{2,3}\s+)?ref\b|^submission date", ref):
                continue  # repeated header / sub-header row
            if ref:
                cur_ref, cur_title, cur_disc = ref, title or None, g("discipline") or None
            elif not cur_ref:
                continue
            rev, sent, ret, status, recv = g("rev"), g("sent"), g("return"), g("status"), g("consultant_received")
            if "return_close" in m and (g("return_close") or not to_iso(ret)):
                ret = g("return_close")  # the reply column of these sheets also holds words ("Closed", "Rejected")
            if not ref and not any((rev, sent, ret, status, recv)):
                continue
            clean_ref, parsed = ref_parts(cur_ref)
            if not parsed:
                continue
            p = parsed[0]
            if not rev and p["rev"]:
                rev = p["rev"]  # NCR/SOR refs may carry the revision as a _NN suffix
            out.append({
                "ref": clean_ref, "ref_key": p["key"], "ref_type": p["ref_type"],
                "discipline": (cur_disc or p["discipline"]), "title": title or cur_title or "",
                "rev": rev, "rev_num": rev_num(rev),
                "sent": to_iso(sent), "sent_raw": sent, "returned": to_iso(ret), "returned_raw": ret,
                "status_raw": status, "consultant_received": to_iso(recv), "sheet": name, "row": rn,
                "sent_source": sent_source, "has_sent": has_sent, "has_return": has_return,
            })
    # a typed extra zero ("...-00010") is the 4-digit key, unless the log also holds the 4-digit key: then they
    # are two documents and keep their own keys
    renamed = collapse_extra_zero({r["ref_key"] for r in out})
    for r in out:
        r["ref_key"] = renamed.get(r["ref_key"], r["ref_key"])
    best = {}
    for i, r in enumerate(out):  # latest = highest rev (last row on ties) per (sheet, key)
        k = (r["sheet"], r["ref_key"])
        if k not in best or (r["rev_num"], i) >= (out[best[k]]["rev_num"], best[k]):
            best[k] = i
    for i, r in enumerate(out):
        r["is_latest"] = best[(r["sheet"], r["ref_key"])] == i
    return out


def undated_sheets(rows, min_rows: int = 5) -> list[str]:
    """Sheets with `min_rows`+ rows but not one submission or return date: a renamed header, not an empty log."""
    n, dated = {}, set()
    for r in rows:
        n[r["sheet"]] = n.get(r["sheet"], 0) + 1
        if r.get("sent") or r.get("returned"):
            dated.add(r["sheet"])
    return sorted(s for s, c in n.items() if c >= min_rows and s not in dated)


def missing_columns(rows, min_rows: int = 5) -> tuple[list[str], list[str]]:
    """(sheets with no sent column, sheets with no return column) recognised; sheets under `min_rows` rows ignored."""
    n = {}
    for r in rows:
        n[r["sheet"]] = n.get(r["sheet"], 0) + 1
    return tuple(sorted({r["sheet"] for r in rows if r.get(k) is False and n[r["sheet"]] >= min_rows})
                 for k in ("has_sent", "has_return"))


def dated_counts(rows) -> dict:
    """{sheet: [rows with a sent date, rows with a return date]}."""
    out = {}
    for r in rows:
        c = out.setdefault(r["sheet"], [0, 0])
        c[0] += bool(r.get("sent"))
        c[1] += bool(r.get("returned"))
    return out


DROP_HOLD_S = 7 * 24 * 3600     # a lower level that stays this long is taken as intended (rows removed by hand)


def date_drops(base: dict, cur: dict, now: float) -> tuple[list[str], dict]:
    """(sheets whose dated rows fell sharply, new baseline). base: {sheet: [sent, returned, lost_since?]} from the last
    good sync, cur: dated_counts(). Sharp = 5+ rows and over a quarter gone; the good level is kept while it lasts."""
    lost, new = [], {}
    for sheet in sorted(set(base) | set(cur)):
        old, c = base.get(sheet), cur.get(sheet, [0, 0])
        if old and any(o - n >= 5 and n * 4 < o * 3 for o, n in zip(old[:2], c)):
            since = (old[2] if len(old) > 2 else None) or now
            if now - since < DROP_HOLD_S:
                lost.append(sheet)
                new[sheet] = [*old[:2], since]
                continue
        if sheet in cur:
            new[sheet] = [*c, None]
    return lost, new


def read_sheets_safely(src_path, tmp_dir=None):
    """Byte-copy the workbook to a temp file, parse the copy, always delete the copy."""
    fd, tmp = tempfile.mkstemp(suffix=".xlsx", prefix="zevbot_dc_", dir=tmp_dir)
    os.close(fd)
    try:
        shutil.copyfile(src_path, tmp)
        return read_workbook(tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


CACHE_VERSION = 8  # 8: has_sent / has_return per row;
# 2: filter-hidden rows kept, <consultant> Received Date as submitted; 3: stray spaces removed from refs;
#                    4: only active filters, one-sided stray spaces only; 5: no gap closed after a full ref; 6: 5-digit numbers keyed as 4; 7: only when no 4-digit twin


class MasterLogs:
    """Parsed rows of one workbook, re-checked at most every `check_seconds` (mtime + size).

    With `cache_path`, parsed rows are kept on disk between processes (keyed by mtime + size)."""

    def __init__(self, path, check_seconds: float = 600, clock=time.time, tmp_dir=None, cache_path=None):
        self.path = Path(path) if path else None
        self.check_seconds = float(check_seconds)
        self.clock = clock
        self.tmp_dir = tmp_dir
        self.cache_path = Path(cache_path) if cache_path else None
        self._rows: list[dict] | None = None
        self._stamp = None
        self._checked_at: float | None = None
        self._lock = threading.Lock()
        self.reads = 0
        self.cache_hits = 0

    def available(self) -> bool:
        return bool(self.path) and self.path.is_file()

    def _cache_id(self, stamp) -> dict:
        src = hashlib.sha256(str(self.path.resolve()).encode("utf-8")).hexdigest()[:16]
        return {"v": CACHE_VERSION, "cols": _COLS_ID, "src": src, "mtime_ns": stamp[0], "size": stamp[1]}

    def _load_cache(self, stamp):
        if not self.cache_path:
            return None
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or any(data.get(k) != v for k, v in self._cache_id(stamp).items()):
            return None
        rows = data.get("rows")
        return rows if isinstance(rows, list) and all(isinstance(r, dict) for r in rows) else None

    def _save_cache(self, stamp, rows) -> None:
        if not self.cache_path:
            return
        tmp = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".dc_index_", suffix=".tmp", dir=self.cache_path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({**self._cache_id(stamp), "rows": rows}, f, ensure_ascii=False)
            os.replace(tmp, self.cache_path)
            tmp = None
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def saved_at(self) -> float | None:
        """When the workbook was last saved (file mtime, epoch seconds), as of the last read; None before one."""
        return self._stamp[0] / 1e9 if self._stamp else None

    def rows(self) -> list[dict]:
        """Parsed rows; raises OSError / ValueError / zipfile errors when missing or unreadable."""
        with self._lock:
            now = self.clock()
            if self._rows is not None and self._checked_at is not None \
                    and 0 <= now - self._checked_at < self.check_seconds:
                return self._rows
            if not self.available():
                raise FileNotFoundError("MASTER LOGS workbook not found")
            st = os.stat(self.path)
            stamp = (st.st_mtime_ns, st.st_size)
            if self._rows is None or stamp != self._stamp:
                rows = self._load_cache(stamp)
                if rows is None:
                    rows = parse_masterlogs(read_sheets_safely(self.path, self.tmp_dir))
                    self.reads += 1
                    self._save_cache(stamp, rows)
                else:
                    self.cache_hits += 1
                self._rows, self._stamp = rows, stamp
            self._checked_at = now
            return self._rows
