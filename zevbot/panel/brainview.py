"""Live data for the panel's Brain tab. Read-only, local only, counts and metadata only.

Sources: Ollama's local API (GET /api/ps), nvidia-smi (fixed arguments, 2 s timeout), the call log written by
zevbot.brain.local (zevbot/brain/events.py), and two small JSON files the vault / training jobs write. Every file
read is confined to the brain folder. No prompt, message text, number or name ever passes through here.
"""
from __future__ import annotations

import json
import math
import subprocess
import time
import urllib.request
from pathlib import Path

from zevbot.brain import events

OLLAMA_PS = "http://127.0.0.1:11434/api/ps"
GPU_CMD = ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"]
CACHE_S = 2.0
FEED = 40
WINDOW = 200                    # rolling counters cover the newest 200 real calls
MAX_JSON = 256 * 1024
MAX_POINTS = 500
FOREVER_S = 365 * 86400


def _safe_json(brain_dir: Path, rel: str):
    """Parsed JSON object from <brain dir>/<rel>, or None. Refuses anything that resolves outside the brain folder."""
    try:
        base = Path(brain_dir).resolve()
        p = (base / rel).resolve()
        p.relative_to(base)
        if p.stat().st_size > MAX_JSON:
            return None
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _num(v, default=None):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else default


def _str(v, n=60):
    return v[:n] if isinstance(v, str) else None


def percentile(vals: list[float], q: float) -> int | None:
    """Nearest-rank percentile (q in 0..1); None for an empty list."""
    if not vals:
        return None
    s = sorted(vals)
    return int(s[max(0, math.ceil(len(s) * q) - 1)])


def counters(evs: list[dict]) -> dict:
    calls = [e for e in evs if e["site"] != "warmup"][-WINDOW:]
    ms = [e["ms"] for e in calls if e["outcome"] in ("answered", "bad_json", "timed_out")]
    n = len(calls)
    return {"calls": n, "avg_ms": int(sum(ms) / len(ms)) if ms else None, "p95_ms": percentile(ms, 0.95),
            "fallback_rate": round(sum(1 for e in calls if e["fallback"]) / n, 3) if n else None,
            "answered": sum(1 for e in calls if e["outcome"] == "answered")}


class BrainView:
    def __init__(self, brain_dir, cfg_loader, clock=time.time, http_get=None, runner=None):
        self.dir = Path(brain_dir)
        self.cfg_loader = cfg_loader
        self.clock = clock
        self.http_get = http_get or self._get
        self.runner = runner or self._run
        self._cache: dict[str, tuple[float, object]] = {}

    @staticmethod
    def _get(url: str, timeout: float) -> dict:
        with urllib.request.urlopen(url, timeout=timeout) as r:        # fixed loopback URL only
            return json.loads(r.read(MAX_JSON))

    @staticmethod
    def _run(cmd: list[str], timeout: float) -> str:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True).stdout

    def _cached(self, key: str, fn):
        now = self.clock()
        hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
        val = fn()
        self._cache[key] = (now, val)
        return val

    # ---------- pieces ----------
    def gpu(self) -> dict | None:
        def go():
            try:
                row = self.runner(GPU_CMD, 2.0).strip().splitlines()[0].split(",")
                used, total, util = (float(x) for x in row[:3])
            except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                return None
            return {"used_mb": int(used), "total_mb": int(total), "util_pct": int(util)}
        return self._cached("gpu", go)

    def ollama(self) -> dict:
        def go():
            try:
                d = self.http_get(OLLAMA_PS, 1.5)
            except Exception:
                return {"reachable": False, "models": []}
            out = []
            for m in (d.get("models") or [])[:4] if isinstance(d, dict) else []:
                size, vram = _num(m.get("size"), 0), _num(m.get("size_vram"), 0)
                out.append({"name": _str(m.get("name")) or "?", "size_mb": int(size / 1048576),
                            "gpu_pct": round(100 * vram / size) if size else None,
                            "expires_at": _str(m.get("expires_at"), 40)})
            return {"reachable": True, "models": out}
        res = self._cached("ollama", go)
        now = self.clock()       # kept-alive: seconds until unload, or None when it stays loaded for good
        return {"reachable": res["reachable"],
                "models": [{**{k: v for k, v in m.items() if k != "expires_at"},
                            "unload_in_s": self._until(m.get("expires_at"), now)} for m in res["models"]]}

    @staticmethod
    def _until(iso, now):
        if not iso:
            return None
        from datetime import datetime
        try:
            t = datetime.fromisoformat(iso.replace("Z", "+00:00")[:32]).timestamp()
        except ValueError:
            return None
        left = t - now
        return None if left > FOREVER_S else max(0, int(left))

    def config(self, evs: list[dict]) -> dict:
        try:
            v = (self.cfg_loader() or {}).get("local_brain")
        except Exception:
            v = None
        v = v if isinstance(v, dict) else {}
        warm = [e for e in evs if e["site"] == "warmup"]
        last = warm[-1] if warm else None
        cool = [e for e in evs if e["outcome"] in ("timed_out", "unreachable")]
        return {"enabled": v.get("enabled") is True, "model": _str(v.get("model")),
                "timeout_s": _num(v.get("timeout_s")), "cooldown_s": _num(v.get("cooldown_s")),
                "last_event": ({"text": "ready" if last["outcome"] == "ready" else "unreachable", "ts": last["ts"]}
                               if last else None),
                "last_failure_ts": cool[-1]["ts"] if cool else None}

    def vault(self) -> dict:
        d = _safe_json(self.dir, "vault/_stats.json")
        if d is None:
            return {"built": False}
        by = d.get("notes_by_type") if isinstance(d.get("notes_by_type"), dict) else {}
        src = d.get("sources")
        bench = d.get("bench") if isinstance(d.get("bench"), dict) else {}
        return {"built": True, "built_at": _str(d.get("built_at"), 40), "notes_total": _num(d.get("notes_total")),
                "notes_by_type": {str(k)[:30]: _num(v) for k, v in list(by.items())[:20] if _num(v) is not None},
                "sources": ({str(k)[:30]: _num(v) for k, v in list(src.items())[:20] if _num(v) is not None}
                            if isinstance(src, dict) else _num(src)),
                "recall_at_3": _num(bench.get("recall_at_3"))}

    def training(self) -> dict:
        d = _safe_json(self.dir, "training/status.json")
        if d is None:
            return {"started": False}
        pts = d.get("loss") if isinstance(d.get("loss"), list) else []
        loss = [float(_num(p)) for p in pts[-MAX_POINTS:] if _num(p) is not None]
        return {"started": True, "phase": _str(d.get("phase")), "step": _num(d.get("step")),
                "total_steps": _num(d.get("total_steps")), "loss": loss, "eval_score": _num(d.get("eval_score"))}

    # ---------- whole tab ----------
    def snapshot(self) -> dict:
        evs = events.read(self.dir / events.FILE)
        shown = [e for e in evs if e["site"] != "warmup"][-FEED:]
        return {"now": self.clock(), "ollama": self.ollama(), "config": self.config(evs), "gpu": self.gpu(),
                "events": shown[::-1], "spark": [e["ms"] for e in shown if e["outcome"] != "cooldown"],
                "counters": counters(evs), "vault": self.vault(), "training": self.training()}


def brain_summary(brain_dir=None, now: float | None = None) -> dict:
    """Counts only, for the coordinator to push to Mission Control. No text, names or numbers.

    {calls_today, fallback_rate, p95_ms, vault_notes, recall_at_3, training}
    """
    if brain_dir is None:
        from zevbot.brain.paths import brain_dir as bd
        brain_dir = bd()
    now = time.time() if now is None else now
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    evs = events.read(Path(brain_dir) / events.FILE)
    today = [e for e in evs if e["site"] != "warmup" and e["ts"] >= midnight]
    ms = [e["ms"] for e in today if e["outcome"] in ("answered", "bad_json", "timed_out")]
    view = BrainView(brain_dir, lambda: {}, clock=lambda: now)
    v, t = view.vault(), view.training()
    return {"calls_today": len(today),
            "fallback_rate": round(sum(1 for e in today if e["fallback"]) / len(today), 3) if today else None,
            "p95_ms": percentile(ms, 0.95), "vault_notes": v.get("notes_total") if v["built"] else None,
            "recall_at_3": v.get("recall_at_3") if v["built"] else None,
            "training": (t.get("phase") or "running") if t["started"] else "not started"}


if __name__ == "__main__":
    print(json.dumps(brain_summary()))
