"""Safe, human-approved learning loop. The bot never changes itself: this tool proposes, an owner approves, and an
approved change is applied only if the benchmark does not drop.

    python -m bench.learn propose [--router-log F ...] [--history-dir D ...] [--legacy-messages F ...]
    python -m bench.learn list [--status pending|approved|rejected|applied|rejected_regression]
    python -m bench.learn review                       interactive: approve / reject / edit / skip each item
    python -m bench.learn approve ID [ID ...] [--intent X] [--meaning "..."] [--topic T]
    python -m bench.learn reject ID [ID ...]
    python -m bench.learn apply [--dry-run]            re-benchmark; write bench/learned/vNNNN.json only if no drop
    python -m bench.learn rollback [--to N]
    python -m bench.learn status

What `propose` looks for:
  * corrections   a user message like "no I meant ...", "not this", "wrong", "لا قصدي" right after a bot reply:
                  the message before it was misunderstood -> new eval case (owner sets the intent)
  * repeats       the same question asked again within a few turns -> new eval case
  * dont_know     a bot reply that says it could not find / does not know -> new eval case, and synonym
                  candidates: words of the question that are a typo away from a word in MASTER LOGS titles
  * low_conf      router log entries with confidence < 0.6 (or decided by the fallback) -> new eval cases, and
                  router-pattern candidates for phrases that recur in them
  * glossary      project terms seen in the logs (material names, document types, approval words) with a
                  suggested meaning, plus recurring unknown words for the owner to explain

The review file (with masked evidence) lives in the state folder outside the repo. Only `apply` writes into the
repo: the next bench/learned/vNNNN.json + current.json + history.jsonl, and approved eval cases into
bench/cases/learned.jsonl. Every apply is re-benchmarked on the case set as it was before the change; if intent
accuracy, macro F1 or DC correctness drop, or hallucination rises, the change is rejected and nothing is written
except a history line.

Router log lines (JSONL, tolerant): {"ts", "intent" | "route", "confidence", "method", "text" | "message"}.
History files: zevbot.responder.History files ({"turns": [{"user", "assistant"}]}).
Legacy-bot messages: {"fromMe", "text", "ts"} per line (control chat export).
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from bench import learned as learned_mod
from bench.router import INTENTS, load_router
from bench.scoring import DONT_KNOW_RE, gate_score, regressed
from bench.textutil import lang_of, lev, mask, norm, tokens

REPO = Path(__file__).resolve().parents[1]
CASES_DIR = Path(__file__).resolve().parent / "cases"
LEARNED_CASES = CASES_DIR / "learned.jsonl"
STATUSES = ("pending", "approved", "rejected", "applied", "rejected_regression")

CORRECTION_RE = re.compile(r"^\s*(no+\b[\s,.!]|nope|not this|not that|i meant|i mean|wrong|that'?s not|thats not|"
                           r"not what i|نو\b|لا\s|لا،|مو\s|مش\s|قصدي|اقصد|أقصد|غلط)", re.I)
NOT_FOUND_RE = re.compile(r"No match|not found|could not find|couldn'?t find|Which document do you mean|"
                          r"I don'?t (know|have)|no record", re.I)
DC_CUE_RE = re.compile(r"\b(status|submittals?|approved|approval code|returned|responded|consultant|master ?logs?|"
                       r"rev(ision)?|any update|withdrawn|resubmit)\b|حالة|اعتماد|تحديث", re.I)
SEED_GLOSSARY = {
    "mulkiya": "vehicle registration card (UAE), needed on gate passes",
    "doka": "formwork system brand (shuttering panels, props)",
    "cuplock": "cuplock scaffolding system (standards, ledgers)",
    "ledger": "horizontal scaffolding member (cuplock)",
    "u head": "scaffolding top jack (U-head)",
    "adj jack": "adjustable base jack (scaffolding)",
    "quillcell": "HDPE cellular confinement for slopes / landscaping (DC topic)",
    "material pass": "material exit or access gate pass",
    "gate pass": "permit for a truck / material to leave or enter site",
    "wir": "Work Inspection Request (DC reference type WIR)",
    "mir": "Material Inspection Request (DC reference type MIR)",
    "ncr": "Non-Conformance Report (DC reference type NCR)",
    "sor": "Site Observation Report (DC reference type SOR)",
    "rfi": "Request For Information; consultant code R = Responded",
    "prq": "Prequalification submittal (DC reference type PRQ)",
    "tec": "Technical submittal (DC reference type TEC)",
    "ms": "Method Statement (DC reference type MS)",
    "sd": "Shop Drawing (DC reference type SD)",
    "mat": "Material submittal (DC reference type MAT)",
    "cm": "construction manager (approves gate passes)",
    "re": "resident engineer (approves gate passes)",
}
_COMMON = set("""the and for you are with this that have not but what all can was from they will one there out about
your when which their them then just some like time into only know now see could would should please send make
need want done okay yes thanks hello also more much very here what's dont didnt cant its im it's u ur pls plz bro
ok hi hey why how who where wait stop sorry again first last next today tomorrow photo photos image images file""".split())


# ------------------------------------------------------------------ inputs
def read_router_log(paths: list[Path]) -> list[dict]:
    out = []
    for p in paths:
        for f in ([p] if p.is_file() else sorted(p.glob("*.jsonl")) if p.is_dir() else []):
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                text = d.get("text") or d.get("message") or d.get("text_masked") or ""
                intent = str(d.get("intent") or d.get("route") or "").upper()
                try:
                    conf = float(d.get("confidence", 1.0))
                except (TypeError, ValueError):
                    conf = 1.0
                out.append({"text": str(text), "intent": intent, "confidence": conf,
                            "method": str(d.get("method") or ""), "ts": d.get("ts")})
    return out


def read_histories(dirs: list[Path]) -> list[list[dict]]:
    convs = []
    for d in dirs:
        for f in (sorted(d.glob("*.json")) if d.is_dir() else []):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            turns = data.get("turns") if isinstance(data, dict) else None
            if not isinstance(turns, list):
                continue
            conv = []
            for t in turns:
                if isinstance(t, dict):
                    conv.append({"from": "user", "text": str(t.get("user") or "")})
                    conv.append({"from": "bot", "text": str(t.get("assistant") or "")})
            if conv:
                convs.append(conv)
    return convs


def read_legacy(paths: list[Path]) -> list[list[dict]]:
    convs = []
    for p in paths:
        conv = []
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            text = str(d.get("text") or "").strip()
            if not text:
                continue
            me = str(d.get("fromMe")).lower() == "true"
            conv.append({"from": "bot" if me else "user", "text": text, "ts": d.get("ts")})
        if conv:
            convs.append(conv)
    return convs


# ------------------------------------------------------------------ detectors
def _item(kind: str, payload: dict, examples: list[str], count: int = 1, why: str = "") -> dict:
    ident = hashlib.sha1(json.dumps([kind, payload], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]
    ex = list(dict.fromkeys(mask(e).replace("\n", " ")[:120] for e in examples if e))[:2]
    return {"id": ident, "kind": kind, "payload": payload, "why": why,
            "evidence": {"count": count, "examples": ex}, "status": "pending",
            "proposed": datetime.now().isoformat(timespec="seconds")}


def _eval_case(text: str, why: str, router, extra: list[str] | None = None) -> dict:
    t = mask(text).strip()[:300]
    guess = router.classify(t, [], {}) if router else {"intent": "CHAT"}
    payload = {"text": t, "lang": lang_of(t) if lang_of(t) != "none" else "none", "intent": None,
               "suggested_intent": guess["intent"], "tags": ["learned", why]}
    return _item("eval_case", payload, [text] + (extra or []), why=why)


def find_misses(convs: list[list[dict]], router) -> list[dict]:
    items = []
    for conv in convs:
        users = []
        for i, t in enumerate(conv):
            if t["from"] != "user":
                continue
            text = t["text"]
            prev_bot = next((conv[j] for j in range(i - 1, -1, -1) if conv[j]["from"] == "bot"), None)
            prev_user = next((conv[j] for j in range(i - 1, -1, -1) if conv[j]["from"] == "user"), None)
            # correction after a bot reply: the earlier question was misread
            if CORRECTION_RE.match(text) and prev_bot and prev_user and prev_user["text"].strip():
                items.append(_eval_case(prev_user["text"], "correction", router, [text]))
            # repeat of a recent question (with a bot reply in between)
            n = norm(text)
            if len(n) >= 6 and prev_bot:
                for u in users[-4:]:
                    if difflib.SequenceMatcher(None, n, norm(u)).ratio() >= 0.85:
                        items.append(_eval_case(text, "repeat", router))
                        break
            users.append(text)
        for i, t in enumerate(conv):
            if t["from"] == "bot" and (DONT_KNOW_RE.search(t["text"]) or NOT_FOUND_RE.search(t["text"])):
                prev_user = next((conv[j] for j in range(i - 1, -1, -1) if conv[j]["from"] == "user"), None)
                if prev_user and prev_user["text"].strip():
                    items.append(_eval_case(prev_user["text"], "dont_know", router))
    return items


def synonym_candidates(texts: list[str], vocab: set[str]) -> list[dict]:
    """Words a typo away (edit distance <= 2, same first letter) from a MASTER LOGS title word."""
    out, seen = [], set()
    by_first: dict[str, list[str]] = {}
    for v in vocab:
        by_first.setdefault(v[:1], []).append(v)
    for text in texts:
        for w in tokens(text):
            if len(w) < 5 or w in vocab or w in _COMMON or not w.isalpha() or not w.isascii() or w in seen:
                continue
            best = min(((lev(w, v, 2), v) for v in by_first.get(w[:1], []) if abs(len(v) - len(w)) <= 2),
                       default=(9, None))
            if best[1] and (best[0] == 1 or (best[0] == 2 and len(w) >= 7)):
                seen.add(w)
                out.append(_item("synonym", {"topic": best[1], "word": w}, [text],
                                 why=f"'{w}' is {best[0]} edit(s) from the title word '{best[1]}'"))
    return out


def router_candidates(entries: list[dict], router) -> list[dict]:
    low = [e for e in entries if e["confidence"] < 0.6 or e["method"] in ("model", "fallback")]
    items = [_eval_case(e["text"], "low_confidence", router) for e in low if e["text"].strip()]
    grams: Counter = Counter()
    votes: dict[str, Counter] = {}
    for e in low:
        toks = [t for t in tokens(e["text"]) if t not in _COMMON]
        seen = set()
        for n in (2, 1):
            for k in range(len(toks) - n + 1):
                g = " ".join(toks[k:k + n])
                if len(g) < 4 or g in seen:
                    continue
                seen.add(g)
                grams[g] += 1
                votes.setdefault(g, Counter())[e["intent"] if e["intent"] in INTENTS else "CHAT"] += 1
    for g, n in grams.most_common(30):
        if n < 2:
            break
        intent = votes[g].most_common(1)[0][0]
        items.append(_item("router_pattern", {"phrase": g, "intent": None, "suggested_intent": intent,
                                              "lang": lang_of(g)},
                           [e["text"] for e in low if g in norm(e["text"])][:2], n,
                           why=f"recurs in {n} low-confidence routes"))
    return items


def glossary_candidates(texts: list[str], truth=None) -> list[dict]:
    out = []
    joined = [norm(t) for t in texts]
    from bench.textutil import has_phrase
    for term, meaning in SEED_GLOSSARY.items():
        n = sum(1 for t in joined if has_phrase(t, term))
        in_logs = truth is not None and term.upper() in {f["type"] for f in truth.facts.values()}
        if n or in_logs:
            out.append(_item("glossary", {"term": term, "meaning": meaning}, [t for t in texts if has_phrase(t, term)][:2],
                             n, why="known project term seen in the logs" if n else "reference type in MASTER LOGS"))
    caps = Counter()
    for t in texts:
        for w in re.findall(r"\b[A-Z][a-z]{3,}\b", t):
            if w.lower() not in _COMMON and w.lower() not in SEED_GLOSSARY:
                caps[w] += 1
    for w, n in caps.most_common(15):
        if n >= 3:
            out.append(_item("glossary", {"term": w, "meaning": ""}, [t for t in texts if w in t][:2], n,
                             why="recurring unknown word: owner, please explain or reject (names: reject)"))
    return out


def propose(router_logs: list[Path], histories: list[Path], avas: list[Path], cfg: dict | None = None,
            router=None) -> list[dict]:
    from bench import truth as truth_mod
    router = router or load_router("v2")
    convs = read_histories(histories) + read_legacy(avas)
    entries = read_router_log(router_logs)
    items = find_misses(convs, router) + router_candidates(entries, router)
    truth = truth_mod.real_truth(cfg) if cfg else None
    freq: Counter = Counter()
    if truth is not None:
        for k in truth.facts:
            freq.update(set(truth.title_words(k)))
    vocab = {w for w, n in freq.items() if n >= 3}
    # only questions the bot could not answer / routed unsure, and only DC-looking ones
    asked = [i["payload"]["text"] for i in items if i["kind"] == "eval_case"
             and i["why"] in ("dont_know", "low_confidence", "repeat")
             and (i["payload"].get("suggested_intent") == "DC_LOOKUP" or DC_CUE_RE.search(i["payload"]["text"]))]
    if vocab:
        items += synonym_candidates(asked, vocab)
    user_texts = [t["text"] for c in convs for t in c if t["from"] == "user"] + [e["text"] for e in entries]
    items += glossary_candidates(user_texts, truth)
    uniq = {}
    for it in items:
        if it["id"] in uniq:
            uniq[it["id"]]["evidence"]["count"] += 1
        else:
            uniq[it["id"]] = it
    return list(uniq.values())


# ------------------------------------------------------------------ review file
def review_path(cfg: dict, override: str | None = None) -> Path:
    if override:
        return Path(override)
    from bench.run import state_dir
    return state_dir(cfg) / "learn" / "review.json"


def load_review(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"items": []}


def save_review(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def merge_items(review: dict, new: list[dict]) -> int:
    have = {i["id"] for i in review["items"]}
    added = [i for i in new if i["id"] not in have]   # decided items are never re-proposed
    review["items"].extend(added)
    return len(added)


def set_status(review: dict, ids: list[str], status: str, intent: str | None = None, meaning: str | None = None,
               topic: str | None = None) -> list[str]:
    done = []
    for it in review["items"]:
        if it["id"] not in ids or it["status"] in ("applied",):
            continue
        p = it["payload"]
        if status == "approved":
            if it["kind"] in ("eval_case", "router_pattern"):
                p["intent"] = intent or p.get("intent") or p.get("suggested_intent")
                if p["intent"] not in INTENTS:
                    continue
            if it["kind"] == "glossary":
                if meaning:
                    p["meaning"] = meaning.strip()[:160]
                if not p.get("meaning"):
                    continue   # an unexplained term cannot be approved
            if it["kind"] == "synonym" and topic:
                p["topic"] = topic
        it["status"] = status
        it["decided"] = datetime.now().isoformat(timespec="seconds")
        done.append(it["id"])
    return done


# ------------------------------------------------------------------ apply
def candidate(current: dict, items: list[dict]) -> dict:
    snap = json.loads(json.dumps(current))
    snap["parent"] = current.get("version", 0)
    snap["version"] = int(current.get("version", 0)) + 1
    snap["created"] = datetime.now().astimezone().isoformat(timespec="seconds")
    have_p = {(norm(p["phrase"]), p["intent"]) for p in snap["router_patterns"]}
    have_g = {norm(g["term"]) for g in snap["glossary"]}
    for it in items:
        p = it["payload"]
        if it["kind"] == "router_pattern" and (norm(p["phrase"]), p["intent"]) not in have_p:
            snap["router_patterns"].append({"phrase": mask(p["phrase"])[:60], "intent": p["intent"],
                                            "lang": p.get("lang", "en"), "id": it["id"]})
        elif it["kind"] == "synonym":
            words = snap["synonyms"].setdefault(p["topic"], [])
            if p["word"] not in words:
                words.append(mask(p["word"])[:40])
        elif it["kind"] == "glossary" and norm(p["term"]) not in have_g:
            snap["glossary"].append({"term": mask(p["term"])[:40], "meaning": mask(p["meaning"])[:160], "id": it["id"]})
    return snap


def new_cases(items: list[dict], existing_ids: set[str]) -> list[dict]:
    out = []
    n = 1 + sum(1 for i in existing_ids if i.startswith("lrn-"))
    for it in items:
        if it["kind"] != "eval_case":
            continue
        p = it["payload"]
        out.append({"id": f"lrn-{n:03d}", "text": p["text"], "lang": p["lang"], "intent": p["intent"],
                    "attachments": [], "context": {}, "tags": p.get("tags", ["learned"]), "source": "learned",
                    "expect": {"behavior": "act" if p["intent"] in ("GATEPASS", "APPROVAL_COMMAND") else "answer"},
                    "note": f"learned item {it['id']}"})
        n += 1
    return out


def bench_scores(cfg: dict, snap: dict, cases: list[dict]) -> dict:
    from bench.run import offline
    s, _ = offline(cfg, "v2", snap, use_real=True, cases=cases)
    return gate_score(s)


def apply(cfg: dict, review: dict, dry_run: bool = False, folder: Path | None = None, cases_dir: Path | None = None,
          scorer=None) -> dict:
    from bench import caseset
    folder = Path(folder) if folder else learned_mod.DIR
    # no folder given: read every case set (repo + private), write the learned ones to the private folder
    private = caseset.private_cases_dir(cfg)
    write_dir = Path(cases_dir) if cases_dir else private if private.parents[1].is_dir() else CASES_DIR
    todo = [i for i in review["items"] if i["status"] == "approved"]
    if not todo:
        return {"result": "nothing_approved"}
    current = learned_mod.load(folder=folder)
    snap = candidate(current, todo)
    cases = caseset.load(cases_dir, cfg=cfg)            # no folder: the default union
    added = new_cases(todo, {c["id"] for c in cases})
    for c in added:
        errs = caseset.validate(c)
        if errs:
            return {"result": "invalid_case", "errors": errs}
    scorer = scorer or (lambda s: bench_scores(cfg, s, cases))
    before, after = scorer(current), scorer(snap)
    drops = regressed(before, after)
    entry = {"ts": datetime.now().isoformat(timespec="seconds"), "from": current.get("version", 0),
             "to": snap["version"], "items": [i["id"] for i in todo], "before": before, "after": after,
             "new_cases": [c["id"] for c in added]}
    if drops:
        entry.update(result="rejected_regression", dropped=drops)
        for i in todo:
            i["status"] = "rejected_regression"
            i["regression"] = drops
    else:
        entry["result"] = "dry_run" if dry_run else "applied"
    if dry_run:
        return entry
    with (folder / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    if drops:
        return entry
    name = f"v{snap['version']:04d}.json"
    (folder / name).write_text(json.dumps(snap, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder / "current.json").write_text(json.dumps({"version": snap["version"], "file": name}) + "\n", encoding="utf-8")
    if added:
        write_dir.mkdir(parents=True, exist_ok=True)
        with (write_dir / LEARNED_CASES.name).open("a", encoding="utf-8", newline="\n") as f:
            for c in added:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
    for i in todo:
        i["status"] = "applied"
        i["version"] = snap["version"]
    return entry


def rollback(to: int | None = None, folder: Path | None = None) -> dict:
    folder = Path(folder) if folder else learned_mod.DIR
    cur = learned_mod.load(folder=folder)
    target = cur.get("parent") if to is None else to
    if target is None:
        return {"result": "nothing_to_roll_back"}
    name = f"v{int(target):04d}.json"
    if not learned_mod.valid(learned_mod._read(folder / name)):
        return {"result": "no_such_version", "version": target}
    (folder / "current.json").write_text(json.dumps({"version": int(target), "file": name}) + "\n", encoding="utf-8")
    entry = {"ts": datetime.now().isoformat(timespec="seconds"), "result": "rollback", "from": cur.get("version"),
             "to": int(target)}
    with (folder / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


# ------------------------------------------------------------------ CLI
def _show(it: dict) -> str:
    p = it["payload"]
    if it["kind"] == "eval_case":
        body = f"case: {p['text']!r}  intent={p.get('intent') or '?'} (router guess {p.get('suggested_intent')})"
    elif it["kind"] == "router_pattern":
        body = f"pattern: {p['phrase']!r} -> {p.get('intent') or '?'} (guess {p.get('suggested_intent')})"
    elif it["kind"] == "synonym":
        body = f"synonym: {p['word']!r} = {p['topic']!r}"
    else:
        body = f"glossary: {p['term']!r} = {p.get('meaning') or '(meaning needed)'}"
    ex = " | ".join(it["evidence"]["examples"])
    return f"[{it['id']}] {it['status']:<9} {it['kind']:<14} {body}\n    why: {it['why']} · seen {it['evidence']['count']}x · e.g. {ex}"


def interactive(review: dict, inp=input, out=print) -> int:
    n = 0
    out("Check every item for private names / numbers before approving. a=approve r=reject s=skip q=quit")
    for it in review["items"]:
        if it["status"] != "pending":
            continue
        out(_show(it))
        ans = (inp("a/r/s/q? ") or "s").strip().lower()
        if ans == "q":
            break
        if ans == "r":
            set_status(review, [it["id"]], "rejected")
            n += 1
        elif ans == "a":
            intent = meaning = None
            if it["kind"] in ("eval_case", "router_pattern"):
                intent = (inp(f"intent [{it['payload'].get('suggested_intent')}] ({'/'.join(INTENTS)}): ") or "").strip().upper() or None
            if it["kind"] == "glossary" and not it["payload"].get("meaning"):
                meaning = inp("meaning: ").strip() or None
            if set_status(review, [it["id"]], "approved", intent, meaning):
                n += 1
            else:
                out("  not approved (needs a valid intent / a meaning)")
    return n


def main(argv=None) -> int:
    from bench.run import find_config
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(prog="python -m bench.learn")
    ap.add_argument("--review-file", default=None)
    ap.add_argument("--config", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--router-log", nargs="*", default=[])
    p.add_argument("--history-dir", nargs="*", default=None)
    p.add_argument("--legacy-messages", nargs="*", default=[])
    p.add_argument("--ava-messages", nargs="*", default=[], dest="ava_messages", help=argparse.SUPPRESS)   # legacy name
    p = sub.add_parser("list")
    p.add_argument("--status", default=None, choices=STATUSES)
    sub.add_parser("review")
    p = sub.add_parser("approve")
    p.add_argument("ids", nargs="+")
    p.add_argument("--intent", default=None)
    p.add_argument("--meaning", default=None)
    p.add_argument("--topic", default=None)
    p = sub.add_parser("reject")
    p.add_argument("ids", nargs="+")
    p = sub.add_parser("apply")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("rollback")
    p.add_argument("--to", type=int, default=None)
    sub.add_parser("status")
    a = ap.parse_args(argv)
    cfg = find_config(a.config)
    rp = review_path(cfg, a.review_file)
    review = load_review(rp)
    if a.cmd == "propose":
        hist = [Path(x) for x in (a.history_dir if a.history_dir is not None else [str(REPO / ".sessions")])]
        items = propose([Path(x) for x in a.router_log], hist, [Path(x) for x in [*a.legacy_messages, *a.ava_messages]], cfg)
        n = merge_items(review, items)
        save_review(rp, review)
        kinds = Counter(i["kind"] for i in items)
        print(f"{len(items)} proposals ({dict(kinds)}), {n} new; review file: {rp}")
    elif a.cmd == "list":
        for it in review["items"]:
            if a.status is None or it["status"] == a.status:
                print(_show(it))
    elif a.cmd == "review":
        n = interactive(review)
        save_review(rp, review)
        print(f"{n} decisions saved to {rp}")
    elif a.cmd in ("approve", "reject"):
        done = set_status(review, a.ids, "approved" if a.cmd == "approve" else "rejected",
                          getattr(a, "intent", None), getattr(a, "meaning", None), getattr(a, "topic", None))
        save_review(rp, review)
        print(f"{a.cmd}d: {done or 'none (check ids; eval cases / patterns need a valid --intent, glossary a --meaning)'}")
    elif a.cmd == "apply":
        res = apply(cfg, review, a.dry_run)
        if not a.dry_run:
            save_review(rp, review)
        print(json.dumps(res, indent=1))
        return 0 if res.get("result") in ("applied", "dry_run", "nothing_approved") else 2
    elif a.cmd == "rollback":
        print(json.dumps(rollback(a.to)))
    elif a.cmd == "status":
        cur = learned_mod.load()
        print(f"learned v{cur.get('version')} · patterns {len(cur['router_patterns'])} · synonym topics "
              f"{len(cur['synonyms'])} · glossary {len(cur['glossary'])}")
        print("review:", dict(Counter(i["status"] for i in review["items"])), f"({rp})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
