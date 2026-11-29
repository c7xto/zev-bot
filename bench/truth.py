"""Ground truth for DC cases, read in place from MASTER LOGS + the Gmail index (real) or the synthetic fixtures.

The facts per reference key come straight from the log rows and the indexed consultant return mails, NOT from
the DC service's answer logic (no Gmail-vs-log merging, no display code), so the bench can catch a wrong
answer from the service:

    facts[key] = {"type", "title", "latest_rev", "latest_status" (plain words of the latest rev's log status),
                  "any_status" (plain words of every rev's log status and every indexed return code),
                  "gmail_status" (plain words of returns for the latest rev), "returned" (latest rev)}

Real data never leaves this process: cases name a SLOT (e.g. "an RFI whose latest status is Responded,
pick 2"); the slot is resolved here at run time, and reports only ever show case ids and slot specs.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sqlite3
import tempfile
from pathlib import Path

from zevbot.dc.codes import plain_status
from zevbot.dc.masterlogs import MasterLogs
from zevbot.dc.refs import parse_refs
from bench.textutil import norm

_WORD = re.compile(r"[a-z]{3,}")
_STOPWORDS = set("""the and for with from into over under of to in on at by a an or as is are was were be this that
works work system systems details detail installation supply proposed submittal submission material materials
method statement shop drawing drawings request inspection approval type""".split())


def _mail_dates(path: Path | None) -> dict[str, dict[str, set[str]]]:
    """ref -> {"submission": {YYYY-MM-DD}, "return": {...}}: the calendar days of the indexed mails (read-only)."""
    out: dict[str, dict[str, set[str]]] = {}
    if not path or not Path(path).exists():
        return out
    con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro&immutable=1", uri=True)
    try:
        for refs, date, direction in con.execute("select refs, date, direction from gmail "
                                                 "where direction in ('submission', 'return')"):
            try:
                keys = [str(k).upper() for k in json.loads(refs or "[]")]
            except (TypeError, ValueError):
                continue
            for k in keys:
                out.setdefault(k, {}).setdefault(direction, set()).add(str(date or "")[:10])
    finally:
        con.close()
    return out


def _gmail_status_map(path: Path | None) -> dict[str, list[tuple[int | None, str]]]:
    """key -> [(rev or None, code)] from indexed return mails (read-only, immutable)."""
    out: dict[str, list] = {}
    if not path or not Path(path).exists():
        return out
    con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro&immutable=1", uri=True)
    try:
        for refs, status, direction in con.execute("select refs, status, direction from gmail where status is not null"):
            try:
                st = json.loads(status)
            except (TypeError, ValueError):
                continue
            if not isinstance(st, dict):
                continue
            for k, v in st.items():
                rev, code = None, None
                if isinstance(v, dict):
                    code = v.get("status")
                    try:
                        rev = int(str(v.get("rev")))
                    except (TypeError, ValueError):
                        rev = None
                elif isinstance(v, str):
                    code = v
                if code:
                    out.setdefault(k, []).append((rev, str(code)))
    finally:
        con.close()
    return out


class Truth:
    def __init__(self, master_path, gmail_path=None, source: str = "real", tmp_dir=None):
        self.source = source
        self.master_path = Path(master_path)
        self.gmail_path = Path(gmail_path) if gmail_path else None
        self._tmp = tmp_dir or tempfile.mkdtemp(prefix="bench_truth_")
        ml = MasterLogs(self.master_path, 600, tmp_dir=self._tmp, cache_path=None)
        self.rows = ml.rows()
        self.gmail = _gmail_status_map(self.gmail_path)
        self.mail_dates = _mail_dates(self.gmail_path)   # docs/DC.md: a mail within 7 days of a log date is the
        self.facts = self._build()                       # same event and its date is the one shown
        self.all_keys = set(self.facts) | set(self.gmail)

    def _build(self) -> dict:
        by: dict[str, list[dict]] = {}
        for r in self.rows:
            if r.get("ref_key"):
                by.setdefault(r["ref_key"], []).append(r)
        facts = {}
        for key, rs in by.items():
            # a blank revision cell reads as Rev 0 (the first issue)
            def rn(r):
                return max(r.get("rev_num") if r.get("rev_num") is not None else 0, 0)
            top_rev = max(rn(r) for r in rs)
            same = [r for r in rs if rn(r) == top_rev]
            # a revision logged twice: the row logged last stands (owner rule: a withdrawn row is replaced by the
            # latest reissue, and a later withdrawal replaces the earlier issue)
            top = same[-1]
            t = top.get("ref_type") or key.split("-")[0]
            lrev = top.get("rev_num")
            g = self.gmail.get(key, [])
            gm = {plain_status(c, t) for rev, c in g if rev is None or rev == lrev}
            facts[key] = {
                "type": t, "title": top.get("title") or "", "full_ref": top.get("ref") or key,
                "latest_rev": lrev, "latest_status": plain_status(top.get("status_raw"), t),
                "any_status": {plain_status(r.get("status_raw"), t) for r in rs} | {plain_status(c, t) for _, c in g},
                "gmail_status": gm, "returned": bool(top.get("returned") or top.get("returned_raw")),
                # for list checks: the latest row's dates, and every title the item ever had
                "sent_date": top.get("sent") or "", "returned_date": top.get("returned") or "",
                "titles": sorted({r.get("title") or "" for r in rs} - {""}),
            }
        return facts

    def keys_with_topic(self, words: list[str]) -> set[str]:
        """Keys with ANY revision title holding one of `words` (alternate spellings) from a word start, spaces
        ignored: 'waterproofing' also finds 'Water Proofing'; 'tile' finds 'Tiles' but not 'Geotextile' or
        'Cantilever'. Independent of the service's word matching."""
        ws = [re.sub(r"[^a-z0-9]", "", norm(w)) for w in words if w]
        out = set()
        for k, f in self.facts.items():
            for t in f["titles"]:
                toks = re.findall(r"[a-z0-9]+", norm(t))
                tails = ["".join(toks[i:]) for i in range(len(toks))]
                if any(w and tail.startswith(w) for w in ws for tail in tails):
                    out.add(k)
                    break
        return out

    # ------------------------------------------------------------ slots
    def pick(self, type_: str | None = None, status: str | None = None, idx: int = 0,
             titled: bool = False, min_title_words: int = 0) -> str | None:
        """Deterministic: keys sorted, filtered, idx taken modulo the count. None when nothing matches."""
        keys = []
        for k in sorted(self.facts):
            f = self.facts[k]
            if type_ and f["type"] != type_:
                continue
            if status and f["latest_status"] != status:
                continue
            if titled and not f["title"]:
                continue
            if min_title_words and len(self.title_words(k)) < min_title_words:
                continue
            if f["gmail_status"] and f["latest_status"] not in f["gmail_status"]:
                continue   # log and mail disagree: not a clean truth case
            keys.append(k)
        if not keys:
            return None
        return keys[idx % len(keys)]

    def title_words(self, key: str) -> list[str]:
        t = norm(self.facts.get(key, {}).get("title", ""))
        return [w for w in _WORD.findall(t) if w not in _STOPWORDS]

    def keys_with_words(self, words: list[str]) -> set[str]:
        """Keys whose latest title holds every word (substring on normalised title)."""
        ws = [norm(w) for w in words if w]
        return {k for k, f in self.facts.items() if ws and all(w in norm(f["title"]) for w in ws)}

    def keys_in(self, text: str) -> list[str]:
        return list(dict.fromkeys(r["key"] for r in parse_refs(text or "")))

    def known(self, key: str) -> bool:
        return key in self.all_keys

    def acceptable(self, key: str) -> set[str]:
        """Status words an answer about `key` may use without being a hallucination."""
        f = self.facts.get(key)
        neutral = {"Not recorded yet", "Returned, decision not recorded yet", "Not clear from the log", "Under review",
                   "Awaiting decision", "Returned, code not logged yet"}   # the director wording of the first two
        if not f:
            return neutral
        return set(f["any_status"]) | set(f["gmail_status"]) | neutral

    def expected_status(self, key: str) -> set[str]:
        """The latest status words, or the indexed return's words for the same rev."""
        f = self.facts.get(key)
        if not f:
            return set()
        return {f["latest_status"]} | set(f["gmail_status"])


def real_truth(cfg: dict | None, tmp_dir=None) -> Truth | None:
    """Truth from config paths (paths.master_logs / paths.gmail_index); None when the workbook is missing."""
    paths = (cfg or {}).get("paths") or {}
    m = paths.get("master_logs")
    if not m or not Path(m).exists():
        return None
    try:
        return Truth(m, paths.get("gmail_index"), "real", tmp_dir)
    except Exception:
        return None


def synthetic_truth(folder: Path) -> tuple[Truth, dict]:
    """Truth + DC paths over the synthetic fixtures (tests/fixtures/dc_synthetic.py), written into folder."""
    from tests.fixtures.dc_synthetic import FRESH_SYNC, make_gmail_index, make_workbook
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    wb = make_workbook(folder / "master_logs.xlsx")
    gi = folder / "gmail_index.sqlite"
    if gi.exists():
        gi.unlink()
    make_gmail_index(gi, FRESH_SYNC)
    t = Truth(wb, gi, "synthetic", str(folder))
    return t, {"master_logs": str(wb), "gmail_index": str(gi), "dc_discrepancies": str(folder / "disc.sqlite")}


def adversarial_truth(folder: Path) -> tuple[Truth, dict]:
    """Truth + DC paths over the adversarial fixtures (tests/fixtures/dc_adversarial.py): one invented reference per
    confusion pattern of real MASTER LOGS / mail data."""
    from tests.fixtures.dc_adversarial import build
    paths = build(Path(folder))
    return Truth(paths["master_logs"], paths["gmail_index"], "synthetic", str(folder)), paths


SYNTH_NOW = _dt.datetime(2026, 11, 9, 12, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()
