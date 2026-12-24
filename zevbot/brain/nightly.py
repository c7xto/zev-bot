"""Nightly brain check, the logic: one counts-only line per night, the 7-night median, the regression test and the
one owner notice. Nothing here runs a bench or touches the network; scripts/brain_nightly.py runs the steps.

A night line (nightly_history.jsonl, outside Git, counts and rates only):
  {"at", "day", "ok", "steps": {name: "ok" | "failed" | "timeout" | "skipped"}, "recall3", "route_accuracy",
   "lessons_precision", "hallucinated", "claims", "vault_notes", "seconds", "regression": [...], "notified": bool}
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime
from pathlib import Path

from zevbot import names

TASK_NAME = names.PRODUCT.replace(" ", "") + "-Nightly"      # ZevBot-Nightly (scripts/install_brain_nightly.ps1)
HISTORY_NAME = "nightly_history.jsonl"
KEEP = 400
WINDOW = 7
LONG_WINDOW = 30             # nights looked back for a slow slide
MIN_NIGHTS_FOR_NOTICE = 3    # fewer nights of history: the page only, no notice
DEFAULT_DROP = 0.03          # an absolute drop (3 points) below the 7-night median counts as a regression
METRICS = (("recall3", "Recall@3"), ("route_accuracy", "Route accuracy"), ("lessons_precision", "Lessons precision"))
STEPS = ("vault", "recall", "router", "lessons", "fileindex", "snapshot")


def settings(cfg: dict) -> dict:
    n = ((cfg.get("brain") or {}).get("nightly") or {})
    n = n if isinstance(n, dict) else {}
    try:
        drop = float(n.get("drop", DEFAULT_DROP))
    except (TypeError, ValueError):
        drop = DEFAULT_DROP
    return {"notify": n.get("notify") is True, "drop": min(max(drop, 0.0), 1.0)}


def read(path: Path, limit: int = KEEP) -> list[dict]:
    out = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except (OSError, ValueError):
        return out
    for ln in lines:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("day"), str):
            out.append(d)
    return out


def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def baseline(history: list[dict], day: str, window: int = WINDOW) -> dict:
    """Median of each metric over the last `window` nights before `day` (one line per day, the newest wins)."""
    by_day = {}
    for h in history:
        if h.get("day") and h["day"] < day:
            by_day[h["day"]] = h
    last = [by_day[d] for d in sorted(by_day)[-window:]]
    out = {"nights": len(last)}
    for key, _ in METRICS:
        vals = [v for v in (_num(h.get(key)) for h in last) if v is not None]
        out[key] = round(statistics.median(vals), 4) if vals else None
    hv = [v for v in (_num(h.get("hallucinated")) for h in last) if v is not None]
    out["hallucinated"] = statistics.median(hv) if hv else None
    out["hallucinated_last"] = _num(last[-1].get("hallucinated")) if last else None
    for key, _ in METRICS:       # the long view: a slide of small steps drags the 7-night median down with it
        vals = [v for v in (_num(by_day[d].get(key)) for d in sorted(by_day)[-LONG_WINDOW:]) if v is not None]
        out[key + "_high"] = statistics.median(sorted(vals)[-3:]) if len(vals) >= 3 else None
        out[key + "_low"] = min(vals[-WINDOW:]) if vals else None
    return out


def regressions(tonight: dict, base: dict, drop: float = DEFAULT_DROP) -> list[dict]:
    """[{"metric", "now", "usual"}] for every drop beyond `drop`, and {"metric": "hallucinated"} above 0."""
    found = []
    for key, _ in METRICS:
        now, usual = _num(tonight.get(key)), base.get(key)
        if now is not None and usual is not None and usual - now > drop + 1e-9:
            found.append({"metric": key, "now": now, "usual": usual})
            continue
        high, low = base.get(key + "_high"), base.get(key + "_low")
        # twice the drop under the best nights of the month, and only when none of the last 7 nights was that low yet
        if now is not None and high is not None and high - now > 2 * drop + 1e-9 and high - low <= 2 * drop + 1e-9:
            found.append({"metric": key, "now": now, "usual": high})
    h = _num(tonight.get("hallucinated"))
    if h is not None and h > 0:
        med, prev = base.get("hallucinated"), base.get("hallucinated_last")
        if not base.get("nights"):                      # the first night: against 0
            found.append({"metric": "hallucinated", "now": h, "usual": 0})
        elif (med is None or h > med) and (prev is None or h > prev):    # above the median AND above last night
            found.append({"metric": "hallucinated", "now": h, "usual": med or 0})
    return found


def _pct(x) -> str:
    return f"{x * 100:.0f}%"


def notice_text(found: list[dict]) -> str:
    labels = dict(METRICS)
    lines = ["**Brain check: drop found**"]
    for r in found[:3]:
        if r["metric"] == "hallucinated":
            lines.append(f"Made-up claims in the offline bench: {int(r['now'])}")
        else:
            lines.append(f"{labels[r['metric']]}: {_pct(r['now'])} (usual {_pct(r['usual'])})")
    lines.append("Details are on the brain page.")
    return "\n".join(lines[:4])


def notice_key(day: str) -> str:
    return f"notice:brain-nightly:{day}"


def already_notified(history: list[dict], day: str) -> bool:
    return any(h.get("day") == day and h.get("notified") for h in history)


def record(path: Path, line: dict) -> None:
    """Append one night; a second run on the same day replaces that day's line. The last KEEP lines are kept."""
    path = Path(path)
    rows = [h for h in read(path) if h.get("day") != line["day"]] + [line]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(h, ensure_ascii=False) + "\n" for h in rows[-KEEP:]), encoding="utf-8")
    tmp.replace(path)


def build_line(results: dict, steps: dict, now: datetime, seconds: float) -> dict:
    """The counts-only night line from the step results (each a small dict of numbers)."""
    g = lambda step, key: _num((results.get(step) or {}).get(key))  # noqa: E731
    return {"at": now.isoformat(timespec="seconds"), "day": now.strftime("%Y-%m-%d"),
            "ok": all(v in ("ok", "skipped") for v in steps.values()), "steps": steps,
            "recall3": g("recall", "recall3"), "recall_questions": g("recall", "questions"),
            "route_accuracy": g("router", "route_accuracy"), "intent_accuracy": g("router", "intent_accuracy"),
            "dc_correct": g("router", "dc_correct"), "claims": g("router", "claims"),
            "hallucinated": g("router", "hallucinated"),
            "lessons_precision": g("lessons", "precision"), "lessons_recall": g("lessons", "recall_rules_only"),
            "lessons_false": g("lessons", "false_captures"),
            "fileindex_files_per_s": g("fileindex", "files_per_s"),
            "vault_notes": g("vault", "total"), "vault_written": g("vault", "written"),
            "seconds": round(seconds, 1), "regression": [], "notified": False}


def send_notice(cfg: dict, text: str, key: str, sender=None, now: float | None = None) -> tuple[str, str]:
    """One owner notice through the same Outbox the watchdog uses (gates, pacing, daily cap). `sender` is injected in
    tests: an object with send(text, key, now) -> (status, reason) and close(). Never raises."""
    import time
    now = time.time() if now is None else now
    own = sender is None
    try:
        if own:
            from zevbot import watchdog
            from zevbot.config import SESSIONS
            s = watchdog.settings(cfg)
            sender = watchdog.OutboxSender(cfg, s, lambda m: None, SESSIONS / "pilot_state.db")
            if not sender.cap_free(now):                # keep the last slot of the day for the pilot's own notice
                return "refused", "cap_reserved"
        return sender.send(text, key, now)
    except Exception as e:
        return "error", type(e).__name__
    finally:
        if own and sender is not None:
            try:
                sender.close()
            except Exception:
                pass
