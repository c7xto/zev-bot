"""Counts-only snapshot of what the bot knows, can do, has learned and how healthy it is.

    python -m zevbot.brain.snapshot [--config PATH] [--run-bench] [--no-page]
    python -m zevbot.brain.snapshot --record-tests N [--failed M]     remember the result of the last test run

Writes <state>/brain/brain.json (this snapshot) and appends one line to <state>/brain/history.jsonl, then renders
<state>/brain/brain.html (scripts/brain_page.py). The state folder is outside Git.

COUNTS AND LABELS ONLY. No subject, name, phone number, address or message text goes in: every string passes `scrub`
(no "@", no run of 9 or more digits, no mail subject) before it is written, and the sources are read-only.
"""
from __future__ import annotations

import ast
import argparse
import json
import os
import re
import sqlite3
import sys
import threading
import unicodedata
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot import names
from zevbot import profile as P
from zevbot.brain import paths

SCHEMA = 1
REPO = paths.REPO

# ---------------------------------------------------------------- redaction
_AT = re.compile("[@＠]")
# a real date (year 19xx/20xx, month 01-12, day 01-31) with an optional time; "0501-23-4567" is not one
_ISO = re.compile(r"(?<!\d)(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)(?:[T ]\d{2}:\d{2}(?::\d{2})?)?")
_SEPARATORS = re.compile(r"(?<=\d)[\W_]+(?=\d)")   # anything that is not a letter or digit between two digits
_AR_DIGITS = str.maketrans("\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"
                           "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9", "01234567890123456789")
SHINGLE = 4   # a run of this many words of a mail subject is treated as the subject


def _strip_format(text: str) -> str:
    """Drop every format character (Unicode category Cf: zero-width, bidi marks and isolates, soft hyphen, U+061C,
    U+180E) before any check."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf" and c != "\u180e")


def unsafe(text: str) -> str | None:
    """Why a string may not be written: an @ sign, or a run of 9 or more digits (a phone number), else None. ISO dates
    and times are fine."""
    text = unicodedata.normalize("NFKC", _strip_format(text)).translate(_AR_DIGITS)
    if _AT.search(text):
        return "at-sign"
    flat = _SEPARATORS.sub("", _ISO.sub(" ", text))   # 050-123-4567, 050\u2013123\u20134567, 050:123:4567 -> one run
    if re.search(r"\d{9,}", flat):
        return "digit-run"
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", _strip_format(text)).lower())


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    """What to remember of a mail subject: the whole subject when it has fewer than n words (a 1-3 word subject is
    found as that exact run of words anywhere in a longer text), else every run of n words (a part of it is enough)."""
    w = _words(text)
    if not w:
        return set()
    if len(w) < n:
        return {" ".join(w)}
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


def holds_subject(text: str, subjects: set[str] | None) -> bool:
    """True when the text holds a known mail subject: a short subject as a run of its words, a long one by any n words."""
    if not subjects:
        return False
    w = _words(text)
    for n in range(1, SHINGLE + 1):
        if any(" ".join(w[i:i + n]) in subjects for i in range(len(w) - n + 1)):
            return True
    return False


def allowed_labels() -> set[str]:
    """Strings that come from this code (skill ids and labels, metric labels, lesson categories, statuses): never taken
    for a mail subject, whatever a subject says."""
    out = {"live", "off", "building", "General", "[removed]"}
    out |= {x for sid, label, *_ in SKILLS for x in (sid, label)}
    out |= {x for sid, label, _ in BUILDING for x in (sid, label)}
    out |= set(METRIC_LABEL.values()) | {c for c, _ in CATEGORIES}
    return out


def scrub(obj, subjects: set[str] | None = None, allow: set[str] | None = None):
    """(clean copy, how many strings were replaced). A string that is unsafe, or holds a known mail subject, becomes
    "[removed]". Strings in `allow` (labels written by this code) are exempt from the subject check only."""
    n = 0

    def _key(k: str) -> str:
        nonlocal n
        if unsafe(k):
            n += 1
            return "[removed]"
        return k

    def walk(x):
        nonlocal n
        if isinstance(x, dict):
            # keys come from code: only the unsafe check applies to them (a subject may not rename "status")
            return {(_key(k) if isinstance(k, str) else k): walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(v) for v in x]
        if isinstance(x, str):
            if unsafe(x) or (x not in (allow or ()) and holds_subject(x, subjects)):
                n += 1
                return "[removed]"
        return x
    return walk(obj), n


def violations(obj, subjects: set[str] | None = None, path: str = "") -> list[str]:
    """Where a snapshot breaks the rule (used by the tests): [json path: reason]."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += violations(k, subjects, f"{path}/key") if isinstance(k, str) else []
            out += violations(v, subjects, f"{path}/{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            out += violations(v, subjects, f"{path}[{i}]")
    elif isinstance(obj, str):
        why = unsafe(obj)
        if why:
            out.append(f"{path}: {why}")
        elif holds_subject(obj, subjects):
            out.append(f"{path}: mail subject")
    return out


# ---------------------------------------------------------------- knowledge
def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=0.5)   # a locked index is skipped, not waited for


def index_path(cfg: dict) -> Path | None:
    gi = paths.resolve(((cfg.get("paths") or {}).get("gmail_index")))
    if not gi or not gi.exists():
        gi = paths.state_root() / "gmail_index.sqlite"
    return gi if gi.exists() else None


def open_index(cfg: dict) -> sqlite3.Connection | None:
    """The mail index opened read-only once (None when missing or unreadable)."""
    gi = index_path(cfg)
    try:
        return _ro(gi) if gi else None
    except (sqlite3.Error, OSError):
        return None


def knowledge(cfg: dict, con: sqlite3.Connection | None = None) -> dict:
    out: dict = {"available": False}
    own = con is None
    con = open_index(cfg) if own else con
    if con is not None:
        try:
            try:
                q = lambda sql: con.execute(sql).fetchone()
                out.update({
                    "available": True,
                    "refs": q("select count(distinct ref_key) from docs where source='master_logs'")[0],
                    "revisions": q("select count(*) from docs where source='master_logs'")[0],
                    "mails_indexed": q("select count(*) from gmail")[0],
                })
                cur = dict(con.execute("select name, value from sync_cursor").fetchall())
                src = con.execute("select rows, indexed_at from sources where kind like 'master_logs%' "
                                  "order by indexed_at desc limit 1").fetchone()
                out["masterlogs_rows"] = src[0] if src else None
                out["last_masterlogs_sync"] = src[1] if src else None
                out["newest_mail_date"] = (cur.get("gmail_newest_date") or "")[:10] or None
                out["last_mail_sync"] = cur.get("gmail_last_sync")
            finally:
                if own:
                    con.close()
        except (sqlite3.Error, OSError, TypeError):
            out["available"] = False
    out.update(_approvals(cfg))
    return out


def _approvals(cfg: dict) -> dict:
    """Gate passes issued and approvals done, counted from the approvals store (read-only)."""
    out = {"gate_passes_issued": None, "approvals_done": None, "passes_by_state": {}}
    store = paths.resolve(((cfg.get("approvals") or {}).get("store_dir"))) or paths.state_root() / "approvals"
    f = Path(store) / "passes.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8")).get("passes") or {}
    except (OSError, ValueError):
        return out
    states: dict[str, int] = {}
    for p in data.values():
        st = str((p or {}).get("state") or "?")[:24]
        states[st] = states.get(st, 0) + 1
    out.update(gate_passes_issued=len(data), approvals_done=states.get("DONE", 0), passes_by_state=states)
    return out


# ---------------------------------------------------------------- skills
# id, label, files that must exist (else "building"), config switch that must be on (else "off"), bench metric
SKILLS = [
    ("gatepass_photo", "Gate pass from photo", ["zevbot/gatepass/flow.py"], "media.enabled", "f1.GATEPASS"),
    ("plate_card", "Plate from registration card", ["zevbot/gatepass/ocr.py"], "media.enabled", "f1.GATEPASS"),
    ("delivery_table", "Delivery-note table rows", ["zevbot/gatepass/pdfpages.py"], "media.enabled", "f1.GATEPASS"),
    ("dc_en", "DC lookup, English", ["zevbot/dc/service.py"], None, "groups.dc_en"),
    ("dc_ar", "DC lookup, Arabic", ["zevbot/dc/arabic.py", str(P.active().root / "arabic_topics.json")], None, "groups.dc_ar"),
    ("bare_number", "Bare-number handling", ["zevbot/dc/numbers.py"], None, "groups.dc_number"),
    ("submittal_lists", "Submittal lists", ["zevbot/dc/submittal_ask.py", "zevbot/dc/submittals.py"], None, "submittals"),
    ("digest", "Morning submittal digest", ["zevbot/dc/digest.py"], "digest.enabled", None),
    ("approvals", "Gate pass approvals", ["zevbot/approvals/engine.py"], "approvals.enabled", "f1.APPROVAL_COMMAND"),
    ("fair_queue", "Fair queue and send pacing", ["zevbot/outbox.py"], None, None),
    ("watchdog", "Watchdog", ["zevbot/watchdog.py"], None, None),
]
BUILDING = [  # capabilities with their own files; "building" until the files exist
    ("brain_page", "Brain page", ["zevbot/brain/snapshot.py", "scripts/brain_page.py"]),
]
METRIC_LABEL = {"f1.GATEPASS": "gate pass F1", "f1.APPROVAL_COMMAND": "approval F1", "groups.dc_en": "DC bench",
                "groups.dc_ar": "DC bench", "groups.dc_number": "DC bench", "submittals": "submittal bench"}


def _cfg_on(cfg: dict, dotted: str | None) -> bool:
    if not dotted:
        return True
    cur = cfg
    for part in dotted.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return bool(cur)


def _node(d: dict, dotted: str | None):
    cur = d
    for part in (dotted or "").split("."):
        if not part:
            return None
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def _jsonl(path: Path, limit: int = 2000) -> list[dict]:
    """The object lines of a jsonl file: bad bytes, bad JSON and non-object lines are skipped, the rest kept."""
    out = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return out
    for ln in text.splitlines()[-limit:]:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def latest_bench(bdir: Path) -> dict | None:
    """The newest line of bench_history.jsonl, else None."""
    last = None
    for d in _jsonl(bdir / "bench_history.jsonl"):
        if d.get("tag") == "heldout" or d.get("subset"):   # a held-out or --cases run says nothing about the whole bot
            continue
        last = d
    return last


def _report_fallback() -> dict | None:
    """No bench history yet: the newest saved bench/reports JSON as a one-off line."""
    best = None
    for f in sorted(names.private_path("bench", "reports", repo=REPO).glob("20*.json")):
        try:
            s = json.loads(f.read_text(encoding="utf-8")).get("summary") or {}
        except (OSError, ValueError):
            continue
        if s.get("intent") and (s.get("meta") or {}).get("tag", "") != "heldout":
            best = s
    if not best:
        return None
    intent, dc = best.get("intent") or {}, best.get("dc") or {}
    per = intent.get("per_class") or {}
    return {"at": (best.get("meta") or {}).get("date"), "intent_accuracy": intent.get("accuracy"),
            "route_accuracy": intent.get("route_accuracy"), "dc_n": dc.get("n"), "dc_correct": dc.get("correct_rate"),
            "hallucination_rate": dc.get("hallucination_rate"), "hallucinated": dc.get("hallucinated"),
            "claims": dc.get("claims"), "f1": {k: (per.get(k) or {}).get("f1") for k in per}, "groups": {},
            "cases_run": (best.get("meta") or {}).get("cases_run")}


def _submittals_bench() -> dict | None:
    best = None
    for f in sorted(names.private_path("bench", "reports", repo=REPO).glob("submittals-*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("cases"):
                best = {"rate": round(d["passed"] / d["cases"], 4), "n": d["cases"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return best


def skills(cfg: dict, bench: dict | None) -> list[dict]:
    out = []
    sub = _submittals_bench()
    for sid, label, files, switch, metric in SKILLS:
        have = all((REPO / f).exists() for f in files)
        status = "building" if not have else ("live" if _cfg_on(cfg, switch) else "off")
        acc, n = None, None
        if metric == "submittals":
            acc, n = (sub or {}).get("rate"), (sub or {}).get("n")
        elif metric and bench:
            node = _node(bench, metric)
            if isinstance(node, dict):
                acc, n = node.get("rate"), node.get("n")
            else:
                acc = node
        out.append({"id": sid, "label": label, "status": status, "accuracy": acc, "n": n,
                    "metric": METRIC_LABEL.get(metric or "", "")})
    for sid, label, files in BUILDING:
        out.append({"id": sid, "label": label, "status": "live" if all((REPO / f).exists() for f in files) else "building",
                    "accuracy": None, "n": None, "metric": ""})
    return out


# ---------------------------------------------------------------- lessons
_BULLET = re.compile(r"^- \*\*(.+?)\*\*")


# a lesson is shown as its id and one of these categories (first keyword hit); its text is never copied
CATEGORIES = [
    ("Gate pass", ("gate pass", "gatepass", "mulkiya", "plate", "delivery", "album", "photo")),
    ("Approvals", ("approval", "approve", "cm ", "re ", "stamp", "signature")),
    ("Arabic", ("arabic", "\u0639\u0631\u0628")),
    ("Bare numbers", ("bare number", "item number", "search key")),
    ("Document control", ("dc ", "dc-", "master", "submittal", "reference", "revision", "log", "gmail", "mail", "topic")),
    ("Sending and queue", ("send", "reply", "outbox", "queue", "fair", "ban", "pacing", "cap")),
    ("Bench and tests", ("bench", "test", "hallucination", "accuracy", "review")),
    ("Brain page", ("brain",)),
]


def category(title: str) -> str:
    low = (title or "").lower() + " "
    for name, keys in CATEGORIES:
        if any(k in low for k in keys):
            return name
    return "General"


def lessons(path: Path | None = None) -> dict:
    """Count of lines and lessons in bench/live/LESSONS.md and the 5 newest as (ordinal id, category). The text of a
    lesson is never copied: it may name a person, a plate or a subject."""
    path = path or names.private_path("bench", "live", "LESSONS.md", repo=REPO)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {"lines": 0, "count": 0, "newest": []}
    items = []
    for ln in lines:
        m = _BULLET.match(ln)
        if m:
            items.append(category(m.group(1)))
    newest = [{"id": f"L{i + 1}", "category": c} for i, c in list(enumerate(items))[-5:]][::-1]
    return {"lines": len(lines), "count": len(items), "newest": newest}


def gp_lessons(bdir: Path | None = None) -> dict:
    """How many gate pass corrections the bot has learned from (<brain>/gatepass_lessons.jsonl, written by
    zevbot.gatepass.correct.LessonLog): {"count", "by_field": {"plate": n, ...}}. Counts only: the lines hold masked values
    and are never copied here."""
    bdir = bdir or paths.brain_dir()
    by: dict[str, int] = {}
    n = 0
    for d in _jsonl(Path(bdir) / "gatepass_lessons.jsonl", 5000):
        f = d.get("field")
        if isinstance(f, str) and f in ("plate", "material", "driver", "vtype", "photos"):
            by[f] = by.get(f, 0) + 1
            n += 1
    return {"count": n, "by_field": dict(sorted(by.items()))}


def bank_lessons(bdir: Path | None = None) -> dict:
    """The correction and lesson bank (<brain>/lessons.jsonl, zevbot/brain/lessons.py): {"count", "by_feature":
    {feature: {status: n}}}. Counts only: no word of a lesson is copied here."""
    from zevbot.brain import lessons as bank
    return bank.counts(bank.read(Path(bdir or paths.brain_dir()) / bank.FILE))


# ---------------------------------------------------------------- health
def tests_defined() -> int:
    """Test functions in tests/ (a count of `def test_*`, no run)."""
    n = 0
    for f in (REPO / "tests").rglob("test_*.py"):
        try:
            n += sum(1 for node in ast.walk(ast.parse(f.read_text(encoding="utf-8")))
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"))
        except (OSError, SyntaxError, ValueError):
            continue
    return n


def health(bench: dict | None, bdir: Path) -> dict:
    rec = {}
    try:
        rec = json.loads((bdir / "tests.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        pass
    if not isinstance(rec, dict):
        rec = {}
    b = bench if isinstance(bench, dict) else {}
    f1 = b.get("f1") if isinstance(b.get("f1"), dict) else {}
    return {
        "tests_defined": tests_defined(),
        "tests_last_run": rec.get("count"), "tests_failed": rec.get("failed"), "tests_run_at": rec.get("at"),
        "hallucination_rate": b.get("hallucination_rate"), "hallucinated_claims": b.get("hallucinated"),
        "claims": b.get("claims"), "intent_accuracy": b.get("intent_accuracy"), "route_accuracy": b.get("route_accuracy"),
        "dc_correct": b.get("dc_correct"), "dc_cases": b.get("dc_n"),
        "gatepass_f1": f1.get("GATEPASS"),
        "bench_at": b.get("at"), "bench_cases": b.get("cases_run"),
    }


# ---------------------------------------------------------------- growth
def flat(snap: dict) -> dict:
    """The numbers a history line keeps (and growth compares)."""
    k, h = snap["knowledge"], snap["health"]
    f = {f"k_{x}": k.get(x) for x in ("refs", "revisions", "masterlogs_rows", "mails_indexed", "gate_passes_issued",
                                         "approvals_done")}
    f.update({"lessons": snap["lessons"]["count"], "gp_lessons": (snap.get("gp_lessons") or {}).get("count"),
              "bank_lessons": (snap.get("bank_lessons") or {}).get("count"),
              "tests_defined": h["tests_defined"], "tests_last_run": h["tests_last_run"],
              "hallucination_rate": h["hallucination_rate"], "intent_accuracy": h["intent_accuracy"],
              "dc_correct": h["dc_correct"], "gatepass_f1": h["gatepass_f1"],
              "skills_live": sum(1 for s in snap["skills"] if s["status"] == "live")})
    return f


def read_history(path: Path, limit: int = 400) -> list[dict]:
    return _jsonl(path, limit)


def growth(now: dict, prev: dict | None) -> dict:
    """Change of every number since the previous history line (empty when there is none)."""
    if not prev:
        return {"since": None, "delta": {}}
    pf = prev.get("n") if isinstance(prev.get("n"), dict) else {}
    delta = {}
    for k, v in now.items():
        o = pf.get(k)
        if isinstance(v, (int, float)) and isinstance(o, (int, float)):
            delta[k] = round(v - o, 4)
    return {"since": prev.get("at"), "delta": delta}


# ---------------------------------------------------------------- build / write
def build(cfg: dict, bdir: Path | None = None, now: datetime | None = None, history: list[dict] | None = None,
          con: sqlite3.Connection | None = None) -> dict:
    bdir = bdir or paths.brain_dir()
    now = now or datetime.now().astimezone()
    bench = latest_bench(bdir) or _report_fallback()
    snap = {"schema": SCHEMA, "at": now.isoformat(timespec="seconds"), "knowledge": knowledge(cfg, con)}
    snap["skills"] = skills(cfg, bench)
    snap["lessons"] = lessons()
    snap["gp_lessons"] = gp_lessons(bdir)
    snap["bank_lessons"] = bank_lessons(bdir)
    snap["health"] = health(bench, bdir)
    hist = history if history is not None else read_history(bdir / "history.jsonl")
    snap["growth"] = growth(flat(snap), hist[-1] if hist else None)
    return snap


# words a one-word subject may reduce to ("Status", "Update", "Re:") without that word being blanked everywhere
COMMON_WORDS = set("""status update updates report reminder urgent hello thanks thank request requests review reviews
approved approval pending submittal submittals drawing drawings material materials project invoice payment attached
attachment meeting schedule documents document comments comment revision revised returned submitted rejected closed
open info information fyi action required follow followup test live off building general none unknown""".split())


def _vocabulary() -> set[str]:
    """Words of the labels this code writes: never a mail subject on their own."""
    return {w for label in allowed_labels() for w in _words(label)} | COMMON_WORDS


def _subjects(con: sqlite3.Connection | None) -> set[str]:
    """Word runs (shingles) of the mail subjects the snapshot must never contain: a guard, read-only. A subject of 6+
    characters counts, but one that reduces to a single common word (or a word of our own labels, or under 8 letters)
    is skipped, so "Status" or "*** STATUS ***" cannot blank a value."""
    if con is None:
        return set()
    try:
        vocab = _vocabulary()
        out: set[str] = set()
        for (s,) in con.execute("select distinct subject from gmail where length(subject)>=6 limit 20000"):
            if not s:
                continue
            sh = shingles(s)
            if len(sh) == 1 and " " not in next(iter(sh)):
                w = next(iter(sh))
                if len(w) < 8 or w in vocab:
                    continue
            out |= sh
        return out
    except sqlite3.Error:
        return set()


HISTORY_KEEP = 2000   # lines kept in history.jsonl


def _append_history(path: Path, line: dict) -> bool:
    """Append one history line unless nothing changed since the last one (counts and skills equal); keep the last
    HISTORY_KEEP lines. True when a line was written."""
    last = (_jsonl(path, 1) or [None])[-1]
    if last and last.get("n") == line["n"] and last.get("skills") == line["skills"]:
        return False
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    try:
        if path.stat().st_size > HISTORY_KEEP * 1500:      # about 750 bytes a line: trim only when well over
            keep = path.read_text(encoding="utf-8", errors="replace").splitlines()[-HISTORY_KEEP:]
            path.write_text("\n".join(keep) + "\n", encoding="utf-8")
    except OSError:
        pass
    return True


def write(cfg: dict, bdir: Path | None = None, page: bool = True) -> dict:
    """Snapshot -> brain.json, a history line (when something changed) and the page. The state folder must exist."""
    bdir = bdir or brain_dir_for(cfg)
    if not bdir.parent.is_dir():
        raise FileNotFoundError("state folder missing")
    bdir.mkdir(exist_ok=True)
    con = open_index(cfg)                      # once: counts and the subject guard share it
    try:
        snap = build(cfg, bdir, con=con)
        snap, removed = scrub(snap, _subjects(con), allowed_labels())
    finally:
        if con is not None:
            con.close()
    snap["redacted_strings"] = removed
    tmp = bdir / "brain.json.tmp"
    tmp.write_text(json.dumps(snap, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, bdir / "brain.json")
    line = {"at": snap["at"], "n": flat(snap), "skills": {s["id"]: [s["status"], s["accuracy"]] for s in snap["skills"]}}
    _append_history(bdir / "history.jsonl", line)
    if page:
        try:
            from scripts import brain_page
            brain_page.render(bdir)
        except Exception as e:  # the snapshot stands without the page
            snap["page_error"] = type(e).__name__
    return snap


def brain_dir_for(cfg: dict, create: bool = False) -> Path:
    """<state>/brain, where <state> is the folder holding the configured gmail index (so a test config with a temp index
    never touches the real brain files); else the zevbot-state folder next to the main checkout. Never creates the
    state folder itself: with create=True the brain folder is made only when <state> exists."""
    gi = paths.resolve(((cfg.get("paths") or {}).get("gmail_index")))
    d = (Path(gi).parent / "brain") if gi else paths.brain_dir()
    if create and d.parent.is_dir():
        d.mkdir(exist_ok=True)
    return d


HOOK_SECONDS = 12.0   # the most the end of a sync waits for the snapshot


def snapshot_quietly(cfg: dict | None = None, seconds: float = HOOK_SECONDS) -> None:
    """For the end of zevbot.dc.sync: never raises, prints nothing, and gives up after `seconds` (a locked index, a slow
    disk): the work runs in a daemon thread, so a stuck snapshot cannot hold the sync."""
    def work():
        try:
            c = cfg or paths.find_config()
            write(c, brain_dir_for(c, create=True))
        except Exception:
            pass
    t = threading.Thread(target=work, name="brain-snapshot", daemon=True)
    t.start()
    t.join(seconds)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.brain.snapshot")
    ap.add_argument("--config", default=None)
    ap.add_argument("--no-page", action="store_true")
    ap.add_argument("--run-bench", action="store_true", help="run python -m bench.run once first (offline, no live calls)")
    ap.add_argument("--record-tests", type=int, default=None, help="record a test run: number of tests")
    ap.add_argument("--failed", type=int, default=0)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    cfg = paths.find_config(a.config)
    bdir = brain_dir_for(cfg, create=True)
    if not bdir.parent.is_dir():
        print(json.dumps({"error": "state folder missing"}))
        return 1
    if a.record_tests is not None:
        (bdir / "tests.json").write_text(json.dumps({"count": int(a.record_tests), "failed": int(a.failed),
                                                     "at": datetime.now().astimezone().isoformat(timespec="seconds")}),
                                         encoding="utf-8")
        print("recorded")
        return 0
    if a.run_bench:
        import subprocess
        subprocess.run([sys.executable, "-m", "bench.run"], cwd=REPO, timeout=1800)
    snap = write(cfg, bdir, page=not a.no_page)
    k = snap["knowledge"]
    print(json.dumps({"written": bdir.name, "refs": k.get("refs"), "mails": k.get("mails_indexed"),
                      "skills": len(snap["skills"]), "lessons": snap["lessons"]["count"],
                      "redacted": snap["redacted_strings"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
