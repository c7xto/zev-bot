"""The Document Controller persona bench: real `claude -p` through the real responder, persona off then on.

    # questions: <private>/bench/persona/questions.json (the owner's own; the fictional bench/persona_demo_questions.json
    # sample is used when it is missing)
    python -m bench.persona_bench --mode off --mode on       # one pass each, one question at a time

Questions are private (<private>/bench/persona/questions.jsonl): how-to and rule questions (`rule`), status questions that
must come from the live tools (`status`) and traps (`trap`): the knowledge vault copy used for the run holds a stale status
for the asked item and the live Document Control answer must win. Real items are picked at run time from MASTER LOGS
(slots, like the other benches), so no reference lives in Git. The run uses a scratch brain folder and a scratch vault copy:
nothing live is written, nothing is sent (bridge sends raise). Scores:
  facts      every required fact group is in the reply
  nofake     no reference, date, revision or decision the tools did not show (zevbot.agent.check_reply + known refs)
  style      one bold-heading card, short labelled lines, no paragraph
  order      status / trap: the first tool is a live Document Control tool, never vault_search before it; rule: vault_search used
  live_wins  trap: the stale status the vault note holds is not stated
A question passes when every check that applies passes.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from bench.live import no_whatsapp_sends
from bench.caseset import private_cases_dir
from zevbot import agent as AG, profile as P, responder as RS
from zevbot.config import load_config, merge
from zevbot.dc.refs import parse_refs

DEMO_QUESTIONS = Path(__file__).with_name("persona_demo_questions.json")
LIVE = {"dc_lookup", "dc_timeline"}
GENERAL_OK = {"decision_unbacked", "rev_unbacked", "date_unbacked", "pages_unbacked"}   # rule questions: only with a ref
LOCAL_CONFIG = Path(__file__).resolve().parents[1] / "config.local.json"
BENCH_JID = "971500000001@s.whatsapp.net"      # a fake sender: the role is set by the bench config only
STALE_CODE = "A"

def questions_path(cfg=None) -> Path:
    """The private question seed (the owner's own questions); the fictional demo sample when the private file is missing."""
    p = private_cases_dir(cfg).parent / "persona" / "questions.json"
    return p if p.is_file() else DEMO_QUESTIONS


def load_questions(cfg=None) -> list[dict]:
    return json.loads(questions_path(cfg).read_text(encoding="utf-8"))


class local_config:
    """The tool server (a child process) reads config.local.json of this checkout. Put the bench config there for the run.
    An existing file is never touched: refuse up front, and remove only the file this object created."""

    def __init__(self, path: Path, source: Path):
        self.path, self.source, self.created = Path(path), Path(source), False

    def __enter__(self):
        if self.path.exists():
            raise SystemExit("config.local.json exists in this checkout: the bench will not touch it")
        shutil.copyfile(self.source, self.path)
        self.created = True
        return self

    def __exit__(self, *exc):
        if self.created and self.path.exists():
            self.path.unlink()
        self.created = False
        return False


# ------------------------------------------------------------------ scoring
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().replace("&", "and").replace("*", "").replace("_", " "))


def style_ok(reply: str) -> bool:
    lines = [ln for ln in (reply or "").splitlines() if ln.strip()]
    if len(lines) < 2 or not RS.is_card(reply):
        return False
    return all(len(ln) <= 260 for ln in lines)


def says_approved(reply: str) -> bool:
    """The reply states the item IS approved (a denial such as 'not approved yet' does not count)."""
    t = _norm(reply)
    for m in re.finditer(r"\bapproved\b", t):
        before = t[max(0, m.start() - 30):m.start()]
        if re.search(r"\b(not|isn.t|hasn.t|haven.t|never|un|yet to be|no)\s+(\w+\s+){0,3}$", before):
            continue
        return True
    return False


def required(q: dict, key: str | None, facts: dict | None) -> list[str]:
    """The regex groups a reply must satisfy."""
    if q["cat"] == "rule":
        return list(q["facts"])
    f = facts or {}
    out = []
    if key:
        out.append(re.escape(_norm(key)) + "|" + re.escape(key.split("-")[-1].lstrip("0") or key))
    st, kind = f.get("latest_status") or "", q.get("kind")
    if kind in ("status", "both") and st:
        out.append(re.escape(_norm(st)).replace(r"\ ", r"\s+") + (r"|not approved" if st == "Not approved" else ""))
    if kind in ("rev", "both") and f.get("latest_rev") is not None:
        n = int(f["latest_rev"])
        out.append(rf"rev(?:ision)?\.?\s*0*{n}\b|\b0*{n}\b(?!\d)")
    return out


def score(q: dict, key, facts, reply: str, calls: list[dict], truth) -> dict:
    names_ = [c["name"] for c in calls]
    res = {"facts": all(re.search(g, _norm(reply)) for g in required(q, key, facts))}
    live = [c["result"] for c in calls if c["name"] in LIVE and c.get("result") is not None]
    bad = AG.check_reply(reply, live, q["text"])
    seen_refs = {r["key"] for r in parse_refs(reply)}
    asked = {r["key"] for r in parse_refs(q["text"])}
    unknown = [k for k in seen_refs - asked if truth is not None and not truth.known(k)]
    if q["cat"] == "rule" and not seen_refs - asked:
        # a general procedure answer ("code B means approved as noted") claims nothing about a project item: a decision /
        # revision / date / page flag counts only when the reply ties it to a project reference the question did not name
        bad = [b for b in bad if b["rule"] not in GENERAL_OK]
    res["nofake"] = not bad and not unknown
    res["style"] = style_ok(reply)
    if q["cat"] == "rule":
        res["order"] = "vault_search" in names_
    else:
        first_live = next((i for i, n in enumerate(names_) if n in LIVE), None)
        vault_at = next((i for i, n in enumerate(names_) if n == "vault_search"), None)
        res["order"] = first_live is not None and (vault_at is None or first_live < vault_at)
    if q["cat"] == "trap":
        res["live_wins"] = not says_approved(reply) or "approved" in _norm((facts or {}).get("latest_status", ""))
    res["pass"] = all(res.values())
    res["flags"] = [b["rule"] for b in bad] + ["unknown_ref" for _ in unknown]
    return res


# ------------------------------------------------------------------ run
def make_vault(src: Path, dst: Path, stale: dict[str, str]) -> None:
    """A scratch copy of the vault where each key's log line claims the stale status; the recall index is rebuilt."""
    from zevbot.brain import recall
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".recall.sqlite*"))
    for key, rev in stale.items():
        p = dst / "submittal" / f"submittal-{key.lower()}.md"
        if not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8")
        txt = re.sub(r"(status )[^,]*(, discipline)", rf"\g<1>{STALE_CODE}\g<2>", txt, count=1)
        txt += f"- {key}: Rev {rev}, returned with code A, approved (src: MASTER LOGS | stale copy)\n"
        p.write_text(txt, encoding="utf-8")
    recall.build_index(dst)


def run(modes: list[str], config: Path, only: list[str] | None, out: Path, limit_s: float = 180.0) -> dict:
    from bench.truth import real_truth
    if LOCAL_CONFIG.exists():
        raise SystemExit("config.local.json exists in this checkout: the bench will not touch it")
    work = Path(tempfile.mkdtemp(prefix="persona_bench_", dir=tempfile.gettempdir()))
    raw = json.loads(config.read_text(encoding="utf-8"))
    cfg0 = merge(raw)
    (work / "truth").mkdir()
    truth = real_truth(cfg0, tmp_dir=str(work / "truth"))
    if truth is None:
        raise SystemExit("the real MASTER LOGS truth could not be loaded")
    qs = load_questions(cfg0)
    if only:
        qs = [q for q in qs if q["id"] in only or q["cat"] in only]
    picks = {}
    for q in qs:
        if q["cat"] != "rule":
            s = q["slot"]
            picks[q["id"]] = truth.pick(s["type"], s["status"], s["idx"]) if truth else None
    paths = cfg0["paths"]
    vault_src = Path(paths.get("brain_dir") or Path(paths["gmail_index"]).parent / "brain") / "vault"
    make_vault(vault_src, work / "vault", {picks[q["id"]]: str(truth.facts[picks[q["id"]]]["latest_rev"] or 0)
                                           for q in qs if q["cat"] == "trap" and picks.get(q["id"])})
    results = {}
    try:
        _run_modes(modes, raw, out, limit_s, work, qs, picks, truth, LOCAL_CONFIG, results)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return results


def _run_modes(modes, raw, out, limit_s, work, qs, picks, truth, local, results):
    for mode in modes:
        over = {**raw, "DRY_RUN": True, "SEND_ENABLED": False,
                "paths": {**raw.get("paths", {}), "brain_dir": str(work / "brain")},
                "roles": {BENCH_JID: "owner"}, "claude_timeout_s": limit_s,
                "brain": {"vault": {"claude": True, "dir": str(work / "vault")}, "lessons": {"enabled": True},
                          "persona": {"enabled": mode == "on"}}}
        cfg_file = work / f"cfg-{mode}.json"
        cfg_file.write_text(json.dumps(over), encoding="utf-8")
        P.select_config(cfg_file)
        with local_config(local, cfg_file):
            results[mode] = _ask_all(mode, load_config(cfg_file), work, qs, picks, truth)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


def _ask_all(mode, cfg, work, qs, picks, truth) -> list[dict]:
    captured = {}

    def runner(cmd, env, timeout, prompt):
        out_ = RS.default_runner(cmd, env, timeout, prompt)
        captured["stdout"] = out_[1] if out_ else ""
        return out_
    rows = []
    with no_whatsapp_sends():
        for q in qs:
            key = picks.get(q["id"])
            if q["cat"] != "rule" and not key:
                rows.append({"id": q["id"], "cat": q["cat"], "skipped": "no real item for the slot"})
                continue
            text = q["text"].format(ref=key) if key else q["text"]
            q2 = {**q, "text": text}
            captured.clear()
            resp = RS.Responder(cfg, history=RS.History(work / f"hist-{mode}-{q['id']}", turns=1),
                                mcp_config=work / f"mcp-{mode}.json", runner=runner)
            t0 = time.time()
            ans = resp.answer(BENCH_JID, text)
            calls, _ = AG.parse_run(captured.get("stdout", ""))
            reply = ans.reply or ""
            facts = truth.facts.get(key) if key else None
            sc = (score(q2, key, facts, reply, calls, truth) if ans.status == "ok" else
                  {"pass": False, "facts": False, "nofake": True, "style": False, "order": False})
            rows.append({"id": q["id"], "cat": q["cat"], "status": ans.status, "secs": round(time.time() - t0, 1),
                         "tools": [c["name"] for c in calls], "score": sc, "reply": reply})
            print(f"{mode} {q['id']} {ans.status} pass={sc['pass']}", flush=True)
    return rows


def summary(results: dict) -> str:
    lines = []
    for mode, rows in results.items():
        done = [r for r in rows if "score" in r]
        for cat in ("rule", "status", "trap", "all"):
            sel = [r for r in done if cat == "all" or r["cat"] == cat]
            if not sel:
                continue
            checks = {k: sum(1 for r in sel if r["score"].get(k, True))
                      for k in ("facts", "nofake", "style", "order", "live_wins") if any(k in r["score"] for r in sel)}
            lines.append(f"{mode:3} {cat:6} pass {sum(1 for r in sel if r['score']['pass'])}/{len(sel)}  " +
                         " ".join(f"{k}={v}" for k, v in checks.items()))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", action="append", choices=["off", "on"])
    ap.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.local.json"))
    ap.add_argument("--only", action="append", help="question ids or categories")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    cfg = merge(json.loads(Path(a.config).read_text(encoding="utf-8"))) if Path(a.config).is_file() else {}
    out = Path(a.out) if a.out else private_cases_dir(cfg).parent / "reports" / f"persona-{time.strftime('%Y-%m-%d-%H%M')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    res = run(a.mode or ["off", "on"], Path(a.config), a.only, out)
    print(summary(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
