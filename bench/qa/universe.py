"""The data the oracles are computed from: the MASTER LOGS index (docs table of the Gmail index SQLite) and the cover
sheet cache index. Read-only, and written independently of zevbot/transmittals.py so the oracle is not the bot's own
code read back (the rules are the documented ones: docs/COVER_SHEETS.md)."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

SUBMITTAL_TYPES = ("SD", "MAT", "MS", "TEC", "PRQ", "RFI", "SAM")
OTHER_TYPES = ("WIR", "MIR", "NCR", "SOR", "WFI", "CVI")
FRESH_CLEAN, FRESH_SIGNED, COMMENTED = "fresh_clean", "fresh_signed", "commented"
FULL, FULL_RETURNED, COMMENT = "full", "full_returned", "comment_sheet"
COMMENT_KINDS = (COMMENT, "comment_sheet_2", "comment_sheet_3", "comment_sheet_4")
DECIDED = {"A", "B", "C", "D"}


@dataclass
class Rev:
    rev: int
    ref: str            # the full project reference
    title: str
    status: str
    sent: str
    returned: str
    typ: str

    @property
    def code(self) -> str:
        return (self.status or "").strip().upper()

    @property
    def is_returned(self) -> bool:
        """Documented rule: a returned revision has a decision code or a return date; a withdrawn one never is."""
        if self.code == "W":
            return False
        return bool(self.returned) or self.code in DECIDED


@dataclass
class Universe:
    revs: dict = field(default_factory=dict)          # key -> {rev: Rev}
    cache: dict = field(default_factory=dict)         # key -> {rev: {kind: basis}}
    disc_of: dict = field(default_factory=dict)       # (type, num) -> [keys]

    @classmethod
    def load(cls, gmail_index: Path, cache_index: Path | None) -> "Universe":
        u = cls()
        con = sqlite3.connect(f"file:{Path(gmail_index).as_posix()}?mode=ro", uri=True)
        rows = con.execute("select ref, ref_key, ref_type, title, rev_num, sent_date, return_date, status, "
                           "coalesce(source,'') from docs where ref_key is not null").fetchall()
        con.close()
        best: dict = {}
        for full, key, typ, title, rev, sent, ret, status, source in rows:
            parts = str(key or "").upper().split("-")
            if len(parts) != 3 or not parts[2].isdigit() or rev is None or int(rev) < 0:
                continue
            k = f"{parts[0]}-{parts[1]}-{int(parts[2]):04d}"
            r = Rev(int(rev), str(full or k), " ".join(str(title or "").split()), str(status or ""),
                    str(sent or "")[:10], str(ret or "")[:10], parts[0])
            score = (source == "master_logs", bool(r.title), bool(r.status))
            cur = best.get((k, r.rev))
            if cur is None or score > cur[0]:
                best[(k, r.rev)] = (score, r)
        for (k, rv), (_s, r) in best.items():
            u.revs.setdefault(k, {})[rv] = r
        for k in u.revs:
            t, d, n = k.split("-")
            u.disc_of.setdefault((t, int(n)), []).append(k)
        if cache_index and Path(cache_index).is_file():
            con = sqlite3.connect(f"file:{Path(cache_index).as_posix()}?mode=ro", uri=True)
            has_basis = any(r[1] == "basis" for r in con.execute("pragma table_info(sheets)"))
            for t, d, n, rv, kind, basis in con.execute(
                    "select ref_type, discipline, num, rev_num, kind, " + ("basis" if has_basis else "null")
                    + " from sheets"):
                u.cache.setdefault(f"{t}-{d}-{int(n):04d}", {}).setdefault(int(rv), {})[kind] = basis
            con.close()
        return u

    # ---------- questions the oracles ask ----------
    def keys(self, types=SUBMITTAL_TYPES) -> list[str]:
        return sorted(k for k in self.revs if k.split("-")[0] in types)

    def latest(self, key: str) -> Rev | None:
        r = self.revs.get(key) or {}
        return r[max(r)] if r else None

    def have(self, key: str, rev: int) -> dict:
        return (self.cache.get(key) or {}).get(rev, {})

    def expected_send(self, key: str, rev: int, kind: str) -> tuple[str, list[str]]:
        """(the kind wanted, the cached kinds that should go out) by the documented rules (docs/COVER_SHEETS.md):
        plain = MASTER LOGS decides (returned -> commented copy, else fresh); commented = cover + its comment
        sheet(s); comment_sheet = the sheet(s) alone; full = the returned package (+ sheets not in it) after a
        return, else the package as submitted."""
        rec = (self.revs.get(key) or {}).get(rev)
        have = self.have(key, rev)
        returned = bool(rec and rec.is_returned)
        sheets = [k for k in COMMENT_KINDS if k in have]
        fresh = [k for k in (FRESH_CLEAN, FRESH_SIGNED) if k in have]
        if kind == "fresh":
            return "fresh", fresh
        if kind in (FRESH_CLEAN, FRESH_SIGNED):
            return kind, [kind] if kind in have else []
        if kind == COMMENT:
            return COMMENT, sheets
        if kind == FULL:
            order = (FULL_RETURNED, FULL) if returned else (FULL, FULL_RETURNED)
            main = next((k for k in order if k in have), None)
            if main is None:
                return FULL, []
            out = [main]
            if returned:
                out += [k for k in sheets if not (main == FULL_RETURNED and have.get(k) == "in_full")]
            return FULL, out
        if kind == COMMENTED or (not kind and returned):
            return COMMENTED, ([COMMENTED] + sheets) if COMMENTED in have else []
        return "fresh", fresh


# ---------- reading the bot's messages back (for the fact and file checks) ----------
FILE_LABEL = {"Fresh clean": FRESH_CLEAN, "Fresh signed": FRESH_SIGNED, "Commented": COMMENTED,
              "Full submittal": FULL, "Full submittal returned": FULL_RETURNED}
_FILE_NAME = re.compile(r"^(?P<ref>.+?) Rev (?P<rev>\d{2}) (?P<label>Fresh clean|Fresh signed|Commented|"
                        r"Full submittal returned|Full submittal|Comment sheet(?: part (?P<part>\d))?)\.pdf$")


def parse_file_name(name: str) -> tuple[str, int, str] | None:
    """'HVP-PLAZA-MAT-LAN-NGB-KES-0042 Rev 02 Commented.pdf' -> (full ref, 2, 'commented')."""
    m = _FILE_NAME.match(name or "")
    if not m:
        return None
    label = m.group("label")
    if label.startswith("Comment sheet"):
        kind = COMMENT if not m.group("part") else f"comment_sheet_{m.group('part')}"
    else:
        kind = FILE_LABEL[label]
    return m.group("ref"), int(m.group("rev")), kind


def key_of_full(full: str) -> str | None:
    """'HVP-PLAZA-MAT-LAN-NGB-KES-0042' -> 'MAT-LAN-0042' (type and discipline are the parts before NGB)."""
    p = str(full or "").upper().split("-")
    for i, part in enumerate(p):
        if part in SUBMITTAL_TYPES + OTHER_TYPES and i + 1 < len(p) and p[-1].isdigit():
            return f"{part}-{p[i + 1]}-{int(p[-1]):04d}"
    return None


def fmt_date(iso: str) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return ""
    return f"{d.day} {d.strftime('%b')} {d.year}"
