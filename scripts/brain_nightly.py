"""Nightly brain check (no Claude calls, counts only). Replaces scripts/vault_nightly.py.

    python scripts/brain_nightly.py [--dry-run] [--config FILE] [--force] [--only STEP,...]

Steps, in order, each in its own child process with a time box: vault (incremental build), recall (recall@3 bench),
router (bench.run offline), lessons (capture bench), fileindex (synthetic, in a temp folder), snapshot (brain.json).
Then one counts-only line is appended to <state>/brain/nightly_history.jsonl, tonight is compared with the median
of the last 7 nights (zevbot/brain/nightly.py) and the brain page is redrawn. On a regression the owner gets ONE card,
only when brain.nightly.notify is true; otherwise it is only shown on the brain page.

It skips (exit 0, one log line) when a unit-test run or a release/stop/start script is running, or on battery.
It runs at below-normal priority. --dry-run runs the read-only steps against the live state and writes nothing
(no vault, no history, no page, no notice, no log file). Log: logs/brain_nightly.log.
Exit 0 = ran (or skipped), 1 = a step failed or timed out.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from zevbot import names  # noqa: E402
from zevbot.brain import nightly, paths  # noqa: E402

LOG = REPO / "logs" / "brain_nightly.log"
TIMEOUT_S = {"vault": 900, "recall": 180, "router": 900, "lessons": 120, "fileindex": 300, "snapshot": 180}
BELOW_NORMAL = 0x00004000
BUSY_PATTERNS = ("unittest", "pytest", "stop_all.ps1", "start_all.ps1", "release")


def log(msg: str, dry: bool = False) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    if dry:
        return
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            os.replace(LOG, LOG.with_suffix(".log.1"))
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- guards
def on_battery() -> bool:
    """True when the PC runs on battery (Windows). Unknown, or no battery -> False."""
    if os.name != "nt":
        return False

    class Status(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
    st = Status()
    try:
        return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st))) and st.ACLineStatus == 0
    except Exception:
        return False


def busy_reason(lines: list[str] | None = None) -> str | None:
    """The first busy pattern found in the 'pid|commandline' lines of running processes, else None."""
    lines = process_lines() if lines is None else lines
    me = str(os.getpid())
    for ln in lines:
        pid, _, cmd = ln.partition("|")
        low = cmd.lower()
        if pid.strip() == me or "brain_nightly" in low:
            continue
        for p in BUSY_PATTERNS:
            if p in low:
                return p
    return None


def process_lines() -> list[str]:
    """'pid|commandline' of python and powershell processes. Empty when unreadable (then nothing blocks)."""
    if os.name != "nt":
        return []
    cmd = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%' or Name like 'powershell%' or Name like 'pwsh%'\" "
           "| ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    try:
        p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                           text=True, timeout=30, encoding="utf-8", errors="replace")
        return [x for x in p.stdout.splitlines() if "|" in x]
    except (OSError, subprocess.SubprocessError):
        return []


def lower_priority() -> None:
    """Below normal for this process; the step children inherit it."""
    if os.name == "nt":
        try:
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), BELOW_NORMAL)
        except Exception:
            pass
    else:
        try:
            os.nice(10)
        except OSError:
            pass


# ---------------------------------------------------------------- steps (run in a child, print one JSON line)
def brain_dir(cfg: dict) -> Path:
    from zevbot.brain.snapshot import brain_dir_for
    return brain_dir_for(cfg)


def _vault_dir() -> Path:
    from zevbot.brain import vault
    return vault.default_vault_dir()


def step_vault(cfg: dict, dry: bool) -> dict:
    from zevbot.brain import vault
    s = vault.build(cfg, _vault_dir(), dry_run=dry)
    return {"total": s["total"], "written": s["written"], "unchanged": s["unchanged"], "removed": s["removed"]}


def step_recall(cfg: dict, dry: bool) -> dict:
    from zevbot.brain import recall, vault
    qf = names.private_path("bench", "brain", "vault_questions.json", cfg=cfg)
    if not qf.is_file():
        return {"skipped": 1}
    res = recall.run_bench(json.loads(qf.read_text(encoding="utf-8")), _vault_dir())
    if not dry:
        vault.record_bench(_vault_dir(), res)
    return {"recall3": res["recall@3"], "questions": res["questions"], "misses": len(res["misses"]),
            "median_ms": res["median_ms"]}


def step_router(cfg: dict, dry: bool) -> dict:
    from bench import run as R
    scratch = tempfile.mkdtemp(prefix="zevbot-nightly-")     # the bench copies MASTER LOGS into a temp folder: ours, removed below
    tempfile.tempdir = scratch
    try:
        s, out = R.offline(cfg, None, None, True, None, False, tag="nightly")
        return _router_counts(cfg, dry, s, out)
    finally:
        tempfile.tempdir = None
        shutil.rmtree(scratch, ignore_errors=True)


def _router_counts(cfg: dict, dry: bool, s: dict, out: dict) -> dict:
    i, dc = s.get("intent") or {}, s.get("dc") or {}
    if not dry:
        try:
            from zevbot.brain import benchline
            bd = brain_dir(cfg)
            if bd.parent.is_dir():
                benchline.append(benchline.summary_line(s, out, "nightly", False), bd / "bench_history.jsonl")
        except Exception:
            pass
    return {"route_accuracy": i.get("route_accuracy"), "intent_accuracy": i.get("accuracy"),
            "dc_correct": dc.get("correct_rate"), "claims": dc.get("claims"), "hallucinated": dc.get("hallucinated"),
            "cases": (s.get("meta") or {}).get("cases_run")}


def step_lessons(cfg: dict, dry: bool) -> dict:
    from bench import lessons_bench as LB
    r = LB.run()
    return {"precision": r["precision"], "recall_rules_only": r["recall_rules_only"], "cases": r["cases"],
            "false_captures": r["captured_non_corrections"]}


def step_fileindex(cfg: dict, dry: bool) -> dict:
    import contextlib
    import io
    from bench import fileindex_bench as FB
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = FB.main(["--dirs", "60", "--files", "1200", "--budget", "60", "--hash-mb", "8"])
    d = json.loads(buf.getvalue())["fileindex_bench"]
    return {"files_per_s": (d.get("crawl") or {}).get("files_per_s"), "files": (d.get("crawl") or {}).get("files"),
            "refs_per_s": (d.get("index_first") or {}).get("refs_per_s"), "rc": rc}


def step_snapshot(cfg: dict, dry: bool) -> dict:
    from zevbot.brain import snapshot
    bd = brain_dir(cfg)
    if dry or not bd.parent.is_dir():
        return {"skipped": 1}
    snap = snapshot.write(cfg, bd, page=False)      # the page is drawn once, after tonight's line is recorded
    return {"refs": (snap["knowledge"] or {}).get("refs"), "redacted": snap.get("redacted_strings")}


STEP_FUNCS = {"vault": step_vault, "recall": step_recall, "router": step_router, "lessons": step_lessons,
              "fileindex": step_fileindex, "snapshot": step_snapshot}


def child(step: str, config: str | None, dry: bool) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    cfg = paths.find_config(config)
    try:
        res = STEP_FUNCS[step](cfg, dry)
    except Exception as e:                                  # the type only: never text from the data
        print(json.dumps({"error": type(e).__name__}))
        return 1
    print(json.dumps(res))
    return 0


def run_step(step: str, config: str | None, dry: bool, timeout: float, runner=subprocess.run) -> tuple[str, dict]:
    cmd = [sys.executable, str(Path(__file__).resolve()), "--step", step] + (["--config", config] if config else []) \
        + (["--dry-run"] if dry else [])
    try:
        p = runner(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace",
                   cwd=str(REPO))
    except subprocess.TimeoutExpired:
        return "timeout", {}
    except OSError:
        return "failed", {}
    try:
        data = json.loads((p.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return "failed", {}
    if p.returncode != 0 or "error" in data:
        return "failed", {"error": str(data.get("error", ""))[:40]}
    return ("skipped" if data.get("skipped") else "ok"), data


def run(cfg: dict, config: str | None, dry: bool, only: list[str] | None = None, now: datetime | None = None,
        step_runner=run_step, bdir: Path | None = None, sender=None, render: bool = True) -> dict:
    """The night; returns the night line. `step_runner(step, config, dry, timeout)` and `sender` are injected in tests."""
    t0 = time.monotonic()
    now = now or datetime.now().astimezone()
    steps, results = {}, {}
    for st in nightly.STEPS:
        if only and st not in only:
            continue
        t1 = time.monotonic()
        status, data = step_runner(st, config, dry, TIMEOUT_S[st])
        steps[st], results[st] = status, data
        log(f"step {st}: {status} {json.dumps(data)} ({time.monotonic() - t1:.1f}s)", dry)
    line = nightly.build_line(results, steps, now, time.monotonic() - t0)
    bd = bdir or brain_dir(cfg)
    hist_path = bd / nightly.HISTORY_NAME
    hist = nightly.read(hist_path)
    opt = nightly.settings(cfg)
    base = nightly.baseline(hist, line["day"])
    line["regression"] = nightly.regressions(line, base, opt["drop"])
    line["baseline_nights"] = base["nights"]
    if line["regression"] and not dry and opt["notify"] and base["nights"] >= nightly.MIN_NIGHTS_FOR_NOTICE and not nightly.already_notified(hist, line["day"]):
        status, reason = nightly.send_notice(cfg, nightly.notice_text(line["regression"]),
                                             nightly.notice_key(line["day"]), sender)
        line["notified"] = status in ("sent", "queued")      # deferred = blocked
        log(f"notice: {status} {reason}")
    elif line["regression"]:
        log("regression recorded on the brain page only (" + ("dry run" if dry else "notify off, under 3 nights of history, or already sent") + ")", dry)
    if not dry and bd.parent.is_dir():
        bd.mkdir(exist_ok=True)
        nightly.record(hist_path, line)
        if render and (bd / "brain.json").exists():
            try:
                from scripts import brain_page
                brain_page.render(bd)
            except Exception as e:
                log(f"page: {type(e).__name__}")
    summary = {k: line[k] for k in ("ok", "recall3", "route_accuracy", "lessons_precision", "hallucinated", "seconds")}
    log("done " + json.dumps(summary | {"regressions": len(line["regression"])}), dry)
    return line


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--config")
    ap.add_argument("--force", action="store_true", help="ignore the battery and busy checks")
    ap.add_argument("--only", help="comma list of steps")
    ap.add_argument("--step", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.step:
        return child(a.step, a.config, a.dry_run)
    lower_priority()
    if not a.force:
        if on_battery():
            log("skipped: on battery", a.dry_run)
            return 0
        why = busy_reason()
        if why:
            log(f"skipped: busy ({why} is running)", a.dry_run)
            return 0
    cfg = paths.find_config(a.config)
    only = [s.strip() for s in a.only.split(",")] if a.only else None
    line = run(cfg, a.config, a.dry_run, only)
    return 0 if line["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
