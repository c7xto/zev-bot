"""Gate pass vision bench: the smart read (claude engine) vs the local OCR engine, field by field, on REAL photo sets.

    python -m bench.gatepass_vision_bench [--state DIR] [--extra-root DIR ...] [--max-cases 15] [--engines claude,local]
                                          [--interval 10] [--no-grade] [--dry-run] [--live-case 2026-11-25]

Cases (all data stays OUTSIDE git, under the state folder):
  * <state>/gatepass/work/<requester>/<photo id> + the draft sidecar <state>/gatepass/drafts/<requester>/<id>.json
    (photos, plate, driver, items). Truth = the sidecar of the pass; tier "issued" when approvals/passes.json says that
    pass is DONE or approved by the RE, else tier "draft" (a draft the requester saw; weaker truth).
  * --extra-root DIR (repeatable; e.g. the legacy bot's original photos later): every sub-folder is one case, its images are the
    photos, an optional truth.json {"plate": "DUBAI-C-12345", "driver": "...", "items": ["Item: 3"]} is the truth.
Photos only are sent (the sidecar does not keep the caption), so plate, emirate and driver come from the photos alone.
MATERIAL RULE (owner, 25 Nov): typed / said / list-photo material wins; otherwise the photos are checked for a visible load;
otherwise the vehicle is the item. So material is scored in TWO separate groups, neither excluded: "text_truth" (the truth's
material came from typed text, tag material_text, or from a list photo, tag list_photo; on a material_text case the engine is
given the truth item lines as the stand-in for the typed caption) and "photo_only" (everything else: the truth item came from
the load photos or the vehicle, and the engine gets no text). The report counts both. Tags per case: list_photo / no_list_photo, plant / non_plant, material_text (the material most likely came from the
caption: truth has items, no list photo, not plant) / no_material_text.

Per field (plate_number, plate_emirate, plate_code, driver, material_items, material_qty) the read is compared with the
truth: match / differ / empty. Claude then GRADES every difference: equivalent / minor / wrong. Calls go through
zevbot.llm.JsonCall (owner's subscription, auth check, PAID_LATCH, no tools) one at a time, `--interval` seconds apart,
after one warm-up. The report (state/bench/gatepass/report_<date>.json) holds counts, field names, tags and ordinal case
numbers ONLY: no value, plate, name or file name is ever written to it, to stdout or to a log.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
from datetime import date, datetime
from pathlib import Path

from zevbot import names
from zevbot.gatepass import docread, material, resolve, smartread

FIELDS = ("plate_number", "plate_emirate", "plate_code", "driver", "material_items", "material_qty")
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}
GRADES = ("equivalent", "minor", "wrong")


# ---------------------------------------------------------------- cases
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _truth(plate, driver, items) -> dict:
    p = resolve.parse_plate(plate) if plate else None
    names = []
    for ln in items or []:
        m = re.match(r"^\s*(?:\d+\)\s*)?(.*?)(?::\s*([\d.,]+(?:\s*\w+)?))?\s*$", str(ln))
        if m and m.group(1).strip():
            names.append((_norm(m.group(1)), re.sub(r"\D", "", m.group(2) or "")))
    return {"plate_number": p.number if p else "", "plate_emirate": (p.emirate or "") if p else "",
            "plate_code": (p.code or "") if p else "", "driver": " ".join(str(driver or "").split()).upper(),
            "items": names, "lines": [str(x) for x in (items or [])]}


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9. ]", " ", str(s).lower()).split())


def tags_of(truth: dict, list_photo: bool) -> list[str]:
    plant = any(smartread.PLANT_WORDS.search(n) for n, _ in truth["items"])
    text = bool(truth["items"]) and not list_photo and not plant
    return ["list_photo" if list_photo else "no_list_photo", "plant" if plant else "non_plant",
            "material_text" if text else "no_material_text"]


def material_source(tags) -> str:
    """'text_truth' where the person gave the material (typed text, tag material_text, or a list photo, tag list_photo);
    'photo_only' for every other case (a load or the vehicle itself)."""
    return "text_truth" if ("material_text" in tags or "list_photo" in tags) else "photo_only"


def caption_of(case: dict) -> str:
    """The stand-in for the typed caption: the truth's item lines, only on a material_text case. Never for the others."""
    return "\n".join(case["truth"].get("lines") or []) if "material_text" in case["tags"] else ""


def issued_stems(state: Path) -> set[str]:
    """Draft ids of passes the approvals engine finished (DONE) or the RE approved."""
    out = set()
    try:
        data = json.loads((state / "approvals" / "passes.json").read_text(encoding="utf-8"))["passes"]
    except (OSError, ValueError, KeyError):
        return out
    for p in data.values():
        if p.get("state") == "DONE" or (p.get("approved") or {}).get("re"):
            stem = re.sub(r"\.pdf$", "", Path(str((p.get("files") or {}).get("draft") or "")).name)
            if stem:
                out.add(stem)
    return out


def state_cases(state: Path) -> list[dict]:
    issued = issued_stems(state)
    cases = []
    for f in sorted((state / "gatepass" / "drafts").glob("*/*.json")):
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        ph = s.get("photos") or {}
        ids = [i for i in [ph.get("page1"), *(ph.get("page2") or []), *(ph.get("cards") or []),
                           *(ph.get("plate_closeups") or []), *(ph.get("unused") or [])] if i]
        work = state / "gatepass" / "work" / f.parent.name
        paths = [work / i for i in ids if (work / i).is_file() and Path(i).suffix.lower() in IMG_EXT]
        if not paths or not (s.get("plate") or s.get("items")):
            continue
        t = _truth(s.get("plate"), s.get("driver"), s.get("items"))
        cases.append({"paths": paths, "truth": t, "tier": "issued" if s.get("draft_id") in issued else "draft",
                      "tags": tags_of(t, bool(ph.get("page2"))), "mtime": max(p.stat().st_mtime for p in paths)})
    return cases


def extra_cases(root: Path) -> list[dict]:
    cases = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        paths = sorted(p for p in d.iterdir() if p.suffix.lower() in IMG_EXT)
        if not paths:
            continue
        try:
            raw = json.loads((d / "truth.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        t = _truth(raw.get("plate"), raw.get("driver"), raw.get("items")) if isinstance(raw, dict) else None
        if t is None or not (t["plate_number"] or t["items"]):
            continue
        tier = raw.get("tier") if raw.get("tier") == "approved_draft" else "chat" if raw.get("source") == "chat" else "extra"
        cases.append({"paths": paths[:smartread.MAX_PHOTOS], "truth": t, "tier": tier,
                      "tags": tags_of(t, False), "mtime": max(p.stat().st_mtime for p in paths)})
    return cases


def build_cases(state: Path, extra_roots=(), max_cases: int = 15) -> list[dict]:
    """Issued first, then extra roots, then drafts (newest first); one case per distinct photo set; a spread over tags."""
    rank = {"issued": 0, "chat": 1, "approved_draft": 1, "extra": 1, "draft": 2}
    allc = state_cases(state)
    for r in extra_roots:
        allc += extra_cases(Path(r))
    seen, out = set(), []
    for c in sorted(allc, key=lambda c: (rank[c["tier"]], -c["mtime"])):
        key = frozenset(_sha(p) for p in c["paths"])
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    chosen, tag_n = [], {}
    for c in out:                                         # take cases that add a new tag first, then fill by rank
        if len(chosen) >= max_cases:
            break
        if any(tag_n.get(t, 0) < 2 for t in c["tags"]):
            chosen.append(c)
            for t in c["tags"]:
                tag_n[t] = tag_n.get(t, 0) + 1
    for c in out:
        if len(chosen) >= max_cases:
            break
        if c not in chosen:
            chosen.append(c)
    chosen = chosen[:max_cases]
    for c in chosen:
        c["material_source"] = material_source(c["tags"])
        c["caption"] = caption_of(c)
    return chosen


# ---------------------------------------------------------------- comparison
def draft_view(d: dict | None) -> dict:
    """A Draft in the shape of a truth (same keys)."""
    if not d:
        return {}
    p = d["plate"]
    em = p["emirate"]
    items = []
    for it in d["material"]:
        items.append((_norm(it["item"]), re.sub(r"\D", "", it.get("qty") or "")))
    return {"plate_number": p["number"], "plate_emirate": em, "plate_code": p["code"], "driver": d["driver"]["name"],
            "items": items}


def _items_equal(a: list, b: list) -> bool:
    return sorted(n for n, _ in a) == sorted(n for n, _ in b)


def compare(truth: dict, got: dict) -> dict:
    """{field: 'match' | 'differ' | 'empty'} for the fields the truth has. `empty` = the read gave nothing."""
    out = {}
    for f in ("plate_number", "plate_emirate", "plate_code"):
        if truth[f]:
            g = got.get(f, "")
            out[f] = "empty" if not g else "match" if g.lstrip("0") == truth[f].lstrip("0") else "differ"
    if truth["driver"]:
        g = got.get("driver", "")
        out["driver"] = "empty" if not g else "match" if docread.names_agree(g, truth["driver"]) and docread.names_agree(truth["driver"], g) else "differ"
    if truth["items"]:
        gi = got.get("items", [])
        out["material_items"] = "empty" if not gi else "match" if _items_equal(truth["items"], gi) else "differ"
        qt = sorted(q for _, q in truth["items"] if q)
        if qt:                                        # the numbers only: wording and units are not compared here
            gq = sorted(q for _, q in gi if q)
            out["material_qty"] = "empty" if not gi else "match" if gq == qt else "differ"
    return out


GRADE_PROMPT = """You grade a gate pass reading against the issued pass. For each field below the READ differs from the TRUTH.
Judge by MEANING, not by exact wording. Say whether the difference matters: "equivalent" (the same thing written
differently: spelling, word order, plural, unit spelling, a leading zero, an extra or missing brand / model / size word),
"minor" (right but incomplete or slightly off, nobody would be misled), or "wrong" (a different plate number, emirate,
person or item).
Material (material_items): "Excavator" and "Excavator (Hyundai R220LC-7)" are equivalent; the same items in another order or
with other wording are equivalent; the main item present but an item missing or added is minor; a different item is wrong.
Quantity (material_qty): wrong ONLY if the numbers differ; otherwise equivalent (ignore units and wording).
Return ONE JSON object {{"<field>": "<grade>", ...}} with exactly these field names and nothing else.
{rows}"""


def grade(call, truth: dict, got: dict, cmp: dict) -> dict:
    """{field: equivalent | minor | wrong} for the differing fields; a field the grader did not answer stays 'wrong'. The
    values go only to the owner's subscription model (the same data the bot sends), never to any log or report."""
    diff = [f for f, v in cmp.items() if v == "differ"]
    if not diff:
        return {}
    rows = []
    for f in diff:
        if f in ("material_items", "material_qty"):
            rows.append(f"{f}: TRUTH={truth['items']!r} READ={got.get('items')!r}")
        else:
            rows.append(f"{f}: TRUTH={truth[f]!r} READ={got.get(f)!r}")
    try:
        ans = call(GRADE_PROMPT.format(rows="\n".join(rows)))
    except Exception:
        ans = None
    ans = ans if isinstance(ans, dict) else {}
    return {f: (ans.get(f) if ans.get(f) in GRADES else "wrong") for f in diff}


# ---------------------------------------------------------------- run + report
def run_engine(name, engine, cases, grader=None, interval: float = 0.0, sleep=time.sleep, log=print) -> list[dict]:
    """One result row per case: {case, ok, seconds, cmp: {field: outcome}, grade: {...}}. No values in a row."""
    rows = []
    for i, c in enumerate(cases, 1):
        if interval and name == "claude" and i > 1:
            sleep(interval)
        t0 = time.monotonic()
        try:
            d = engine.read(c["paths"], c.get("caption", ""), date.today())
        except Exception:
            d = None
        secs = round(time.monotonic() - t0, 1)
        got = draft_view(d)
        cmp = compare(c["truth"], got) if d else {f: "empty" for f in compare(c["truth"], {})}
        gr = grade(grader, c["truth"], got, cmp) if (grader and d) else {}
        rows.append({"case": i, "ok": d is not None, "seconds": secs, "photos": len(c["paths"]), "cmp": cmp, "grade": gr})
        log(f"  {name} case {i}/{len(cases)}: {'read' if d else 'no read'} in {secs}s")
    return rows


def summarise(cases: list[dict], rows: list[dict]) -> dict:
    """Per field and per tag: counts and accuracy (match + equivalent), strict accuracy (match only)."""
    def block(idx):
        out = {}
        for f in FIELDS:
            c = {"n": 0, "match": 0, "equivalent": 0, "minor": 0, "wrong": 0, "empty": 0}
            for i in idx:
                r = rows[i]
                v = r["cmp"].get(f)
                if v is None:
                    continue
                c["n"] += 1
                if v == "match":
                    c["match"] += 1
                elif v == "empty":
                    c["empty"] += 1
                else:
                    g = r["grade"].get(f)
                    c[g if g in GRADES else "wrong"] += 1
            c["accuracy"] = round((c["match"] + c["equivalent"]) / c["n"], 3) if c["n"] else None
            c["strict_accuracy"] = round(c["match"] / c["n"], 3) if c["n"] else None
            out[f] = c
        return out
    allidx = list(range(len(rows)))
    tags = sorted({t for c in cases for t in c["tags"]})
    tiers = sorted({c["tier"] for c in cases})
    secs = [r["seconds"] for r in rows if r["ok"]]

    def med(sel):
        v = [r["seconds"] for r in rows if r["ok"] and sel(r)]
        return round(statistics.median(v), 1) if v else None
    return {"cases": len(rows), "read": sum(r["ok"] for r in rows),
            "seconds_median": med(lambda r: True), "seconds_max": max(secs) if secs else None,
            "seconds_median_6plus_photos": med(lambda r: r.get("photos", 0) >= 6),
            "seconds_median_under_6_photos": med(lambda r: r.get("photos", 0) < 6),
            "fields": block(allidx), "by_tag": {t: block([i for i, c in enumerate(cases) if t in c["tags"]]) for t in tags},
            "by_tier": {t: {"cases": sum(1 for c in cases if c["tier"] == t),
                            "fields": block([i for i, c in enumerate(cases) if c["tier"] == t])} for t in tiers},
            "by_material_source": {g: {"cases": sum(1 for c in cases if c.get("material_source", "photo_only") == g),
                                       "fields": {f: v for f, v in block([i for i, c in enumerate(cases)
                                                                          if c.get("material_source", "photo_only") == g]).items()
                                                  if f.startswith("material")}} for g in ("text_truth", "photo_only")}}


def write_report(state: Path, cases: list[dict], by_engine: dict, graded: bool, today: date | None = None) -> Path:
    today = today or date.today()
    out = state / "bench" / "gatepass"
    out.mkdir(parents=True, exist_ok=True)
    tiers: dict[str, int] = {}
    tagc: dict[str, int] = {}
    for c in cases:
        tiers[c["tier"]] = tiers.get(c["tier"], 0) + 1
        for t in c["tags"]:
            tagc[t] = tagc.get(t, 0) + 1
    txt = sum(1 for c in cases if c.get("material_source") == "text_truth")
    rep = {"date": today.isoformat(), "photos_only_no_caption": True, "graded_by_claude": graded, "cases": len(cases),
           "material_text_truth_cases": txt, "material_photo_only_cases": len(cases) - txt,
           "material_caption_stand_in": "truth item lines on material_text cases",
           "tiers": tiers, "tags": tagc,
           "case_tags": [{"case": i, "tier": c["tier"], "tags": c["tags"], "photos": len(c["paths"])}
                         for i, c in enumerate(cases, 1)],
           "engines": {n: {**summarise(cases, rows), "rows": rows} for n, rows in by_engine.items()}}
    p = out / f"report_{today.isoformat()}.json"
    p.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return p


def print_summary(by_engine: dict, cases: list[dict], log=print):
    for n, rows in by_engine.items():
        s = summarise(cases, rows)
        log(f"[{n}] cases={s['cases']} read={s['read']} median_s={s['seconds_median']}")
        log(f"  median_s: all={s['seconds_median']} 6plus={s['seconds_median_6plus_photos']} "
            f"under6={s['seconds_median_under_6_photos']}")
        for f, c in s["fields"].items():
            log(f"  {f}: n={c['n']} match={c['match']} equiv={c['equivalent']} minor={c['minor']} wrong={c['wrong']} "
                f"empty={c['empty']} acc={c['accuracy']}")
        for g, b in s["by_material_source"].items():
            log(f"  material {g} (cases={b['cases']}): " + " ".join(
                f"{f}={c['accuracy']}({c['n']})" for f, c in b["fields"].items() if c["n"]))
        for t, b in s["by_tier"].items():
            log(f"  tier {t} (cases={b['cases']}): " + " ".join(
                f"{f}={c['accuracy']}({c['n']})" for f, c in b["fields"].items() if c["n"]))


# ---------------------------------------------------------------- the live case (25 Nov): one smart read, yes/no only
def live_case(state: Path, day: str, engine, log=print) -> dict:
    """The photos of the newest work folder dated `day` (file mtime), one smart read with no text. Reports ONLY
    plate_with_emirate (bool), material_is_excavator (bool), seconds; never a value."""
    d0 = datetime.strptime(day, "%Y-%m-%d").date()
    best = None
    for work in (state / "gatepass" / "work").glob("*"):
        ps = [p for p in work.iterdir() if p.suffix.lower() in IMG_EXT and date.fromtimestamp(p.stat().st_mtime) == d0]
        if ps and (best is None or max(p.stat().st_mtime for p in ps) > max(p.stat().st_mtime for p in best)):
            best = ps
    if not best:
        return {"found": False}
    best = sorted(best, key=lambda p: p.stat().st_mtime)[:smartread.MAX_PHOTOS]
    t0 = time.monotonic()
    d = engine.read(best, "", date.today())
    secs = round(time.monotonic() - t0, 1)
    out = {"found": True, "photos": len(best), "read": d is not None, "seconds": secs}
    if d:
        out["plate_with_emirate"] = bool(d["plate"]["number"] and d["plate"]["emirate"])
        out["material_is_excavator"] = any("excavator" in i["item"].lower() for i in d["material"])
    log(f"live case: {out}")
    return out


# ---------------------------------------------------------------- main
class Pacer:
    """At least `interval` seconds between any two Claude calls (reads and grades alike): human-ish pacing."""

    def __init__(self, interval: float, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep, self.last = float(interval), clock, sleep, None

    def wrap(self, fn):
        def call(*a, **k):
            if self.last is not None:
                wait = self.interval - (self.clock() - self.last)
                if wait > 0:
                    self.sleep(wait)
            try:
                return fn(*a, **k)
            finally:
                self.last = self.clock()
        return call


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default=str(names.pick(Path(__file__).resolve().parents[2], "state")))
    ap.add_argument("--extra-root", action="append", default=[], help="folder of extra cases (the legacy bot's photos later)")
    ap.add_argument("--max-cases", type=int, default=15)
    ap.add_argument("--engines", default="claude,local")
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between Claude calls")
    ap.add_argument("--no-grade", action="store_true")
    ap.add_argument("--sides", default=str(smartread.MAX_SIDE), help="long side(s) in px for the claude engine, comma list: "
                    "several runs claude once per side (engine claude_<side>) for a speed / accuracy comparison")
    ap.add_argument("--dry-run", action="store_true", help="build the cases and print counts only")
    ap.add_argument("--live-case", metavar="YYYY-MM-DD", help="one smart read of the newest work set of that day")
    a = ap.parse_args(argv)
    state = Path(a.state)
    want = [e.strip() for e in a.engines.split(",") if e.strip()]

    if a.live_case:
        from zevbot.llm import JsonCall
        jc = JsonCall({}, model="sonnet")
        if not jc.warm_up():
            print("claude not available (auth or warm-up failed)")
            return 2
        live_case(state, a.live_case, smartread.ClaudeEngine(jc.images, "sonnet"))
        return 0

    cases = build_cases(state, a.extra_root, a.max_cases)
    tiers, tagc = {}, {}
    for c in cases:
        tiers[c["tier"]] = tiers.get(c["tier"], 0) + 1
        for t in c["tags"]:
            tagc[t] = tagc.get(t, 0) + 1
    mt = sum(1 for c in cases if c.get("material_source") == "text_truth")
    print(f"cases={len(cases)} tiers={tiers} tags={tagc} material_text_truth={mt} material_photo_only={len(cases) - mt}")
    if a.dry_run or not cases:
        return 0

    engines, grader = {}, None
    if "claude" in want or not a.no_grade:
        from zevbot.llm import JsonCall
        jc = JsonCall({}, model="sonnet", timeout_s=90.0)
        pace = Pacer(a.interval)
        if jc.warm_up():
            if "claude" in want:
                sides = [int(x) for x in str(a.sides).split(",") if x.strip()]
                for sd in sides:
                    engines["claude" if len(sides) == 1 else f"claude_{sd}"] = smartread.ClaudeEngine(
                        pace.wrap(jc.images), "sonnet", max_side=sd)
            if not a.no_grade:
                grader = pace.wrap(jc)
        else:
            print("claude not available (auth or warm-up failed): no claude engine, no grading")
    if "local" in want:
        engines["local"] = smartread.LocalEngine()
    by_engine = {n: run_engine(n, e, cases, grader) for n, e in engines.items()}
    path = write_report(state, cases, by_engine, graded=grader is not None)
    print_summary(by_engine, cases)
    print(f"report written: {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
