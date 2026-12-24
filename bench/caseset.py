"""Eval cases: load bench/cases/*.jsonl (and <private>/bench/cases/*.jsonl), validate, resolve real-data slots at run time.

Case schema (one JSON object per line):
    id          unique, e.g. "gp-012"
    text        the message; real DC cases hold placeholders ({ref}, {ref_key}, {ref_lower}, {ref_spaced},
                {title2}, {title3}, {title2_typo}) that are filled from MASTER LOGS at run time
    lang        en | ar | mixed | none   (language of the message, for the language-match score)
    intent      GATEPASS | DC_LOOKUP | APPROVAL_COMMAND | CHAT
    attachments [{"kind": "image" | "pdf" | "audio", "name": str}]   synthetic names only, no bytes
    context     {"last_intent", "open_gatepass", "pending_approval", "history"} (see bench/router.py)
    tags        free labels (hard, typo, followup, one_word, voice, refuse, dont_know, injection, ...)
    source      legacy_log | legacy_voice (paraphrased, anonymised, from the previous bot) | dc_data | synthetic | crafted | learned
    expect      {"behavior": answer | act | clarify | refuse | dont_know,
                 "dc": {"kind": [service statuses accepted], "ref": key | "$ref", "ref_any": [...],
                        "status": [plain words] | "$truth", "topic": [title words], "ref_type": "NCR",
                        "followup_of": "query sent first by the same sender"}}
    truth       real | synthetic   (DC cases only: which data the facts come from)
    slots       {"ref": {"type", "status", "idx", "titled", "min_title_words"}}   (real DC cases)
    note        why the case is hard (optional)
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from bench.router import INTENTS
from zevbot import names

CASES_DIR = Path(__file__).resolve().parent / "cases"
# Held-out set: written without looking at the router rules, never used for tuning or bench.learn
# (python -m bench.run --heldout). See bench/heldout/README.md.
HELDOUT_DIR = Path(__file__).resolve().parent / "heldout"
LANGS = ("en", "ar", "mixed", "none")
BEHAVIORS = ("answer", "act", "clarify", "refuse", "dont_know")
_PLACE = re.compile(r"\{(ref|ref_key|ref_lower|ref_spaced|ref_words|title2|title3|title2_typo)\}")
_PHONE = re.compile(r"\+?\d[\d \-]{7,}\d")
_LONG = re.compile(r"\d{6,}")


class CaseError(ValueError):
    pass


def private_cases_dir(cfg: dict | None = None) -> Path:
    """<private>/bench/cases, where the real calibration cases live. `cfg` is the config a command loaded (--config);
    without one, ZEVBOT_PRIVATE / config.local.json decide (zevbot.names.private_dir)."""
    return names.private_dir(cfg) / "bench" / "cases"


def validate(case: dict) -> list[str]:
    errs = []
    cid = case.get("id")
    if not isinstance(cid, str) or not cid:
        errs.append("missing id")
    if not isinstance(case.get("text"), str):
        errs.append(f"{cid}: text must be a string")
    if case.get("intent") not in INTENTS:
        errs.append(f"{cid}: bad intent {case.get('intent')!r}")
    if case.get("lang") not in LANGS:
        errs.append(f"{cid}: bad lang {case.get('lang')!r}")
    for a in case.get("attachments") or []:
        if not (isinstance(a, dict) and a.get("kind") in ("image", "pdf", "audio")):
            errs.append(f"{cid}: bad attachment {a!r}")
    if not isinstance(case.get("context", {}), dict):
        errs.append(f"{cid}: context must be an object")
    exp = case.get("expect") or {}
    if exp.get("behavior") not in BEHAVIORS:
        errs.append(f"{cid}: bad expect.behavior {exp.get('behavior')!r}")
    dc = exp.get("dc")
    if dc is not None:
        if case.get("truth") not in ("real", "synthetic", "adversarial"):
            errs.append(f"{cid}: DC case needs truth real|synthetic|adversarial")
        if not isinstance(dc.get("kind"), list) or not dc["kind"]:
            errs.append(f"{cid}: expect.dc.kind must be a non-empty list")
    text = case.get("text") or ""
    if (_PLACE.search(text) or "$ref" in json.dumps(exp)) and not (case.get("slots") or {}).get("ref"):
        errs.append(f"{cid}: placeholders need slots.ref")
    if _PHONE.search(text) or _LONG.search(text):
        errs.append(f"{cid}: looks like a phone number or id in the text")
    return errs


def case_files(folder: Path | str | None = None, cfg: dict | None = None) -> list[Path]:
    """The case files of `folder`; by default the repo's and the private folder's together, in name order, the private
    one winning when both hold a name."""
    if folder:
        return sorted(Path(folder).glob("*.jsonl"))
    by_name = {p.name: p for d in (CASES_DIR, private_cases_dir(cfg)) for p in d.glob("*.jsonl")}
    return [by_name[n] for n in sorted(by_name)]


def load(folder: Path | str | None = None, files: list[str] | None = None, cfg: dict | None = None) -> list[dict]:
    cases, errs, seen = [], [], set()
    for p in case_files(folder, cfg):
        if files and p.name not in files and p.stem not in files:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                c = json.loads(line)
            except ValueError:
                errs.append(f"{p.name}:{n}: not JSON")
                continue
            c.setdefault("attachments", [])
            c.setdefault("context", {})
            c.setdefault("tags", [])
            c["_file"] = p.name
            errs += validate(c)
            if c.get("id") in seen:
                errs.append(f"duplicate id {c.get('id')}")
            seen.add(c.get("id"))
            cases.append(c)
    if errs:
        raise CaseError("; ".join(errs[:20]))
    return cases


def _typo(word: str) -> str:
    """Deterministic typo: drop the second-to-last letter of a word longer than 4 letters."""
    if len(word) <= 4:
        return word
    return word[:-2] + word[-1]


def _num_class(n: int) -> str:
    return "none" if n == 0 else "one" if n == 1 else "few" if n <= 5 else "many"


def _num_slot(slot: dict, truth):
    """(number, candidate keys) for a bare-number case: a number of the wanted class (none / one / few / many) among the
    log's references, by the same candidate rule as zevbot.dc.numbers (a type, or the word 'submittal' as a preference)."""
    from zevbot.dc import numbers as N
    index = N.number_index(truth.facts)
    types = {slot["type"]} if slot.get("type") else None
    pref = bool(slot.get("submittal"))

    def cands(n):
        c = N.candidates(index, n, types or (set(N.SUBMITTAL_TYPES) if pref else None))
        return c or (N.candidates(index, n, None) if pref and not types else c)
    mode = slot["mode"]
    if mode == "none":
        n = next(x for x in range(7000, 9000) if not index.get(x))
        return n, []
    pool = [n for n in sorted(index) if _num_class(len(cands(n))) == mode]
    if not pool:
        return None, []
    n = pool[int(slot.get("idx", 0)) % len(pool)]
    return n, cands(n)


def resolve(case: dict, truth) -> dict | None:
    """A copy with placeholders filled and $ref/$truth bound; None when the slot cannot be filled."""
    c = json.loads(json.dumps({k: v for k, v in case.items() if not k.startswith("_")}))
    c["_file"] = case.get("_file")
    nslot = (c.get("slots") or {}).get("num")
    if nslot:
        if truth is None:
            return None
        n, keys = _num_slot(nslot, truth)
        if n is None:
            return None
        c["text"] = c["text"].replace("{num}", str(n))
        dc = (c.get("expect") or {}).get("dc") or {}
        dc["number"] = {"mode": nslot["mode"], "keys": keys, "n": n}
        if nslot["mode"] == "one":
            dc["ref"] = keys[0]
        c["_key"] = keys[0] if nslot["mode"] == "one" else None
        return c
    slot = (c.get("slots") or {}).get("ref")
    key = None
    if slot:
        if truth is None:
            return None
        key = truth.pick(slot.get("type"), slot.get("status"), int(slot.get("idx", 0)), bool(slot.get("titled")),
                         int(slot.get("min_title_words", 0)))
        if key is None:
            return None
        f = truth.facts[key]
        words = truth.title_words(key)
        longest = max(words[:2], key=len) if len(words) >= 2 else ""
        vals = {"ref": f["full_ref"], "ref_key": key, "ref_lower": key.lower(),
                "ref_spaced": key.replace("-", " - ", 1), "ref_words": key.replace("-", " ").lower(), "title2": " ".join(words[:2]),
                "title3": " ".join(words[:3]),
                "title2_typo": " ".join(_typo(w) if w == longest else w for w in words[:2])}
        if "{title" in c["text"] and len(words) < 2:
            return None
        fill = lambda s: _PLACE.sub(lambda m: vals[m.group(1)], s)  # noqa: E731
        c["text"] = fill(c["text"])
        dc = (c.get("expect") or {}).get("dc") or {}
        if isinstance(dc.get("followup_of"), str):
            dc["followup_of"] = fill(dc["followup_of"])
        if dc.get("ref") == "$ref":
            dc["ref"] = key
        if isinstance(dc.get("ref_any"), list):
            dc["ref_any"] = [key if r == "$ref" else r for r in dc["ref_any"]]
        if "{title3" in case["text"]:
            dc["topic_all"] = words[:3]
        elif "{title2" in case["text"]:
            dc["topic_all"] = words[:2]
        if dc.get("status") == "$truth":
            dc["status"] = sorted(truth.expected_status(key))
    c["_key"] = key
    return c
