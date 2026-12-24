"""One counts-only line per bench run for bench_history.jsonl (outside Git), so growth survives the deleted reports."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path


def _rate(rows: list[dict]) -> float | None:
    return round(sum(1 for r in rows if r.get("ok")) / len(rows), 4) if rows else None


def summary_line(s: dict, out: dict, tag: str = "", subset: bool = False) -> dict:
    """Scores and counts from a bench summary `s` and its result `out`; no case text, ids of cases, or answers."""
    intent, dc = s.get("intent") or {}, s.get("dc") or {}
    per = intent.get("per_class") or {}
    cases = {c.get("id"): c for c in out.get("resolved") or []}
    rows = out.get("dc_rows") or []

    def group(pred):
        return [r for r in rows if pred(cases.get(r.get("id")) or {})]
    groups = {
        "dc_en": group(lambda c: c.get("lang") in ("en", None, "none") and "arabic" not in (c.get("tags") or [])),
        "dc_ar": group(lambda c: c.get("lang") == "ar" or "arabic" in (c.get("tags") or [])),
        "dc_number": group(lambda c: "number" in (c.get("tags") or [])),
    }
    return {
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "tag": tag or "",
        "subset": bool(subset),     # a --cases or held-out run: kept, but not the bot's health
        "router": (s.get("meta") or {}).get("router"),
        "cases_run": (s.get("meta") or {}).get("cases_run"),
        "intent_accuracy": intent.get("accuracy"),
        "route_accuracy": intent.get("route_accuracy"),
        "dc_n": dc.get("n"),
        "dc_correct": dc.get("correct_rate"),
        "claims": dc.get("claims"),
        "hallucinated": dc.get("hallucinated"),
        "hallucination_rate": dc.get("hallucination_rate"),
        "f1": {k: (per.get(k) or {}).get("f1") for k in ("GATEPASS", "DC_LOOKUP", "APPROVAL_COMMAND", "CHAT")},
        "groups": {k: {"n": len(v), "rate": _rate(v)} for k, v in groups.items()},
    }


def append(line: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
