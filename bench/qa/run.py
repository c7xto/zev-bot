"""The QA runner: every generated case through the REAL Pilot code with the fakes of bench/qa/env.py.

    PYTHONPATH=. python -X utf8 -m bench.qa.run [--scale 1.0] [--only family,..] [--limit N] [--out bench/qa/out]

Nothing is ever sent: env.py builds the Pilot with SEND_ENABLED false + DRY_RUN true, a fake bridge, a recording model
stub and a fake Gmail fetcher. The real data is a COPY (prepare_real: the MASTER LOGS index and workbook, the cover
sheet cache) made once into <out>/data. Run outputs (real refs and titles) stay under <out>, which is gitignored.

Writes <out>/results.jsonl (one record per case), <out>/summary.json and <out>/style.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from bench.qa import detect as DT
from zevbot import names
from bench.qa.env import MODEL_REPLY, QAEnv, prepare_real
from bench.qa.generate import build
from bench.qa.universe import Universe

SOFT = {"progress_cards"}        # by design (a progress card), reported as a UX finding, not a functional failure
STATE = Path(names.rel_state())


def _master_path() -> Path:
    """The workbook to COPY (read-only): QA_MASTER_LOGS, else paths.master_logs of the live config.local.json next to
    the repo. Never written, never committed (the copy lands in the gitignored out/ folder)."""
    import os
    env = os.environ.get("QA_MASTER_LOGS")
    if env:
        return Path(env)
    for cfg in (Path("config.local.json"), Path(__file__).resolve().parents[2] / "config.local.json"):
        try:
            return Path(json.loads(cfg.read_text(encoding="utf-8"))["paths"]["master_logs"])
        except (OSError, KeyError, ValueError):
            continue
    return Path("MASTER LOGS.xlsx")


MASTER = _master_path()


def leak_probes(u: Universe) -> list[dict]:
    """A brand-new sender's first message must never act on state: a bare number, a yes, LIST, MORE, 'send it'."""
    out = []
    for i, text in enumerate(["1", "2", "9", "yes", "ok", "LIST", "more", "MORE", "send it", "نعم", "١", "the commented one",
                              "full copy with comment sheet", "comment sheet", "what about rev 1"]):
        out.append({"id": f"leak-{i:03d}", "family": "leak", "feature": "state_leak", "role": "owner",
                    "turns": [{"text": text}],
                    "expect": [{"outcome": "not_file", "lang": "en", "allow": ["chat", "silent", "ask_ref", "submittals"],
                                "why": "a new sender has no list, proposal or card to answer",
                                "strict_no_chat": False}]})
    return out


def f9_cases(u: Universe) -> list[dict]:
    """Other file requests (F9). The QA copy has no request_roots: the right answer is the one 'not set up' line, from
    code (never the chat model, which cannot send files)."""
    out, keys = [], u.keys(("SD",))[:6]
    texts = ["send me the latest {k} drawing", "send the MASTER LOGS", "ارسل لي ملف {k}", "send me the pdf of {k}"]
    n = 0
    for k in keys:
        for t in texts:
            for role in ("owner", "site"):
                n += 1
                exp = {"outcome": "file_request", "lang": "ar" if "ارسل" in t else "en"} if role == "owner" else                     {"outcome": "not_file", "lang": "en", "allow": ["chat", "file_request", "silent", "refused"]}
                out.append({"id": f"f9-{n:03d}", "family": "f9_notset", "feature": "file_requests", "role": role,
                            "turns": [{"text": t.format(k=k)}], "expect": [exp]})
    return out


def run_case(env: QAEnv, case: dict, U: Universe, style_ctx: dict) -> dict:
    env.reset_cache()
    sender = env.new_sender(case["role"])
    turns, obs, findings, rec_turns = [], [], [], []
    ctx = {"turns": turns, "obs": obs}
    for i, spec in enumerate(case["turns"]):
        who = sender
        if spec.get("sender") == "other":
            who = env.new_sender(case["role"])
        q = spec.get("quote")
        quote_mid = None
        if q:
            kind, *rest = q.split(":")
            try:
                if kind == "bot":
                    t, idx = int(rest[0]), int(rest[1])
                    quote_mid = turns[t].bot_mids[idx]
                elif kind == "own":
                    quote_mid = turns[int(rest[0])].mid
            except (IndexError, ValueError):
                quote_mid = None
        t = env.say(who, case["role"], spec["text"], quote_mid=quote_mid, step=spec.get("step", 5.0))
        turns.append(t)
        ob = DT.observed(t)
        obs.append(ob)
        exp = case["expect"][i] if i < len(case["expect"]) else {"outcome": "any"}
        fnd = DT.check_turn(case, i, t, exp, ob, U, ctx)
        # style of every text and caption this turn sent
        sty = []
        for x in t.texts:
            if x == MODEL_REPLY:                      # the chat stub's own line is not the bot's text
                continue
            fam = DT.family(x)
            for rule, det in DT.style_findings(x, fam):
                sty.append({"rule": rule, "detail": det, "family": fam, "kind": "text"})
            for lab, ic in DT.label_icons(x):
                style_ctx["icons"][lab][ic] += 1
            style_ctx["families"][fam] += 1
        for f in t.files:
            for rule, det in DT.style_findings(f["caption"], "caption", is_caption=True):
                sty.append({"rule": rule, "detail": det, "family": "caption", "kind": "caption"})
            for lab, ic in DT.label_icons(f["caption"]):
                style_ctx["icons"][lab][ic] += 1
        for s in sty:
            s["example"] = DT.mask((t.texts + [f["caption"] for f in t.files])[0][:300]) if (t.texts or t.files) else ""
        findings.extend({**f, "turn": i} for f in fnd)
        rec_turns.append({"text": spec["text"], "quote": q, "route": ob["route"], "outcome": ob["outcome"],
                          "expect": exp.get("outcome"), "elapsed": round(t.elapsed_s, 3), "model_calls": t.model_calls,
                          "files": [f["name"] for f in t.files], "texts": t.texts, "captions":
                          [f["caption"] for f in t.files], "style": sty, "findings": [f["code"] for f in fnd]})
    return {"id": case["id"], "family": case["family"], "feature": case["feature"], "role": case["role"],
            "multi": len(case["turns"]) > 1, "pass": not [f for f in findings if f["code"] not in SOFT], "findings": findings, "turns": rec_turns}


def status_checks(env: QAEnv, cases: list[dict], U: Universe) -> list[dict]:
    """Status questions go to the model with dc_lookup (stubbed here). The DC service behind that tool is run directly
    as admin and its card is checked against MASTER LOGS (code, dates) and for the owner's style."""
    from zevbot.dc.service import DCService
    svc = DCService(env.pilot.cfg, clock=time.time, state_dir=env.pilot.state.path.parent)   # real now
    out = []
    for c in cases:
        if c["family"] != "status":
            continue
        text = c["turns"][0]["text"]
        t0 = time.perf_counter()
        try:
            res = svc.lookup(text, "admin", "qa-" + c["id"])
            err = None
        except Exception as e:                       # noqa: BLE001
            res, err = {}, f"{type(e).__name__}: {e}"
        el = time.perf_counter() - t0
        disp = str(res.get("display") or "")
        exp = c["expect"][0]
        fnd = []
        if err:
            fnd.append({"code": "exception", "sev": DT.CRITICAL, "detail": err[:160]})
        else:
            key = exp["ref"]
            if res.get("status") not in ("found", "multiple"):
                fnd.append({"code": "status_not_found", "sev": DT.HIGH,
                            "detail": f"{key} is in MASTER LOGS; dc_lookup said {res.get('status')}"})
            else:
                matches = res.get("matches") or []
                hit = [m for m in matches if DT.key_of_full(str(m.get("ref") or "")) == key]
                if res.get("status") == "found" and not hit:
                    fnd.append({"code": "status_wrong_ref", "sev": DT.CRITICAL,
                                "detail": f"asked {key}, answered {[m.get('ref') for m in matches][:2]}"})
                fnd += DT.fact_pieces([(disp, None)], U)
            if el > DT.SLOW_S:
                fnd.append({"code": "slow", "sev": DT.MEDIUM, "detail": f"{el:.1f}s"})
        if c["turns"][0]["text"] and DT.AR.search(text) and disp and not DT.AR.search(disp):
            fnd.append({"code": "arabic_in_english_out", "sev": DT.MEDIUM, "detail": "Arabic status question, English card"})
        sty = [{"rule": r, "detail": d, "family": "dc_status"} for r, d in DT.style_findings(disp, "dc_status")] if disp else []
        out.append({"id": "dc-" + c["id"], "family": "status_dc", "feature": "status", "role": "admin", "multi": False,
                    "pass": not fnd, "findings": [{**f, "turn": 0} for f in fnd],
                    "turns": [{"text": text, "outcome": res.get("status"), "texts": [disp], "files": [], "captions": [],
                               "style": sty, "findings": [f["code"] for f in fnd], "elapsed": round(el, 3)}]})
    return out


FAM_OF = {"status_dc": "dc_status", "dc_topic": "dc_topic", "dc_more": "dc_more", "dc_list": "dc_list", "share": "share"}


def restyle(results: list[dict]) -> list[tuple[str, str, str, str]]:
    """The style detector run again over every stored message (so a rule change needs no new run):
    [(message family, rule, detail, masked first lines)]."""
    out = []
    for r in results:
        for t in r["turns"]:
            for x in t.get("texts", []):
                if not x or x == MODEL_REPLY:
                    continue
                fam = FAM_OF.get(r["family"]) or ("sub_list" if t.get("route") == "submittals" else DT.family(x))
                for rule, det in DT.style_findings(x, fam):
                    out.append((fam, rule, det, DT.mask(x[:240])))
            for x in t.get("captions", []):
                for rule, det in DT.style_findings(x, "caption", is_caption=True):
                    out.append(("caption", rule, det, DT.mask(x[:240])))
    return out


def summarize(out: Path) -> dict:
    """Merge every results.*.jsonl under <out> into summary.json (pass rate per feature, finding codes, icon check)."""
    from bench.qa.report import load
    results = load(out)
    by_feat = defaultdict(lambda: [0, 0])
    by_code, icons = Counter(), defaultdict(Counter)
    style = Counter()
    for r in results:
        by_feat[r["feature"]][0] += 1
        by_feat[r["feature"]][1] += 1 if r["pass"] else 0
        for f in r["findings"]:
            by_code[(f["sev"], f["code"])] += 1
        for t in r["turns"]:
            for x in t.get("texts", []) + t.get("captions", []):
                for lab, ic in DT.label_icons(x):
                    icons[lab][ic] += 1
    ex = {}
    for fam, rule, det, example in restyle(results):
        style[(fam, rule)] += 1
        ex.setdefault((fam, rule), []).append((det, example))
    (out / "style_examples.json").write_text(json.dumps({f"{f}|{r}": v[:3] for (f, r), v in ex.items()},
                                                        ensure_ascii=False, indent=1), encoding="utf8")
    summary = {"cases": len(results), "pass": sum(1 for r in results if r["pass"]),
               "messages": sum(len(r["turns"]) for r in results),
               "single": sum(1 for r in results if not r["multi"]), "multi": sum(1 for r in results if r["multi"]),
               "feature": {k: {"cases": v[0], "pass": v[1], "rate": round(100 * v[1] / v[0], 1)} for k, v in sorted(by_feat.items())},
               "codes": {f"{s}:{c}": n for (s, c), n in sorted(by_code.items())},
               "style": {f"{f}|{r}": n for (f, r), n in sorted(style.items(), key=lambda x: -x[1])},
               "icon_inconsistency": DT.icon_consistency(icons)}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf8")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--only", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="bench/qa/out")
    ap.add_argument("--state", default=str(STATE))
    ap.add_argument("--shard", default="0/1", help="k/n: this process runs the cases whose index mod n is k")
    ap.add_argument("--data", default="bench/qa/out/data")
    ap.add_argument("--extra-only", action="store_true", help="only the F9 cases and the direct DC checks (results.x.jsonl)")
    ap.add_argument("--merge", action="store_true", help="only merge results.*.jsonl into summary.json")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if a.merge:
        s = summarize(out)
        print(json.dumps({k: s[k] for k in ("cases", "pass", "messages", "single", "multi")}))
        for k, v in s["feature"].items():
            print(f"  {k:18} {v['pass']:5}/{v['cases']:<5} {v['rate']}%")
        for k, v in sorted(s["codes"].items(), key=lambda x: -x[1])[:50]:
            print(f"  {v:6} {k}")
        return 0
    k, n_sh = (int(x) for x in a.shard.split("/"))
    data = prepare_real(Path(a.state), MASTER, Path(a.data))
    if not (data / "MASTER LOGS.xlsx").is_file() and MASTER.is_file():
        import shutil
        shutil.copyfile(MASTER, data / "MASTER LOGS.xlsx")
    U = Universe.load(data / "gmail_index.sqlite", data / "tx_src" / "index.sqlite")
    allcases = build(U, a.scale, a.seed) + leak_probes(U) + f9_cases(U)
    if a.only:
        keep = set(a.only.split(","))
        allcases = [c for c in allcases if c["family"] in keep]
    if a.limit:
        allcases = allcases[: a.limit]
    if a.extra_only:
        allcases = f9_cases(U)
        k, n_sh = 0, 1
    cases = [c for i, c in enumerate(allcases) if i % n_sh == k]
    n_single = sum(1 for c in cases if len(c["turns"]) == 1)
    print(f"shard {k}/{n_sh}: cases {len(cases)} (single {n_single}, multi-turn {len(cases) - n_single}), "
          f"messages {sum(len(c['turns']) for c in cases)}", flush=True)
    env = QAEnv(data, senders_per_role=len(cases) + 50 + (300 if a.extra_only else 0), gmail_fetch=True, od_patience_s=60.0)
    style_ctx = {"icons": defaultdict(Counter), "families": Counter()}
    t0 = time.time()
    with open(out / (f"results.x.jsonl" if a.extra_only else f"results.{k}.jsonl"), "w", encoding="utf8") as fh:
        for n, c in enumerate(cases, 1):
            try:
                r = run_case(env, c, U, style_ctx)
            except Exception as e:                   # noqa: BLE001  a harness crash is reported, never hidden
                import traceback
                r = {"id": c["id"], "family": c["family"], "feature": c["feature"], "role": c["role"], "multi": False,
                     "pass": False, "findings": [{"code": "harness_crash", "sev": "HARNESS", "turn": 0,
                                                  "detail": "".join(traceback.format_exc(limit=4))[-300:]}], "turns": []}
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            if n % 100 == 0:
                print(f"  shard {k}: {n}/{len(cases)} {time.time() - t0:.0f}s", flush=True)
        if a.extra_only:
            from bench.qa import extra as EX
            status_cases = [c for c in build(U, a.scale, a.seed) if c["family"] == "status"]
            for r in (status_checks(env, status_cases, U) + EX.dc_topic_and_more(env, U) + EX.dc_lists(env, U)
                      + EX.corrections()
                      + EX.races(data, U) + EX.share_cases(data, U)):
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            from bench.qa import chat_acts as CA                  # the chat path: topic + kind, retype, actions, yes
            for r in CA.chat_acts(env, U):
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            from bench.qa import chat_pick as CP                  # a choice offered in free text is a numbered pick
            for r in CP.chat_pick(env, U):
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            from bench.qa import file_watch as FWT                # "inform me when the comment sheet comes": the file watcher
            for r in FWT.file_watch(env, U) + FWT.swipe(env, U) + FWT.not_taken(env, U):
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    refused = list(env.bridge.refused)
    env.close()
    print(f"shard {k} done in {time.time() - t0:.0f}s; bridge calls refused: {refused}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
