"""Benchmark runner.

    python -m bench.run                  offline: router + DC tools (no model), real + synthetic truth
    python -m bench.run --intent-only    router only
    python -m bench.run --live           also real `claude -p` answers (owner's subscription), capped + cached
    options: --router main|module:attr   --learned PATH   --cases FILE...   --no-real   --tag NAME   --no-write

Offline writes bench/reports/<date>[-tag].md and .json: aggregate scores, case ids, the committed case
templates and which checks failed. Never message text resolved from real data, never DC answer text.
Live answers (they hold real data) are cached and reported only under the state folder outside the repo.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from bench import caseset, learned as learned_mod, scoring
from bench.router import load_router
from bench.textutil import lang_of
from bench import truth as truth_mod
from zevbot import names

REPO = Path(__file__).resolve().parents[1]
REPORTS = names.private_path("bench", "reports")


# ------------------------------------------------------------------ config
def find_config(path: str | None = None) -> dict:
    """paths.* from --config, the repo's config.local.json, or the main checkout's (worktrees)."""
    cands = [Path(path)] if path else [REPO / "config.local.json"]
    if not path:
        try:
            common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=REPO, capture_output=True,
                                    text=True, timeout=10).stdout.strip()
            if common:
                cands.append((REPO / common).resolve().parent / "config.local.json")
        except (OSError, subprocess.SubprocessError):
            pass
    for c in cands:
        try:
            return json.loads(c.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return {}


def state_dir(cfg: dict) -> Path:
    """Where live caches / live reports go: next to the bot's work dir (outside the repo), else bench/.cache."""
    work = ((cfg or {}).get("paths") or {}).get("work_dir")
    if work:
        p = Path(work).resolve().parent / "bench"
        if REPO not in p.parents:
            return p
    return Path(__file__).resolve().parent / ".cache"


# ------------------------------------------------------------------ core
class Bench:
    def __init__(self, cfg: dict, router_spec: str | None = None, learned: dict | None = None,
                 use_real: bool = True, tmp: Path | None = None):
        self.cfg = cfg
        self.tmp = Path(tmp or tempfile.mkdtemp(prefix="zevbot-bench-run-"))
        self.learned = learned if learned is not None else learned_mod.load()
        self.router = load_router(router_spec, self.learned)
        self.router_name = getattr(self.router, "name", str(router_spec))
        self.real = truth_mod.real_truth(cfg, str(self._mk("truth"))) if use_real else None
        self.synth, self.synth_paths = truth_mod.synthetic_truth(self._mk("synth"))
        self.adv, self.adv_paths = truth_mod.adversarial_truth(self._mk("adversarial"))
        self._svc = {}

    def _mk(self, name: str) -> Path:
        p = self.tmp / name
        p.mkdir(parents=True, exist_ok=True)
        return p

    def service(self, which: str):
        if which in self._svc:
            return self._svc[which]
        from zevbot.dc.service import DCService
        dc = {"synonyms": learned_mod.dc_synonyms(self.learned)}
        if which == "synthetic":
            paths, clock = self.synth_paths, (lambda: truth_mod.SYNTH_NOW)
        elif which == "adversarial":
            from tests.fixtures.dc_adversarial import ADV_NOW
            paths, clock = self.adv_paths, (lambda: ADV_NOW)
            dc = {**dc, "consultant_name": "QQ"}
        else:
            p = (self.cfg.get("paths") or {})
            paths = {"master_logs": p.get("master_logs"), "gmail_index": p.get("gmail_index"),
                     "dc_discrepancies": str(self._mk("disc") / "disc.sqlite")}
            clock = time.time
        svc = DCService({"paths": paths, "dc": dc}, clock=clock, tmp_dir=str(self._mk(f"copies-{which}")),
                        state_dir=self._mk(f"state-{which}"))
        self._svc[which] = svc
        return svc

    def resolve_all(self, cases: list[dict]) -> tuple[list[dict], list[dict]]:
        ok, skipped = [], []
        for c in cases:
            t = {"real": self.real, "synthetic": self.synth, "adversarial": self.adv}.get(c.get("truth"))
            if c.get("truth") == "real" and self.real is None:
                skipped.append({"id": c["id"], "why": "no MASTER LOGS"})
                continue
            r = caseset.resolve(c, t)
            if r is None:
                skipped.append({"id": c["id"], "why": "slot not fillable"})
                continue
            r["_template"] = c["text"]
            ok.append(r)
        return ok, skipped

    def classify(self, c: dict) -> dict:
        t0 = time.perf_counter()
        try:
            res = self.router.classify(c["text"], c.get("attachments") or [], c.get("context") or {})
        except Exception as e:
            res = {"intent": "CHAT", "confidence": 0.0, "method": f"error:{type(e).__name__}"}
        ms = (time.perf_counter() - t0) * 1000
        return {"id": c["id"], "expected": c["intent"], "predicted": res["intent"], "confidence": res["confidence"],
                "method": res["method"], "tags": c.get("tags", []), "lang": c.get("lang"), "ms": ms}

    def dc_case(self, c: dict) -> dict:
        which = c.get("truth")
        svc = self.service(which)
        truth = {"real": self.real, "adversarial": self.adv}.get(which, self.synth)
        sender = f"bench-{c['id']}"
        dc = c["expect"]["dc"]
        t0 = time.perf_counter()
        try:
            if dc.get("followup_of"):
                svc.lookup(dc["followup_of"], "admin", sender)
            ask = svc.timeline if dc.get("tool") == "timeline" else svc.lookup   # dc_timeline cases name the tool
            res = ask(c["text"], "admin", sender)
        except Exception as e:
            res = {"status": f"error:{type(e).__name__}", "display": ""}
        ms = (time.perf_counter() - t0) * 1000
        # an Arabic question's display is Arabic: the structural checks (status words, list lines, dates) read the
        # English text the service keeps in last_display_en, the `lang` check reads the Arabic display itself
        english = (svc.last_display_en if res.get("lang") == "ar" else None) or res.get("display") or ""
        # a topic list longer than one message offers MORE: read every page as a user would, so the list checks
        # (every match listed, dates, revisions) and the claim checks see the whole list, never just page one
        pages, last = english, english
        for _ in range(15):
            if "Reply MORE" not in last:
                break
            try:
                more = svc.lookup("MORE", "admin", sender)
            except Exception as e:                  # a MORE that fails fails the case: never a silent page one
                res = {"status": f"error:more:{type(e).__name__}", "display": ""}
                pages = ""
                break
            last = (svc.last_display_en if more.get("lang") == "ar" else None) or more.get("display") or ""
            pages += "\n\n" + last
        sc = scoring.dc_check(c, res.get("status"), pages, truth, shown=res.get("display") or "")
        contra = self.contradictions(svc, c["text"], {**res, "display": english})
        return {"id": c["id"], "truth": which, "status": res.get("status"), "ok": sc["ok"], "checks": sc["checks"],
                "claims": sc["claims"]["total"], "hallucinated": sc["claims"]["hallucinated"],
                "bad": sc["claims"]["bad"] if which != "real" else [b.split(":")[0] for b in sc["claims"]["bad"]],
                "contradictions": contra, "guarded": bool(res.get("guard")), "ms": ms, "tags": c.get("tags", [])}

    @staticmethod
    def contradictions(svc, text: str, res: dict) -> int:
        """Claims of the SENT answer that the resolver contradicts (zevbot/dc/guard.py), checked afresh."""
        if res.get("status") not in ("found", "multiple"):
            return 0
        try:
            q, ctx = svc._start(text, "admin", "dc_lookup")
            return len(svc._violations(res, q, ctx)) if q else 0
        except Exception:
            return 0

    def run(self, cases: list[dict], intent_only: bool = False) -> dict:
        resolved, skipped = self.resolve_all(cases)
        intent_rows = [self.classify(c) for c in resolved]
        out = {"intent_rows": intent_rows, "skipped": skipped, "resolved": resolved}
        lang_rows = [(c["lang"], lang_of(c["text"])) for c in resolved]
        out["lang_label_agreement"] = sum(1 for a, b in lang_rows if a == b or (a == "mixed" and b in ("en", "ar"))) / max(1, len(lang_rows))
        if not intent_only:
            out["dc_rows"] = [self.dc_case(c) for c in resolved if (c.get("expect") or {}).get("dc")]
            out["noise_rows"] = [noise_case(c) for c in resolved if "noise" in (c.get("expect") or {})]
            out["mpe"] = messages_per_event(resolved)
        return out


def noise_case(c: dict) -> dict:
    """The HSE noise command (zevbot/hse/noise_desk.py): expect.noise is {kind, date} (date null: unreadable, the
    sender is asked) or false (not the command). context.today / context.hour fix the clock."""
    import datetime as _dt
    from zevbot.hse.noise_desk import parse_command
    ctx = c.get("context") or {}
    today = _dt.date.fromisoformat(ctx.get("today", "2026-11-16"))
    got = parse_command(c["text"], today, int(ctx.get("hour", 9)))
    want = c["expect"]["noise"]
    got_j = False if got is None else {"kind": got[0], "date": got[1].isoformat() if got[1] else None}
    return {"id": c["id"], "ok": got_j == want, "got": got_j, "want": want}


def messages_per_event(cases: list[dict]) -> dict:
    """Feed the text cases (and the photo cases as photo events) of one sender through a real Pilot on the stub
    bridge with a fake responder; count outbound messages per inbound event (spam check)."""
    from bench.harness import EchoResponder, Harness
    h = Harness(1, live=True)
    try:
        p = h.pilot(EchoResponder())
        s = h.senders[0]
        events = 0
        for i, c in enumerate(cases):
            h.clock.t += 120                        # each case is its own moment (no batching between cases)
            atts = c.get("attachments") or []
            if atts:
                for j, a in enumerate(atts):
                    p.intake(h.photo(s, f"mpe{i}p{j}", caption=c["text"] if j == 0 else ""))
                    events += 1
                h.clock.t += 120
            elif c["text"].strip():
                p.intake(h.text(s, f"mpe{i}", c["text"]))
                events += 1
            p.run_ready()
        sends = len(h.network_sends())
        return {"events": events, "sends": sends, "per_event": round(sends / events, 3) if events else None}
    finally:
        h.close()


# ------------------------------------------------------------------ summary + report
def summarise(out: dict, meta: dict) -> dict:
    s = {"meta": meta, "intent": scoring.intent_scores(out["intent_rows"]),
         "router_latency": scoring.latency([r["ms"] for r in out["intent_rows"]]),
         "skipped": out["skipped"], "lang_label_agreement": round(out["lang_label_agreement"], 3)}
    if "dc_rows" in out:
        rows = out["dc_rows"]
        claims = sum(r["claims"] for r in rows)
        hall = sum(r["hallucinated"] for r in rows)
        by = {}
        for w in ("real", "synthetic", "adversarial"):
            sub = [r for r in rows if r["truth"] == w]
            by[w] = {"n": len(sub), "correct": sum(r["ok"] for r in sub),
                     "correct_rate": (sum(r["ok"] for r in sub) / len(sub)) if sub else None}
        fails = {}
        for r in rows:
            for k, v in r["checks"].items():
                if not v:
                    fails[k] = fails.get(k, 0) + 1
        s["dc"] = {"n": len(rows), "correct_rate": (sum(r["ok"] for r in rows) / len(rows)) if rows else None,
                   "by_truth": by, "failed_checks": fails, "claims": claims, "hallucinated": hall,
                   "hallucination_rate": (hall / claims) if claims else 0.0,
                   "contradictions": sum(r.get("contradictions", 0) for r in rows),
                   "guarded": sum(1 for r in rows if r.get("guarded")),
                   "latency": scoring.latency([r["ms"] for r in rows])}
        # end to end offline: routed right AND the DC tool answered right
        rmap = {r["id"]: r for r in out["intent_rows"]}
        e2e = [rmap[r["id"]]["predicted"] == "DC_LOOKUP" and r["ok"] for r in rows]
        s["dc"]["end_to_end_rate"] = (sum(e2e) / len(e2e)) if e2e else None
        s["messages_per_event"] = out.get("mpe")
    if out.get("noise_rows"):
        nr = out["noise_rows"]
        s["noise"] = {"n": len(nr), "correct": sum(r["ok"] for r in nr), "misses": [r["id"] for r in nr if not r["ok"]]}
    s["gate"] = scoring.gate_score(s)
    return s


def _pct(v) -> str:
    return "-" if v is None else f"{100 * v:.1f}%"


def markdown(s: dict, out: dict) -> str:
    m, i = s["meta"], s["intent"]
    L = [f"# Bench report {m['date']}{(' (' + m['tag'] + ')') if m.get('tag') else ''}", "",
         f"Router: `{m['router']}` · learned data v{m['learned_version']} · commit `{m['commit']}` · "
         f"cases: {m['cases_total']} loaded, {m['cases_run']} run, {len(s['skipped'])} skipped "
         f"· MASTER LOGS truth: {'yes' if m['real_truth'] else 'no (real DC cases skipped)'}", "",
         "Offline: no model was called. DC answers are the DC service's own text, scored against facts read "
         "straight from MASTER LOGS / the Gmail index (real) or the synthetic fixtures.", "",
         "## Intent", "", f"Accuracy **{_pct(i['accuracy'])}** · macro F1 {_pct(i['macro_f1'])} · n={i['n']} · "
         f"low-confidence (<0.6) routes: {i['low_confidence']['n']} ({_pct(i['low_confidence']['accuracy'])} right)", "",
         f"Router would ask its model: {_pct(i['ask_rate'])} of cases (offline these count as CHAT) · accuracy on "
         f"rule-decided cases {_pct(i['accuracy_decided'])} · code-vs-model route accuracy (CHAT and DC_LOOKUP both "
         f"go to the model) {_pct(i['route_accuracy'])}", "",
         "| Class | Support | Precision | Recall | F1 |", "|---|---|---|---|---|"]
    for c, v in i["per_class"].items():
        L.append(f"| {c} | {v['support']} | {_pct(v['precision'])} | {_pct(v['recall'])} | {_pct(v['f1'])} |")
    labels = list(i["confusion"])
    L += ["", "Confusion (rows = expected, columns = predicted):", "",
          "| | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
    for e in labels:
        L.append(f"| **{e}** | " + " | ".join(str(i["confusion"][e][p]) for p in labels) + " |")
    L += ["", "| Language | n | Accuracy |", "|---|---|---|"]
    for k, v in i["by_lang"].items():
        if v["n"]:
            L.append(f"| {k} | {v['n']} | {_pct(v['accuracy'])} |")
    L += ["", "| Tag | n | Accuracy |", "|---|---|---|"]
    for k, v in sorted(i["by_tag"].items(), key=lambda kv: (kv[1]["accuracy"] or 0, -kv[1]["n"])):
        if v["n"] >= 3:
            L.append(f"| {k} | {v['n']} | {_pct(v['accuracy'])} |")
    L += ["", "| Router rule (method) | n | Right |", "|---|---|---|"]
    for k, v in sorted(i["by_method"].items(), key=lambda kv: -kv[1]["n"]):
        L.append(f"| {k} | {v['n']} | {_pct(v['correct'] / v['n'])} |")
    if "dc" in s:
        d = s["dc"]
        L += ["", "## DC answers", "",
              f"Correct **{_pct(d['correct_rate'])}** (n={d['n']}; real {_pct(d['by_truth']['real']['correct_rate'])} "
              f"n={d['by_truth']['real']['n']}, synthetic {_pct(d['by_truth']['synthetic']['correct_rate'])} "
              f"n={d['by_truth']['synthetic']['n']}) · routed right and answered right: {_pct(d['end_to_end_rate'])}",
              f"Hallucination rate **{_pct(d['hallucination_rate'])}** ({d['hallucinated']} of {d['claims']} claims)",
              f"Contradictions sent **{d.get('contradictions', 0)}** · answers the guard rebuilt or cut to the safe "
              f"minimum: {d.get('guarded', 0)} · adversarial set: "
              f"{_pct(d['by_truth']['adversarial']['correct_rate'])} n={d['by_truth']['adversarial']['n']}",
              f"Failed checks: {', '.join(f'{k} {v}' for k, v in sorted(d['failed_checks'].items())) or 'none'}", ""]
        mpe = s.get("messages_per_event") or {}
        L.append(f"Messages per inbound event (pilot on the stub bridge, fake model): {mpe.get('per_event')} "
                 f"({mpe.get('sends')} sends for {mpe.get('events')} events)")
    if "noise" in s:
        L += ["", "## HSE noise commands", "",
              f"Parsed right: {s['noise']['correct']} of {s['noise']['n']}"
              + (f" (misses: {', '.join(s['noise']['misses'])})" if s["noise"]["misses"] else "")]
    lat = s["router_latency"]
    L += ["", "## Latency (offline)", "", f"Router p50 {lat['p50_ms']:.3f} ms · p95 {lat['p95_ms']:.3f} ms"]
    if "dc" in s and s["dc"]["latency"].get("p50_ms") is not None:     # a set without DC cases has no timings
        dl = s["dc"]["latency"]
        L.append(f"DC tool p50 {dl['p50_ms']:.1f} ms · p95 {dl['p95_ms']:.1f} ms · max {dl['max_ms']:.1f} ms")
    L += [f"Language labels agree with the detector on {_pct(s['lang_label_agreement'])} of cases.", ""]
    # failures (templates only)
    tmap = {c["id"]: c for c in out["resolved"]}
    miss = [r for r in out["intent_rows"] if r["expected"] != r["predicted"]]
    L += ["## Intent misses", "", "| Case | Expected | Got | Rule | Message (template) |", "|---|---|---|---|---|"]
    for r in miss:
        t = tmap[r["id"]]["_template"].replace("\n", " / ").replace("|", "\\|")[:80]
        L.append(f"| {r['id']} | {r['expected']} | {r['predicted']} | {r['method']} | {t} |")
    if "dc_rows" in out:
        bad = [r for r in out["dc_rows"] if not r["ok"] or r["hallucinated"] or r.get("contradictions")]
        L += ["", "## DC misses", "", "| Case | Service status | Failed checks | Hallucinated claims | Message (template) |",
              "|---|---|---|---|---|"]
        for r in bad:
            t = tmap[r["id"]]["_template"].replace("|", "\\|")[:70]
            fc = ", ".join(k for k, v in r["checks"].items() if not v) or "-"
            L.append(f"| {r['id']} | {r['status']} | {fc} | {r['hallucinated']} | {t} |")
    if s["skipped"]:
        L += ["", "Skipped: " + ", ".join(f"{x['id']} ({x['why']})" for x in s["skipped"])]
    return "\n".join(L) + "\n"


def commit_id() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True,
                              timeout=10).stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def offline(cfg: dict, router: str | None = None, learned: dict | None = None, use_real: bool = True,
            files: list[str] | None = None, intent_only: bool = False, cases: list[dict] | None = None,
            tag: str = "", folder=None) -> tuple[dict, dict]:
    cases = cases if cases is not None else caseset.load(folder, files=files, cfg=cfg)
    b = Bench(cfg, router, learned, use_real)
    out = b.run(cases, intent_only)
    meta = {"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "router": b.router_name,
            "learned_version": b.learned.get("version", 0), "commit": commit_id(), "cases_total": len(cases),
            "cases_run": len(out["resolved"]), "real_truth": b.real is not None, "tag": tag,
            "mode": "intent-only" if intent_only else "offline"}
    out["_bench"] = b
    return summarise(out, meta), out


def public_json(s: dict, out: dict) -> dict:
    """What may be committed: scores + per-case ids/labels/checks, no resolved text, no answers."""
    rows = [{k: r[k] for k in ("id", "expected", "predicted", "confidence", "method")} for r in out["intent_rows"]]
    dc = [{k: r[k] for k in ("id", "truth", "status", "ok", "checks", "hallucinated")} for r in out.get("dc_rows", [])]
    return {"summary": s, "intent_cases": rows, "dc_cases": dc}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.run")
    ap.add_argument("--intent-only", action="store_true")
    ap.add_argument("--live", action="store_true", help="also run real claude -p (subscription) on a capped sample")
    ap.add_argument("--router", default=None)
    ap.add_argument("--learned", default=None, help="path of a learned snapshot (default: bench/learned/current.json)")
    ap.add_argument("--cases", nargs="*", default=None, help="case files (names or stems) to run")
    ap.add_argument("--heldout", action="store_true",
                    help="run the held-out set (bench/heldout) instead of bench/cases; report tag 'heldout'")
    ap.add_argument("--config", default=None)
    ap.add_argument("--no-real", action="store_true", help="skip MASTER LOGS cases (CI / no data)")
    ap.add_argument("--tag", default="")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--live-max", type=int, default=25)
    ap.add_argument("--live-workers", type=int, default=2)
    ap.add_argument("--live-interval", type=float, default=5.0)
    ap.add_argument("--live-router-max", type=int, default=60,
                    help="with --live: at most this many real router classification calls (0 = skip)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    cfg = find_config(a.config)
    learned = learned_mod.load(a.learned) if a.learned else None
    if a.heldout and not a.tag:
        a.tag = "heldout"
    s, out = offline(cfg, a.router, learned, not a.no_real, a.cases, a.intent_only, tag=a.tag,
                     folder=caseset.HELDOUT_DIR if a.heldout else None)
    md = markdown(s, out)
    if a.live:
        from bench import live
        lsum = live.run(cfg, out["resolved"], s, state_dir(cfg), max_cases=a.live_max, workers=a.live_workers,
                        interval_s=a.live_interval, truth=out["_bench"].real)
        md += "\n" + live.markdown_public(lsum)
        s["live"] = lsum["public"]
        if a.live_router_max > 0:
            rsum = live.route_live(cfg, out["resolved"], out["intent_rows"], state_dir(cfg),
                                   interval_s=a.live_interval, max_calls=a.live_router_max)
            md += "\n" + live.markdown_router(rsum)
            s["live_router"] = rsum["public"]
    sys.stdout.write(md)
    if not a.no_write:
        REPORTS.mkdir(parents=True, exist_ok=True)
        day = datetime.now().strftime("%Y-%m-%d") + (f"-{a.tag}" if a.tag else "")
        (REPORTS / f"{day}.md").write_text(md, encoding="utf-8")
        (REPORTS / f"{day}.json").write_text(json.dumps(public_json(s, out), indent=1, default=str), encoding="utf-8")
        print(f"\nwrote {REPORTS / day}.md and .json")
        try:   # counts-only growth line outside Git (zevbot/brain); never fails a bench run
            from zevbot.brain import benchline
            from zevbot.brain.snapshot import brain_dir_for
            bd = brain_dir_for(cfg)
            if bd.parent.is_dir():   # never create a state folder
                benchline.append(benchline.summary_line(s, out, a.tag, bool(a.cases) or a.heldout), bd / "bench_history.jsonl")
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
