"""Find the driver from a plate, a name, an alias, or plate + name. Never guesses.

Ported from the legacy bot's resolve.py / registry.find, with the decisions that came later:
  * plates are normalised: case, spaces, dashes, emirate prefix (DXB, SHJ, AUH ...), and the OCR slips
    O/0 and I/1 inside the number and the code;
  * a plate held by two drivers resolves to the one with the latest pass, no question (legacy bot 2026-10-01);
    when their dates tie, it is 'ambiguous' (one short question), never a coin toss;
  * a number that matches different plates (no emirate given: Dubai 12345 vs Sharjah 12345) is ambiguous;
  * an unknown plate is 'not_found' with the closest candidates (one digit off, emirate or code differs);
  * a fuzzy name is never taken on its own: it comes back as a question.

Result: {status: found|ambiguous|not_found|needs_input, driver_key, evidence[], warnings[], candidates[],
missing[], question, plate}. Candidates carry key, name, plate and why; never a contact or an id number.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

from zevbot import region as R
from zevbot.gatepass import drivername
from zevbot.gatepass.registry import Registry, norm_name

# every spelling of an emirate a plate or a card may carry -> the name used on the pass (order matters: _EM_KEYS)
EMIRATES = dict(R.get_map("emirates.aliases"))
_EM_KEYS = sorted(EMIRATES, key=len, reverse=True)
_FOLD = str.maketrans({"O": "0", "I": "1"})
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_NOT_CODES = {"NO", "OF", "IS", "AT", "ON", "TO", "IN", "BY", "MY", "IT"}
SHARED_PLATE_NOTE = "Plate used by more than one driver: took the one with the latest pass"


@dataclass(frozen=True)
class Plate:
    emirate: str | None
    code: str | None
    number: str

    def display(self) -> str:
        return "-".join(x for x in (self.emirate, self.code, self.number) if x)

    @property
    def code_folded(self) -> str | None:
        return self.code.translate(_FOLD) if self.code else None


def _numeric(tok: str) -> str | None:
    """'1OOO1' -> '10001' when the token is a number with O/I slips; None otherwise."""
    f = tok.translate(_FOLD)
    if 3 <= len(f) <= 6 and f.isdigit() and any(c.isdigit() for c in tok):
        return f
    return None


def parse_plate(text) -> Plate | None:
    """'DXB z 90001', 'SHARJAH-7-90002', 'Z90001', 'dubai 9OOO1' -> Plate; None without a number."""
    s = " " + re.sub(r"[^A-Z0-9]+", " ", str(text or "").translate(_ARABIC_DIGITS).upper()) + " "
    emirate = None
    for k in _EM_KEYS:
        if f" {k} " in s:
            emirate = EMIRATES[k]
            s = s.replace(f" {k} ", " ", 1)
            break
    toks = []
    for t in s.split():
        m = re.fullmatch(r"([A-Z]{1,2})([0-9OI]{3,6})", t)
        if m and _numeric(m.group(2)) and not _numeric(t):
            toks += [m.group(1), m.group(2)]
        else:
            toks.append(t)
    nums = [(i, _numeric(t)) for i, t in enumerate(toks) if _numeric(t)]
    if not nums:
        return None
    i, number = max(nums, key=lambda x: len(x[1]))
    code = None
    for j in (i - 1, i + 1):
        t = toks[j] if 0 <= j < len(toks) else ""
        if 1 <= len(t) <= 2 and t.isalnum() and t not in EMIRATES and t not in _NOT_CODES:
            code = toks[j]
            break
    return Plate(emirate, code, number)


def _one_off(a: str, b: str) -> bool:
    """True when a and b differ by one character (substitution, insertion or deletion)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, t = (a, b) if len(a) < len(b) else (b, a)
    return any(t[:k] + t[k + 1:] == s for k in range(len(t)))


def compare(q: Plate, p: Plate) -> tuple[str, int, list[str]]:
    """('exact'|'close'|'no', score, why). Exact = same number and no emirate or code conflict."""
    if q.number == p.number:
        score, why = 10, ["number"]
    elif _one_off(q.number, p.number):
        score, why = 5, ["number one digit off"]
    else:
        return "no", 0, []
    conflict = False
    if q.emirate and p.emirate:
        if q.emirate == p.emirate:
            score += 5
            why.append("emirate")
        else:
            score -= 6
            conflict = True
            why.append("emirate differs")
    if q.code and p.code:
        if q.code_folded == p.code_folded:
            score += 2
            why.append("code")
        else:
            score -= 3
            conflict = True
            why.append("code differs")
    return ("exact" if score >= 10 and not conflict and q.number == p.number else "close"), score, why


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def closest_plates(reg: Registry, text, limit: int = 3, max_dist: int = 2) -> list[str]:
    """Up to `limit` registry plates that look like the plate in `text` (edit distance on the number, at most
    max_dist; same emirate first), as 'EMIRATE CODE NUMBER'. Suggestions only: nothing here ever picks a plate.
    Never a driver, contact or id; an exact plate (same number, no emirate / code conflict) is not a suggestion."""
    q = parse_plate(text)
    if q is None:
        return []
    seen, rows = set(), []
    for key in reg.drivers:
        for plate_s, _ in reg.plates(key):
            p = parse_plate(plate_s)
            if p is None:
                continue
            dist = _edit_distance(q.number, p.number)
            if dist > max_dist:
                continue
            clash = bool(q.emirate and p.emirate and q.emirate != p.emirate)
            code_clash = bool(q.code and p.code and q.code_folded != p.code_folded)
            if dist == 0 and not clash and not code_clash:
                continue
            ident = (p.emirate, p.code_folded, p.number)
            if ident in seen:
                continue
            seen.add(ident)
            rows.append((dist + (1 if clash else 0), dist, code_clash, p.display().replace("-", " ")))
    rows.sort(key=lambda r: r[:4])
    return [r[3] for r in rows[:limit]]


def _cand(reg: Registry, key: str, why: str, score: float = 0, plate: str | None = None) -> dict:
    rec = reg.get(key) or {}
    return {"key": key, "name": rec.get("name", ""), "plate": plate or rec.get("plate", ""),
            "score": round(score, 2), "why": why}


def by_plate(reg: Registry, text) -> dict:
    q = parse_plate(text)
    if q is None:
        return _result("needs_input", missing=["plate number"], question="What is the plate number?")
    exact, close = [], []
    for key in reg.drivers:
        best = None
        for plate_s, seen in reg.plates(key):
            p = parse_plate(plate_s)
            if p is None:
                continue
            kind, score, why = compare(q, p)
            if kind == "no":
                continue
            current = plate_s == (reg.get(key) or {}).get("plate")
            item = (kind, score + (0.5 if current else 0), why, p, seen, current, plate_s)
            if best is None or (item[0] == "exact", item[1]) > (best[0] == "exact", best[1]):
                best = item
        if best:
            (exact if best[0] == "exact" else close).append((key, best))
    if not exact:
        close.sort(key=lambda kv: (kv[1][3].number != q.number, -kv[1][1]))   # same number first
        cands = [_cand(reg, k, f"{b[6]}: " + ", ".join(b[2]), b[1], b[6]) for k, b in close[:3]]
        return _result("not_found", candidates=cands, plate=q.display(), missing=["driver name"],
                       evidence=[f"plate {q.display()} is not in the registry"])
    groups = _plate_groups([b[3] for _, b in exact])
    if len(groups) > 1:                                       # same number, different plates
        cands = [_cand(reg, k, f"{b[6]}: " + ", ".join(b[2]), b[1], b[6]) for k, b in exact]
        ems = sorted({b[3].emirate for _, b in exact if b[3].emirate})
        question = (f"Which emirate is the plate: {' or '.join(e.title() for e in ems)}?" if len(ems) > 1
                    else "Which plate exactly? Please send the code letters too.")
        return _result("ambiguous", candidates=cands, plate=q.display(), question=question,
                       evidence=[f"number {q.number} matches {len(cands)} different plates"])
    full = _merge_plate(q, exact[0][1][3])
    warnings, evidence = [], []
    if len(exact) > 1:                                        # one plate, several drivers: latest pass wins
        def when(kb):
            k, b = kb
            return max(b[4], reg.last_pass(k) if b[5] else "")
        ranked = sorted(exact, key=when, reverse=True)
        if when(ranked[0]) == when(ranked[1]):
            cands = [_cand(reg, k, f"{b[6]}: last pass {when((k, b)) or 'unknown'}", b[1], b[6]) for k, b in ranked]
            return _result("ambiguous", candidates=cands, plate=full.display(),
                           question="This plate is used by more than one driver. Which driver is it today?",
                           evidence=["plate shared and the last pass dates are the same"])
        key, b = ranked[0]
        evidence.append(f"{SHARED_PLATE_NOTE} ({len(exact)} drivers)")
        cands = [_cand(reg, k, f"{bb[6]}: last pass {when((k, bb)) or 'unknown'}", bb[1], bb[6]) for k, bb in ranked]
    else:
        key, b = exact[0]
        cands = [_cand(reg, key, f"{b[6]}: " + ", ".join(b[2]), b[1], b[6])]
    evidence.insert(0, f"plate {full.display()} matches the registry ({', '.join(b[2])})")
    if not b[5]:
        warnings.append("This plate is an older plate of this driver: confirm the truck")
    return _result("found", driver_key=key, candidates=cands, plate=full.display(), evidence=evidence,
                   warnings=warnings, shared=len(exact) > 1)


def _plate_groups(plates: list[Plate]) -> list[list[Plate]]:
    groups: list[list[Plate]] = []
    for p in plates:
        for g in groups:
            if all(compare(p, x)[0] == "exact" for x in g):
                g.append(p)
                break
        else:
            groups.append([p])
    return groups


def _merge_plate(q: Plate, p: Plate) -> Plate:
    return Plate(q.emirate or p.emirate, p.code or q.code, p.number)


def _name_key(text) -> str:
    return norm_name(re.sub(r"(?i)\b(driver|name|plate|truck|vehicle|mr)\b", " ", str(text or "")))


def name_match(reg: Registry, text) -> tuple[str, str]:
    """May this name use a stored driver's ID? (key, '') when it is the driver's FULL name (stored name or a
    multi-word alias; the same words in another order or an explicit spelling variant count); ('', key) when it only
    partly or nearly matches one driver: the sender is asked first; ('', '') otherwise."""
    q = _name_key(text)
    if not q:
        return "", ""
    names = {k: [n for n in (k, rec.get("name", "")) if n] + [a for a in rec.get("aliases") or []
                                                                  if len(norm_name(a).split()) > 1]
             for k, rec in reg.drivers.items()}
    full = [k for k, ns in names.items() if any(norm_name(n) == q for n in ns)]
    full = full or [k for k, ns in names.items() if any(drivername.strict_same(n, q) for n in ns)]
    if full:
        return (full[0], "") if len(full) == 1 else ("", "")
    res = by_name(reg, text)
    keys = [c["key"] for c in res["candidates"]]
    if res["status"] == "found" or (res["status"] == "ambiguous" and len(keys) == 1):
        return "", keys[0]
    return "", ""


def by_name(reg: Registry, text) -> dict:
    q = _name_key(text)
    if not q:
        return _result("needs_input", missing=["driver name"], question="What is the driver's name?")
    keys = sorted(reg.by_name.get(q, set()))
    if len(keys) == 1:
        rec = reg.get(keys[0]) or {}
        how = "alias" if q not in (norm_name(keys[0]), norm_name(rec.get("name"))) else "name"
        return _result("found", driver_key=keys[0], candidates=[_cand(reg, keys[0], f"{how} matches", 9)],
                       evidence=[f"driver {how} matches the registry"])
    if len(keys) > 1:
        return _result("ambiguous", candidates=[_cand(reg, k, "same name", 9) for k in keys],
                       question="Two drivers have this name. What is the plate?",
                       evidence=["the name matches more than one driver"])
    qt = set(q.split())
    hits = sorted({k for n, ks in reg.by_name.items() if qt <= set(n.split()) for k in ks})
    if len(hits) == 1:
        return _result("found", driver_key=hits[0], candidates=[_cand(reg, hits[0], "part of the name matches", 7)],
                       evidence=["part of the driver name matches the registry"],
                       warnings=[f"Name matched partly: check it is {(reg.get(hits[0]) or {}).get('name', '')}"])
    if len(hits) > 1:
        return _result("ambiguous", candidates=[_cand(reg, k, "part of the name matches", 6) for k in hits[:5]],
                       question="Which driver do you mean? Please send the full name or the plate.",
                       evidence=["part of the name matches more than one driver"])
    close = difflib.get_close_matches(q, list(reg.by_name), n=3, cutoff=0.78)
    keys = list(dict.fromkeys(k for n in close for k in sorted(reg.by_name[n])))
    if keys:
        names = " or ".join((reg.get(k) or {}).get("name", "") for k in keys[:2])
        return _result("ambiguous", candidates=[_cand(reg, k, "similar name", 5) for k in keys],
                       question=f"Did you mean {names}?", evidence=["only a similar name was found"])
    loose = difflib.get_close_matches(q, list(reg.by_name), n=3, cutoff=0.5)
    keys = list(dict.fromkeys(k for n in loose for k in sorted(reg.by_name[n])))
    return _result("not_found", candidates=[_cand(reg, k, "closest name", 2) for k in keys[:3]],
                   missing=["plate number"], evidence=["driver name is not in the registry"])


def resolve(reg: Registry, plate=None, name=None, plate_source: str = "text") -> dict:
    """Lookup order (legacy bot 2026-10-01): plate, then name, then both together."""
    plate = str(plate or "").strip()
    name = str(name or "").strip()
    if not plate and not name:
        return _result("needs_input", missing=["plate or driver name"],
                       question="Please send the plate or the driver's name.")
    if plate and not name:
        return by_plate(reg, plate)
    if name and not plate:
        return by_name(reg, name)
    P, N = by_plate(reg, plate), by_name(reg, name)
    pkeys = [c["key"] for c in P["candidates"]] if P["status"] in ("found", "ambiguous") else []
    nkeys = [c["key"] for c in N["candidates"]] if N["status"] in ("found", "ambiguous") else []
    if P["status"] == "found" and N["status"] == "found" and P["driver_key"] == N["driver_key"]:
        return _with(P, evidence=P["evidence"] + ["the name agrees with the plate"], warnings=P["warnings"] + N["warnings"])
    if N["status"] == "found" and N["driver_key"] in pkeys:     # name picks within a shared or ambiguous plate
        q = parse_plate(plate)
        match = next(c for c in P["candidates"] if c["key"] == N["driver_key"])
        full = parse_plate(match["plate"])
        return _with(N, plate=_merge_plate(q, full).display() if q and full else match["plate"],
                     evidence=[f"plate {match['plate']} is on record for this driver", "the name agrees with the plate"],
                     shared=False)
    if P["status"] == "found" and P["driver_key"] in nkeys:     # a similar or partial name that fits the plate
        return _with(P, evidence=P["evidence"] + ["the name fits the driver on this plate"])
    if P["status"] == "found" and N["status"] in ("found", "ambiguous"):
        other = N["candidates"][0]
        return _result("ambiguous", plate=P["plate"], candidates=P["candidates"][:1] + N["candidates"][:2],
                       question=f"The plate is on record for {P['candidates'][0]['name']}, "
                                f"but the name sent is {other['name']}. Which driver is it?",
                       evidence=["the plate and the name point to different drivers"])
    if P["status"] == "found":                                  # name unknown: the plate decides
        return _with(P, warnings=P["warnings"] + ["The driver name sent is not in the registry: the plate decided"])
    if N["status"] == "found":                                  # plate unknown for this driver
        q = parse_plate(plate)
        rec = reg.get(N["driver_key"]) or {}
        if q and plate_source == "text":
            return _with(N, plate=q.display(),
                         warnings=N["warnings"] + [f"Plate {q.display()} is not on record for this driver: used as sent"])
        return _with(N, plate=rec.get("plate", ""),
                     warnings=N["warnings"] + ["The plate read from the photo is not on record for this driver: "
                                               "the registry plate is used"])
    if P["status"] == "ambiguous":
        return P
    if N["status"] == "ambiguous":
        return N
    return _result("not_found", plate=P.get("plate"), candidates=(P["candidates"] + N["candidates"])[:3],
                   missing=["driver name", "plate number"], evidence=P["evidence"] + N["evidence"])


def _result(status, driver_key=None, candidates=None, plate=None, evidence=None, warnings=None, missing=None,
            question=None, shared=False) -> dict:
    return {"status": status, "driver_key": driver_key, "candidates": candidates or [], "plate": plate or "",
            "evidence": evidence or [], "warnings": warnings or [], "missing": missing or [],
            "question": question, "shared": shared}


def _with(res: dict, **kw) -> dict:
    out = dict(res)
    out.update(kw)
    return out
