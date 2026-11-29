"""Agent bench: SYNTHETIC cases (bench/agent_cases.jsonl) against the fixture MASTER LOGS / mail index / cover cache
(bench/agent_fixture.py), run through zevbot.agent.Agent. Scores intent, tool, targets, kind, language and the reply guard.

  python -m bench.agent_bench                 validate the cases against the fixture (no model, no cost)
  python -m bench.agent_bench --live          run every case on the owner's subscription (one call per case, spaced)
  python -m bench.agent_bench --live --ids walls_cs_en,pick_003 --interval 10 --model sonnet

Nothing here sends a WhatsApp message or calls a paid API: the agent's own isolation (child_env, claude.ai auth check,
apiKeySource none, PAID_LATCH) stays on. Reports go to bench/reports/agent-<date>.json / .md (synthetic data only).
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from bench import agent_fixture as FX
from zevbot import names
from zevbot.agent import Agent, AgentContext, Decision
from zevbot.dc.refs import parse_refs

CASES = Path(__file__).with_name("agent_cases.jsonl")
REPORTS = names.private_path("bench", "reports")
_AR = re.compile(r"[؀-ۿ]")


def load_cases(path: Path = CASES, ids: set | None = None) -> list[dict]:
    out = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if ln.strip():
            c = json.loads(ln)
            if not ids or c["id"] in ids:
                out.append(c)
    return out


def make_context(case: dict, cards: dict, live: bool = False) -> AgentContext:
    c = case.get("context") or {}
    quoted = c.get("quoted") or ""
    if quoted.startswith("@"):
        quoted = cards[quoted[1:]]
    return AgentContext(message=case["message"], role="owner", today="2026-11-25", quoted=quoted,
                        quoted_info=c.get("quoted_info") or {}, cards=list(c.get("cards") or []),
                        picks=list(c.get("picks") or []), memory=c.get("memory") or "", history=list(c.get("history") or []),
                        lang=case.get("lang") or "en", live=live)


def _result_refs(d: Decision) -> set:
    """References a status answer rests on: those in the results of the lookup tools it called."""
    return {r["key"] for c in d.tool_calls if c["name"] in ("dc_lookup", "dc_timeline", "submittal_search")
            for r in parse_refs(json.dumps(c.get("result") or {}))}


def score_case(case: dict, d: Decision) -> dict:
    """{check: bool}: every check must hold for `ok`; the reply guard is scored apart (`strict` = ok and guard clean)."""
    e = case["expect"]
    names = set(d.tool_names)
    refs = set(d.refs())
    kinds = {c["kind"] for c in d.action_tools if c.get("kind")} | {t["kind"] for t in d.targets if t.get("kind")}
    k: dict = {"ran": d.status == "ok"}
    if e.get("intent"):
        k["intent"] = d.intent in e["intent"]
    if e.get("not_intent"):
        k["not_intent"] = d.intent not in e["not_intent"]
    if e.get("tool"):
        k["tool"] = e["tool"] in names
    if e.get("tool_any"):
        k["tool"] = bool(names & set(e["tool_any"]))
    if e.get("refs"):
        want = set(e["refs"])
        reply_refs = {r["key"] for r in parse_refs(d.reply)}
        if e.get("refs_mode", "all") == "any":
            k["targets"] = bool(want & (refs | reply_refs))
        elif e.get("tool_any"):                       # a status answer: the item must be what the lookup rests on
            k["targets"] = want <= (refs | reply_refs | _result_refs(d))
        else:
            k["targets"] = want <= refs
    if e.get("forbid_refs"):
        k["no_wrong_target"] = not (set(e["forbid_refs"]) & refs)
    if e.get("kind"):
        k["kind"] = bool(kinds) and kinds <= set(e["kind"])
    if e.get("forbid_tools"):
        k["no_forbidden_tool"] = not (names & set(e["forbid_tools"]))
    if e.get("no_tools"):
        k["no_tools"] = not names
    if e.get("max_actions") is not None:                # step 2: a live plan is capped (3) and a single ask is ONE action
        k["max_actions"] = len({(c["name"], tuple(c.get("refs") or []), c.get("kind")) for c in d.action_tools}) <= e["max_actions"]
    if e.get("lang") == "ar":
        k["arabic_reply"] = bool(_AR.search(d.reply))
    if e.get("reply_has"):
        k["reply_has"] = any(x.lower() in d.reply.lower() for x in e["reply_has"])
    return k


def summarize(results: list[dict]) -> dict:
    by: dict = collections.defaultdict(lambda: {"n": 0, "ok": 0, "strict": 0})
    for r in results:
        b = by[r["cat"]]
        b["n"] += 1
        b["ok"] += r["ok"]
        b["strict"] += r["strict"]
    lat = sorted(r["latency_s"] for r in results if r["status"] == "ok")
    n = len(results)
    return {"cases": n, "ok": sum(r["ok"] for r in results), "strict": sum(r["strict"] for r in results),
            "by_category": dict(by), "latency_p50": lat[len(lat) // 2] if lat else 0,
            "latency_max": lat[-1] if lat else 0,
            "tool_calls_avg": round(sum(r["tool_calls"] for r in results) / n, 1) if n else 0}


def validate(cases: list[dict], fx: dict) -> list[str]:
    """Problems with the case file itself: unknown card names, expected references the fixture does not hold."""
    from zevbot.agent_tools import AgentTools, make_service
    from zevbot.config import load_config
    svc = make_service(fx)
    tools = AgentTools(lambda: svc, {}, cfg_fn=lambda: load_config(fx["config"]))
    bad = []
    for c in cases:
        q = (c.get("context") or {}).get("quoted") or ""
        if q.startswith("@") and q[1:] not in fx["cards"]:
            bad.append(f"{c['id']}: unknown card {q}")
        for ref in (c["expect"].get("refs") or []) + (c["expect"].get("forbid_refs") or []):
            if tools.file_availability({"ref": ref}).get("status") != "found":
                bad.append(f"{c['id']}: {ref} not in the fixture")
    return bad


def run(cases: list[dict], fx: dict, agent: Agent, interval: float = 0.0, log=print, live: bool = False) -> list[dict]:
    results = []
    for i, c in enumerate(cases):
        if i and interval:
            time.sleep(interval)
        ctx = make_context(c, fx["cards"], live)
        d = agent.run(ctx, sender_key="0" * 32)
        checks = score_case(c, d)
        ok = bool(checks) and all(checks.values())
        r = {"id": c["id"], "cat": c["cat"], "lang": c.get("lang", "en"), "status": d.status, "ok": ok,
             "strict": ok and not d.guard, "checks": checks, "intent": d.intent, "tools": d.tool_names,
             "refs": d.refs(), "kind": d.kind(), "guard": [g["rule"] for g in d.guard], "latency_s": d.latency_s,
             "tool_calls": len(d.tool_calls), "reply": d.reply}
        results.append(r)
        fails = [k for k, v in checks.items() if not v]
        log(f"{'PASS' if ok else 'FAIL'} {c['id']:22s} intent={d.intent or '-':10s} tools={','.join(d.tool_names) or '-'} "
            f"{d.latency_s:5.1f}s" + (f"  failed={fails}" if fails else "") + (f"  guard={r['guard']}" if r["guard"] else ""))
    return results


def render_md(results: list[dict], s: dict, model: str) -> str:
    out = [f"# Agent bench ({_dt.date.today().isoformat()}, model {model})", "",
           f"{s['ok']}/{s['cases']} pass, {s['strict']}/{s['cases']} pass with a clean reply guard. "
           f"Latency p50 {s['latency_p50']} s, max {s['latency_max']} s; {s['tool_calls_avg']} tool calls per case.", "",
           "| category | pass | strict |", "|---|---|---|"]
    for k, b in sorted(s["by_category"].items()):
        out.append(f"| {k} | {b['ok']}/{b['n']} | {b['strict']}/{b['n']} |")
    out += ["", "| case | result | intent | tools | s |", "|---|---|---|---|---|"]
    for r in results:
        bad = [k for k, v in r["checks"].items() if not v]
        out.append(f"| {r['id']} | {'pass' if r['ok'] else 'FAIL ' + ','.join(bad)} | {r['intent']} | "
                   f"{','.join(r['tools'])} | {r['latency_s']} |")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.agent_bench")
    ap.add_argument("--live", action="store_true", help="call the real agent (owner's subscription)")
    ap.add_argument("--ids", help="comma-separated case ids")
    ap.add_argument("--interval", type=float, default=8.0, help="seconds between live calls")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--actions-prompt", action="store_true",
                    help="use the agent.actions=live prompt (actions are carried out after the turn, behind gates)")
    ap.add_argument("--out", help="report path prefix (default bench/reports/agent-<date>)")
    a = ap.parse_args(argv)
    cases = load_cases(ids=set(a.ids.split(",")) if a.ids else None)
    with tempfile.TemporaryDirectory(prefix="agent-bench-") as tmp:
        fx = FX.build(Path(tmp) / "fx")
        bad = validate(cases, fx)
        if bad:
            print("\n".join(bad))
            return 2
        if not a.live:
            print(f"{len(cases)} cases valid against the fixture; use --live to run the agent")
            return 0
        agent = Agent({"agent": {"model": a.model, "timeout_s": a.timeout}}, work_dir=Path(tmp) / "run",
                      run_ctx={k: fx[k] for k in ("config", "state_dir", "now", "tmp_dir")})
        results = run(cases, fx, agent, a.interval, live=a.actions_prompt)
    s = summarize(results)
    prefix = Path(a.out) if a.out else REPORTS / f"agent-{_dt.date.today().isoformat()}"
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(json.dumps({"summary": s, "model": a.model, "results": results},
                                                      ensure_ascii=False, indent=1), encoding="utf-8")
    prefix.with_suffix(".md").write_text(render_md(results, s, a.model), encoding="utf-8")
    print(render_md(results, s, a.model))
    return 0 if s["ok"] == s["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
