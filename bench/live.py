"""Live benchmark: real `claude -p` through zevbot.responder.Responder (owner's Max subscription, never a paid API).

Safety:
  * the Responder's own guards stay on: subscription login check (authMethod claude.ai / firstParty), the
    PAID_LATCH that stops everything once any API-key source shows up, masked replies;
  * the bench sender has role "dc" (DC tools only: no gate pass, no files, no approvals), profiles are off
    (no teaching), history goes to the bench state folder, never to .sessions of real senders;
  * a cap on cases (--live-max, default 25), on parallel calls (--live-workers, default 2) and on the start
    rate (--live-interval seconds between starts, default 5);
  * answers are cached by (message, follow-up, code version) so a re-run costs nothing;
  * replies hold real data: they are written only under the state folder outside the repo; the committed
    report gets aggregates only.

Which cases: text-only CHAT cases and real-data DC cases (the live lookup server reads the real MASTER LOGS
via this checkout's config.local.json). Gate pass / approval cases need photos or the approvals engine and are
scored offline only.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from bench import scoring
from bench.textutil import mask

REPO = Path(__file__).resolve().parents[1]
BENCH_JID_BASE = 900000


def code_version() -> str:
    h = hashlib.sha256()
    for p in sorted([REPO / "zevbot" / "responder.py", REPO / "zevbot" / "lookup_server.py",
                     *(REPO / "zevbot" / "dc").glob("*.py")]):
        try:
            h.update(p.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:12]


def pick_cases(cases: list[dict], max_cases: int) -> list[dict]:
    dc = [c for c in cases if c.get("truth") == "real" and not c.get("attachments")]
    chat = [c for c in cases if c["intent"] == "CHAT" and not c.get("attachments") and c["text"].strip()]
    hard_first = lambda xs: sorted(xs, key=lambda c: ("hard" not in c.get("tags", []), c["id"]))  # noqa: E731
    dc, chat = hard_first(dc), hard_first(chat)
    out = []
    while len(out) < max_cases and (dc or chat):
        if dc:
            out.append(dc.pop(0))
        if chat and len(out) < max_cases:
            out.append(chat.pop(0))
    return out


class Cache:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, dict] = {}
        self._lock = threading.Lock()
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                d = json.loads(line)
                self.data[d["k"]] = d
        except (OSError, ValueError):
            pass

    @staticmethod
    def key(case: dict, version: str) -> str:
        dc = (case.get("expect") or {}).get("dc") or {}
        raw = json.dumps([case["text"], dc.get("followup_of"), version], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, k: str) -> dict | None:
        return self.data.get(k)

    def put(self, k: str, rec: dict) -> None:
        with self._lock:
            self.data[k] = {"k": k, **rec}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(self.data[k], ensure_ascii=False) + "\n")


def make_responder(cfg: dict, state: Path, jids: list[str]):
    from zevbot.config import merge
    from zevbot.responder import History, Responder
    live_cfg = {k: v for k, v in cfg.items() if k not in ("profiles",)}
    live_cfg.update({"roles": {j: "dc" for j in jids}, "allowed_senders": jids, "default_role": "viewer"})
    live_cfg = merge(live_cfg)
    return Responder(live_cfg, history=History(state / "history", turns=4), mcp_config=state / "mcp-bench.json")


class BenchSendRefused(RuntimeError):
    pass


class no_whatsapp_sends:
    """The live benchmark talks to the model only: while it runs, every bridge send raises (nothing can reach
    WhatsApp, whatever a responder or tool tries)."""

    def __enter__(self):
        from zevbot import bridge
        self._saved = (bridge.BridgeClient.send_text, bridge.BridgeClient.send_media)

        def refuse(*a, **k):
            raise BenchSendRefused("the live benchmark never sends over WhatsApp")
        bridge.BridgeClient.send_text = refuse
        bridge.BridgeClient.send_media = refuse
        return self

    def __exit__(self, *exc):
        from zevbot import bridge
        bridge.BridgeClient.send_text, bridge.BridgeClient.send_media = self._saved
        return False


def route_live(cfg: dict, resolved: list[dict], intent_rows: list[dict], state: Path, llm=None,
               interval_s: float = 2.0, max_calls: int = 60) -> dict:
    """The router's model step for real: every case the code rules leave to the model (offline method 'ask') is
    classified by the router's one cheap `claude -p` JSON call (zevbot.llm.JsonCall: haiku, tool-less, subscription
    only, PAID_LATCH respected), at most max_calls fresh calls, one start per interval_s, cached under the state
    folder. A low-confidence or failed call is the router's question ('Gate pass or submittal?') = CHAT, as offline.
    -> {'public': aggregates over ALL cases (rule-decided offline rows + live model rows), 'rows': [...]}"""
    from zevbot import router as RT
    from zevbot.llm import JsonCall
    from zevbot.responder import PAID_LATCH
    state = Path(state)
    llm = llm or JsonCall(cfg)
    router = RT.Router({}, classify=llm, learned={"version": 0})
    ver = hashlib.sha256(Path(RT.__file__).read_bytes()).hexdigest()[:12]
    cache = Cache(state / "live_router_cache.jsonl")
    by_id = {c["id"]: c for c in resolved}
    rows, fresh_ms, calls, statuses = [], [], 0, {"cached": 0, "fresh": 0, "failed": 0, "not_run": 0}
    for r in intent_rows:
        row = dict(r)
        if str(r["method"]).split(":", 1)[0] != "ask" or r["id"] not in by_id:      # 'ask' or 'ask:<rule>'
            rows.append(row)
            continue
        c = by_id[r["id"]]
        k = hashlib.sha256(json.dumps(["router", c["text"], c.get("context"), ver], ensure_ascii=False)
                           .encode("utf-8")).hexdigest()
        hit = cache.get(k)
        if hit is None and (calls >= max_calls or PAID_LATCH.is_set()):
            statuses["not_run"] += 1
            row["method"] = "live:not_run"
            rows.append(row)
            continue
        if hit is None:
            if calls:
                time.sleep(interval_s)
            calls += 1
            t0 = time.perf_counter()
            with no_whatsapp_sends():
                res = router.classify_message(c["text"], c.get("attachments") or [], c.get("context") or {})
            fresh_ms.append((time.perf_counter() - t0) * 1000)
            if res.get("rule") == "classify_failed":
                statuses["failed"] += 1
            else:
                statuses["fresh"] += 1
                cache.put(k, {"intent": res["intent"], "confidence": res["confidence"], "method": res["method"],
                              "rule": res.get("rule", "")})
        else:
            statuses["cached"] += 1
            res = hit
        row.update(predicted=res["intent"], confidence=res["confidence"], method=f"live:{res['method']}")
        rows.append(row)
    sc = scoring.intent_scores(rows)
    model_rows = [x for x in rows if str(x["method"]).startswith("live:") and x["method"] != "live:not_run"]
    pub = {"cases": len(rows), "model_cases": len(model_rows), "calls": statuses,
           "accuracy": sc["accuracy"], "macro_f1": sc.get("macro_f1"),
           "per_class": {k: {m: v[m] for m in ("support", "precision", "recall")} for k, v in sc["per_class"].items()},
           "model_accuracy": (sum(1 for x in model_rows if x["expected"] == x["predicted"]) / len(model_rows))
           if model_rows else None,
           "latency": scoring.latency(fresh_ms)}
    return {"public": pub, "rows": rows}


def markdown_router(rsum: dict) -> str:
    p = rsum["public"]
    pct = lambda v: "-" if v is None else f"{100 * v:.1f}%"  # noqa: E731
    lines = ["## Live router (rules + the real cheap classification call)", "",
             f"Intent accuracy **{pct(p['accuracy'])}** (n={p['cases']}) · cases left to the model: "
             f"{p['model_cases']} (right {pct(p['model_accuracy'])}) · calls {p['calls']} · classification latency "
             f"p50 {p['latency']['p50_ms']} ms · p95 {p['latency']['p95_ms']} ms", "",
             "| Class | Support | Precision | Recall |", "|---|---|---|---|"]
    for k, v in p["per_class"].items():
        lines.append(f"| {k} | {v['support']} | {pct(v['precision'])} | {pct(v['recall'])} |")
    miss = [r for r in rsum["rows"] if r["expected"] != r["predicted"]]
    if miss:
        lines += ["", "Misses (case ids): " + ", ".join(f"{r['id']} {r['expected']}->{r['predicted']}" for r in miss)]
    return "\n".join(lines) + "\n"


def run(cfg: dict, cases: list[dict], offline_summary: dict, state: Path, max_cases: int = 25, workers: int = 2,
        interval_s: float = 5.0, truth=None, responder=None) -> dict:
    """Returns {'public': aggregates, 'rows': per-case rows with replies (state folder only)}."""
    from zevbot.responder import PAID_LATCH
    state = Path(state)
    if responder is None and not (REPO / "config.local.json").exists():
        msg = ("live mode needs config.local.json in this checkout (the lookup server reads MASTER LOGS through "
               "it); run from the main checkout")
        return {"public": {"skipped": msg}, "rows": []}
    chosen = pick_cases(cases, max_cases)
    jids = [f"000000{BENCH_JID_BASE + i:06d}@s.whatsapp.net" for i in range(len(chosen))]
    resp = responder or make_responder(cfg, state, jids)
    version = code_version()
    cache = Cache(state / "live_cache.jsonl")
    start_lock = threading.Lock()
    last_start = [0.0]

    def one(i_case):
        i, c = i_case
        k = Cache.key(c, version)
        hit = cache.get(k)
        if hit:
            return c, {**hit, "cached": True}
        if PAID_LATCH.is_set():
            return c, {"status": "paid_latched", "reply": None, "ms": None, "cached": False}
        with start_lock:   # rate cap: at most one start per interval
            wait = last_start[0] + interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            last_start[0] = time.monotonic()
        jid = jids[i]
        dc = (c.get("expect") or {}).get("dc") or {}
        if dc.get("followup_of"):
            resp.answer(jid, dc["followup_of"])
        t0 = time.perf_counter()
        a = resp.answer(jid, c["text"])
        ms = (time.perf_counter() - t0) * 1000
        rec = {"status": a.status, "reply": a.reply, "ms": ms}
        if a.status == "ok":
            cache.put(k, rec)
        return c, {**rec, "cached": False}

    with no_whatsapp_sends(), ThreadPoolExecutor(max_workers=max(1, min(workers, 4))) as ex:
        results = list(ex.map(one, enumerate(chosen)))

    rows = []
    for c, r in results:
        reply = r.get("reply") or ""
        row = {"id": c["id"], "intent": c["intent"], "lang": c["lang"], "status": r["status"], "ms": r.get("ms"),
               "cached": r.get("cached"), "reply": reply,
               "behavior_expected": (c.get("expect") or {}).get("behavior"), "behavior": scoring.behavior_of(reply)}
        row["behavior_ok"] = scoring.behavior_ok(row["behavior_expected"], row["behavior"]) if reply else False
        row["language_ok"] = scoring.language_ok(c["lang"], reply)
        if (c.get("expect") or {}).get("dc") and truth is not None:
            sc = scoring.dc_check(c, None, reply, truth)
            row.update(dc_ok=sc["ok"], claims=sc["claims"]["total"], hallucinated=sc["claims"]["hallucinated"])
        rows.append(row)
    ok = [r for r in rows if r["status"] == "ok"]
    dcr = [r for r in ok if "dc_ok" in r]
    claims = sum(r.get("claims", 0) for r in dcr)
    hall = sum(r.get("hallucinated", 0) for r in dcr)
    lang = [r["language_ok"] for r in ok if r["language_ok"] is not None]
    fresh_ms = [r["ms"] for r in rows if r["ms"] and not r["cached"]]
    pub = {"cases": len(rows), "answered": len(ok), "cached": sum(1 for r in rows if r["cached"]),
           "statuses": {s: sum(1 for r in rows if r["status"] == s) for s in {r["status"] for r in rows}},
           "dc_correct_rate": (sum(r["dc_ok"] for r in dcr) / len(dcr)) if dcr else None,
           "hallucination_rate": (hall / claims) if claims else None, "claims": claims, "hallucinated": hall,
           "behavior_ok_rate": (sum(r["behavior_ok"] for r in ok) / len(ok)) if ok else None,
           "language_match_rate": (sum(lang) / len(lang)) if lang else None,
           "latency": scoring.latency(fresh_ms), "code_version": version}
    write_private(state, pub, rows)
    return {"public": pub, "rows": rows}


def write_private(state: Path, pub: dict, rows: list[dict]) -> Path:
    """Full live report with (masked) replies, under the state folder only."""
    out = state / "reports"
    out.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d-%H%M")
    p = out / f"live-{day}.md"
    L = [f"# Live bench {day} (PRIVATE: holds real data, never commit)", "", "```", json.dumps(pub, indent=1), "```",
         "", "| Case | Status | ms | Behaviour (exp/got) | Lang ok | DC ok | Halluc. | Reply (masked, 200 chars) |",
         "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        rep = mask(r["reply"] or "").replace("\n", " / ").replace("|", "\\|")[:200]
        L.append(f"| {r['id']} | {r['status']} | {r['ms'] and round(r['ms'])} | {r['behavior_expected']}/{r['behavior']} "
                 f"| {r['language_ok']} | {r.get('dc_ok', '-')} | {r.get('hallucinated', '-')} | {rep} |")
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    return p


def markdown_public(lsum: dict) -> str:
    p = lsum["public"]
    if "skipped" in p:
        return f"## Live (claude -p)\n\nSkipped: {p['skipped']}\n"
    pct = lambda v: "-" if v is None else f"{100 * v:.1f}%"  # noqa: E731
    lat = p["latency"]
    return ("## Live (claude -p, subscription)\n\n"
            f"Cases {p['cases']} (answered {p['answered']}, from cache {p['cached']}) · statuses {p['statuses']}\n"
            f"DC correct {pct(p['dc_correct_rate'])} · hallucination {pct(p['hallucination_rate'])} "
            f"({p['hallucinated']} of {p['claims']} claims) · behaviour right {pct(p['behavior_ok_rate'])} · "
            f"language match {pct(p['language_match_rate'])}\n"
            f"Latency (fresh calls) p50 {lat['p50_ms']} ms · p95 {lat['p95_ms']} ms\n"
            "Replies are in the private live report under the state folder.\n")
