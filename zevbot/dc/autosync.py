"""One automatic Document Control sync round, run every 30 minutes and at logon by the ZevBot-DCSync task
(scripts/dc_autosync.ps1 -> python -m zevbot.dc.autosync). Design: docs/DC_DATA.md.

  every run   MASTER LOGS + indexes (python -m zevbot.dc.sync): local, free, a stat when nothing changed
  rarely      mail (scripts/dc_gmail_fetch.py: claude -p with only the Gmail read tools, on the owner's subscription)
              - at most every `mail_every_hours` (4 h), counted from the last mail sync AND the last attempt
              - during the `window` (07:00-19:00 Dubai), or on the first run after the PC was off / asleep / logged
                off (a gap of `wake_gap_minutes` since the last run, or the logon trigger) when mail is that old
Every claude -p run spends the owner's subscription usage: after a good attempt the next waits the full interval;
after a FAILED attempt (non-zero exit, timeout) the next waits `retry_minutes` (45).
  every round in the window: the transmittal cover mails (transmittals.gmail_fetch, off by default), at most
              transmittals.mail_cap per round, within the round budget; it does not wait for the mail fetch.
  mail_attachments  right after a good mail fetch (file_index.mail_attachments, on through the config defaults): the
              backfill's incremental window for the last few days (scripts/dc_gmail_backfill.py run --recent), then
              `finalize`, then `cleanup` (cursor-gated, idempotent). A few claude -p runs at most, paced (--gap-s).
  files       every round (not a logs-only one), last: a short crawl + hash of the project share (python -m zevbot.fileindex),
              only inside file_index.hours (checked here AND in the CLI: fail-closed), never past the round's time.
A lock (state/dc_autosync.lock) keeps runs from overlapping; both child processes have a hard timeout.
STOP_BOT (or ZEVBOT_KILL=1) skips the round, as for the watchdog.
Log: logs/dc_sync.log, one JSON line per run with counts only (never subjects, senders, addresses or numbers).
State: state/dc_autosync.json (last run, last attempt). The data itself stays in zevbot-state (outside Git).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot.config import REPO, load_config, resolve_repo_path
from zevbot.dc.cutoff import DUBAI

DEFAULTS = {"gmail_server": "claude_ai_Gmail", "mail_every_hours": 4, "window": "07:00-19:00",
            "fetch_timeout_s": 900, "sync_timeout_s": 300, "wake_gap_minutes": 45, "retry_minutes": 45,
            "files_crawl_s": 150, "files_hash_s": 60, "att_budget_s": 420, "att_runs": 3, "att_gap_s": 8,
            "att_dl_limit": 6}
ROUND_BUDGET_S = 1500   # a whole round stays under the lock's 30-min stale age and the task's 30-min limit
FETCH_GRACE_S = 120     # the fetch script's own work around claude -p (auth check, import)
TX_BUDGET_S = 240       # the transmittal cover scan of the local folders (zevbot.transmittals sync)
MIN_STEP_S = 90         # a new step (or child) starts only when at least this much of the round is left
FINISH_MARGIN_S = 60    # a child's timeout always ends this long before the round's budget does
ATT_TAIL_S = 180        # kept for the finalize and cleanup children behind the backfill run


def settings(cfg: dict) -> dict:
    raw = cfg.get("dc_sync") if isinstance(cfg.get("dc_sync"), dict) else {}
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    try:
        a, b = str(s["window"]).split("-")
        s["_start"], s["_end"] = (_dt.time(*map(int, x.split(":"))) for x in (a, b))
    except (ValueError, TypeError):
        s["_start"], s["_end"] = _dt.time(7, 0), _dt.time(19, 0)
    for k, lo, hi in (("files_crawl_s", 20, 600), ("files_hash_s", 10, 300), ("att_budget_s", 60, 900), ("att_runs", 1, 6),
                      ("att_gap_s", 0, 60), ("att_dl_limit", 0, 20)):
        try:
            s[k] = max(lo, min(int(s[k]), hi))
        except (TypeError, ValueError):
            s[k] = DEFAULTS[k]
    s["mail_every_hours"] = max(1.0, float(s["mail_every_hours"]))
    try:
        s["retry_minutes"] = max(30.0, min(float(s["retry_minutes"]), s["mail_every_hours"] * 60))
    except (TypeError, ValueError):
        s["retry_minutes"] = 45.0
    s["sync_timeout_s"] = max(30, min(int(s["sync_timeout_s"]), 600))
    s["fetch_timeout_s"] = max(60, min(int(s["fetch_timeout_s"]),
                                       ROUND_BUDGET_S - s["sync_timeout_s"] - FETCH_GRACE_S - _tx_share(cfg)))
    return s


def last_mail_sync(index_path: Path | None) -> _dt.datetime | None:
    """When mail was last checked (sync_cursor gmail_last_sync), read-only; None when unknown."""
    if not index_path or not Path(index_path).is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{Path(index_path).as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute("select value from sync_cursor where name='gmail_last_sync'").fetchone()
        finally:
            con.close()
        d = _dt.datetime.fromisoformat(str(row[0]).replace("Z", "+00:00")) if row else None
        return d if d is None or d.tzinfo else d.replace(tzinfo=DUBAI)
    except (sqlite3.Error, ValueError, TypeError):
        return None


def in_window(now: _dt.datetime, s: dict) -> bool:
    return s["_start"] <= now.astimezone(DUBAI).time() < s["_end"]


def mail_due(now: _dt.datetime, last_sync: _dt.datetime | None, last_attempt: _dt.datetime | None,
             last_run: _dt.datetime | None, s: dict, logon: bool = False, failed: bool = False) -> tuple[bool, str]:
    """(fetch mail now?, why). now and the others are aware datetimes. After a failed attempt the next one waits
    retry_minutes instead of the whole interval."""
    every = _dt.timedelta(hours=s["mail_every_hours"])
    if last_sync is not None and now - last_sync < every:
        return False, "mail_fresh"
    wait = _dt.timedelta(minutes=s["retry_minutes"]) if failed else every
    if last_attempt is not None and now - last_attempt < wait:
        return False, "retry_wait" if failed else "recent_attempt"
    local = now.astimezone(DUBAI).time()
    if s["_start"] <= local < s["_end"]:
        return True, "window"
    woke = logon or last_run is None or now - last_run >= _dt.timedelta(minutes=float(s["wake_gap_minutes"]))
    if woke:
        return True, "after_wake"
    return False, "outside_window"


def _last_json(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        try:
            d = json.loads(line)
            if isinstance(d, dict):
                return d
        except ValueError:
            continue
    return {}


# what may reach the log: counts, and a few dates / status words; anything else a child prints is dropped
_NUMBERS = ("files", "exit", "fetched_messages", "threads_still_short", "bad_files", "indexed", "skipped",
            "bad_date", "with_refs", "flagged", "refs_added", "codes_from_text", "refs_added_by_migrate", "rows",
            "mail_rows", "gmail_refs", "docs", "latest", "parse_ms", "seconds", "total_in_index",
            # a partial / suspect fetch says so on the Sync card (never a silent skip)
            "bad_date_hold", "bad_date_given_up", "threads_missing", "short_queries", "unsplittable_windows",
            "given_up_large", "given_up_threads", "incomplete_threads", "canary_threads", "given_up")
_WORDS = {"masterlogs": 20, "newest_mail": 40, "newest_date": 40, "mail_checked_at": 40, "error": 80}


def _counts(d: dict) -> dict:
    """Only counts, dates and status words survive into the log, whatever the child printed (nested dicts are
    flattened)."""
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_counts(v))
        elif k in _NUMBERS and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
        elif k in _WORDS and isinstance(v, str):
            out[k] = v[:_WORDS[k]]
    return out


def _load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, d: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, path)


def _ts(v) -> _dt.datetime | None:
    try:
        return _dt.datetime.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def _tx_share(cfg: dict) -> int:
    """Seconds the round keeps for the transmittal steps that are configured (none: the mail fetch keeps its time)."""
    t = _tx_cfg(cfg)
    return (TX_BUDGET_S + 60) * (bool(t.get("local_roots")) + (t.get("gmail_fetch") is True))


def _tx_cfg(cfg: dict) -> dict:
    t = cfg.get("transmittals")
    return t if isinstance(t, dict) and t.get("enabled", True) is not False else {}


def _transmittals_step(cfg: dict, runner, python: str, cfg_args: list, args: list, name: str, wanted: bool) -> dict:
    """One zevbot.transmittals CLI step. Nothing in it can take the round down: any failure is a count."""
    if not wanted:
        return {}
    try:
        p = runner([python, "-m", "zevbot.transmittals"] + args + cfg_args, cwd=str(REPO), capture_output=True,
                   text=True, encoding="utf-8", timeout=TX_BUDGET_S + 60)
        d = _last_json(p.stdout)
        t = d.get("transmittals") if isinstance(d.get("transmittals"), dict) else {}
        out = {"rc": p.returncode, **{k: v for k, v in t.items() if isinstance(v, (int, bool))},
               **{k: d[k] for k in ("refs_cached", "refs_total") if isinstance(d.get(k), int)}}
    except subprocess.TimeoutExpired:
        out = {"rc": "timeout"}
    except Exception as e:                            # never the round
        out = {"rc": "error", "error": type(e).__name__}
    return {name: out}


def _int_counts(d: dict) -> dict:
    """The numbers and booleans of a child's JSON (counts only: never a name, a path or a subject)."""
    return {k: (int(v) if isinstance(v, bool) else v) for k, v in d.items()
            if isinstance(v, (int, float)) and len(str(k)) < 40}


def _files_wanted(cfg: dict) -> bool:
    try:
        from zevbot import fileindex as FI
        fs = FI.settings(cfg)
        return bool(fs["enabled"] and fs["roots"] and fs["db"] is not None)
    except Exception:
        return False


def _imap(cfg: dict) -> bool:
    from zevbot.connectors import mail_imap
    return mail_imap.is_imap(cfg)


def _attachments_wanted(cfg: dict) -> bool:
    if _imap(cfg):                                    # the backfill reads Gmail; IMAP attachments are fetched on request
        return False
    fi = cfg.get("file_index") if isinstance(cfg.get("file_index"), dict) else {}
    return fi.get("mail_attachments") is True and fi.get("enabled", True) is not False


def _child(runner, cmd: list, timeout: float) -> dict:
    """One child step: {rc, _json}; a timeout or any failure is a count, never the round."""
    try:
        p = runner(cmd, cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", timeout=max(5, int(timeout)))
        return {"rc": p.returncode, "_json": _last_json(p.stdout)}
    except subprocess.TimeoutExpired:
        return {"rc": "timeout", "_json": {}}
    except Exception as e:                            # never the round
        return {"rc": "error", "error": type(e).__name__, "_json": {}}


def _files_step(cfg: dict, s: dict, runner, python: str, cfg_args: list, now: _dt.datetime, left: float,
                watches: Path | None = None) -> dict:
    """A short crawl, then a short hash, of the project share (python -m zevbot.fileindex). Only inside file_index.hours (the
    office server is off at night): outside them nothing is started. Each child is also bounded by the time the round has
    left, and the CLI checks the hours again itself."""
    from zevbot import fileindex as FI
    fs = FI.settings(cfg)
    if not FI.in_hours(fs["hours"], now.timestamp()):
        return {"files": {"outside_hours": 1}}
    out: dict = {}
    for mode, budget in (("crawl", s["files_crawl_s"]), ("hash", s["files_hash_s"])):
        room = left - 60 - (s["files_hash_s"] + 60 if mode == "crawl" else 0)
        b = min(budget, int(room))
        if b < 20:
            out[mode] = {"skipped": "no_time"}
            continue
        extra = ["--watches", str(watches)] if (mode == "crawl" and watches is not None and Path(watches).is_file()) else []
        r = _child(runner, [python, "-m", "zevbot.fileindex", mode, "--budget", str(b)] + extra + cfg_args, b + 60)
        d = r.pop("_json").get("fileindex")
        out[mode] = {**r, **_int_counts(d if isinstance(d, dict) else {})}
        left -= b
    return {"files": out}


def _attachments_step(cfg: dict, s: dict, runner, python: str, cfg_args: list, now: _dt.datetime, st: dict,
                      left=None) -> dict:
    """After a good mail fetch: the backfill's incremental window for the recent days (paced, few claude -p runs), then
    finalize, then cleanup. Each part is a count."""
    script = str(REPO / "scripts" / "dc_gmail_backfill.py")
    today = now.astimezone(DUBAI).date()
    last = _ts(st.get("att_last_ok"))
    days = 3
    if last is not None:
        days = max(3, min(30, (today - last.astimezone(DUBAI).date()).days + 2))
    since = (today - _dt.timedelta(days=days)).isoformat()
    out: dict = {}
    left = left if callable(left) else (lambda v=left: v)          # the round's time still unspent, read again at every child
    budget = min(s["att_budget_s"], int(left() - 60 - ATT_TAIL_S))
    if budget < 60:
        return {"mail_attachments": {"run": {"skipped": "no_time"}}}
    st["att_last_attempt"] = now.isoformat()
    r = _child(runner, [python, script, "run", "--server", str(s["gmail_server"]), "--recent", "--since", since,
                        "--tiers", "B1,B2", "--stages", "list,read,download", "--workers", "1", "--gap-s", str(s["att_gap_s"]),
                        "--max-runs", str(s["att_runs"]), "--budget-s", str(budget), "--dl-limit", str(s["att_dl_limit"])]
               + cfg_args, min(budget + 180, left() - FINISH_MARGIN_S - ATT_TAIL_S))
    j = r.pop("_json")
    out["run"] = {**r, **_int_counts(j)}
    if r.get("rc") == 0:
        st["att_last_ok"] = now.isoformat()
    for name in ("finalize", "cleanup"):
        room = left() - FINISH_MARGIN_S
        if room < MIN_STEP_S:                                       # no new child with the round about to end
            out[name] = {"skipped": "no_time"}
            continue
        r = _child(runner, [python, script, name] + cfg_args, min(240, room))
        j = r.pop("_json")
        flat = j.get("finalize") if isinstance(j.get("finalize"), dict) else j
        out[name] = {**r, **_int_counts(flat)}
    return {"mail_attachments": out}


def run_round(cfg: dict, repo: Path, now: _dt.datetime, logon: bool = False, no_mail: bool = False,
              config_path: str | None = None, runner=subprocess.run, python: str = sys.executable,
              force_mail: bool = False) -> dict:
    """One round. runner(cmd, **kw) is subprocess.run (tests pass a fake). -> the log record (counts only).
    force_mail (an admin's on-demand sync): the mail fetch runs now whatever the 4 h / retry / window rules say
    (no_mail still wins). The caller rate-limits it: the same claude -p spends the owner's subscription."""
    s = settings(cfg)
    t_round = time.monotonic()
    left = lambda: ROUND_BUDGET_S - (time.monotonic() - t_round)      # noqa: E731  (the round's time still unspent)
    state_file = repo / "state" / "dc_autosync.json"
    st = _load(state_file)
    cfg_args = ["--config", config_path] if config_path else []
    rec = {"ts": now.astimezone(DUBAI).isoformat(timespec="seconds"), "logon": bool(logon)}
    try:
        p = runner([python, "-m", "zevbot.dc.sync"] + cfg_args, cwd=str(REPO), capture_output=True, text=True,
                   encoding="utf-8", timeout=s["sync_timeout_s"])
        rec["masterlogs"] = {"rc": p.returncode, **_counts(_last_json(p.stdout))}
    except subprocess.TimeoutExpired:
        rec["masterlogs"] = {"rc": "timeout"}
    rec.update(_transmittals_step(cfg, runner, python, cfg_args, ["sync", "--budget", str(TX_BUDGET_S)],
                                  "transmittals", bool(_tx_cfg(cfg).get("local_roots"))))
    gi = (cfg.get("paths") or {}).get("gmail_index")
    last = last_mail_sync(Path(resolve_repo_path(gi)) if gi else None)
    if no_mail:
        due, why = False, "disabled"
    elif force_mail:
        due, why = True, "forced"
    else:
        due, why = mail_due(now, last, _ts(st.get("last_attempt")), _ts(st.get("last_run")), s, logon,
                            st.get("last_failed") is True)
    rec["mail"] = {"due": due, "why": why,
                   "age_h": round((now - last).total_seconds() / 3600, 1) if last else None}
    if due:
        st["last_attempt"] = now.isoformat()
        st["last_failed"] = True                      # until it ends well: a crash or timeout waits retry_minutes
        _save(state_file, st)                         # before the run: a crash or timeout still waits
        if _imap(cfg):                                # mail.connector "imap": the same round, no claude -p, no Gmail
            cmd = [python, "-m", "zevbot.connectors.mail_imap", "sync", "--timeout", str(int(s["fetch_timeout_s"]))] + cfg_args
        else:
            cmd = [python, str(REPO / "scripts" / "dc_gmail_fetch.py"), "--server", str(s["gmail_server"]),
                   "--timeout", str(int(s["fetch_timeout_s"]))] + cfg_args
        try:
            p = runner(cmd, cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
                       timeout=int(s["fetch_timeout_s"]) + FETCH_GRACE_S)
            lines = [_last_json(x) for x in (p.stdout or "").strip().splitlines()]
            merged = {}
            for d in lines:
                merged.update(_counts(d))
            rec["mail"].update(rc=p.returncode, **merged)
            st["last_failed"] = p.returncode != 0
            # a repeating failure backs off to the whole interval: after 2 in a row, or a spill that already retried
            # smaller pages inside the run (exit 9); the count clears on a good run
            st["fails_in_row"] = 0 if p.returncode == 0 else int(st.get("fails_in_row", 0) or 0) + 1
            if p.returncode == 9 or st["fails_in_row"] >= 2:
                st["last_failed"] = False
        except subprocess.TimeoutExpired:
            rec["mail"].update(rc="timeout")
            st["fails_in_row"] = int(st.get("fails_in_row", 0) or 0) + 1
            if st["fails_in_row"] >= 2:
                st["last_failed"] = False
        after = last_mail_sync(Path(resolve_repo_path(gi)) if gi else None)
        rec["mail"]["cursor_moved"] = bool(after and (last is None or after > last))
        if rec["mail"].get("rc") == 0 and not force_mail and _attachments_wanted(cfg) and not _stopped(repo):
            if left() >= MIN_STEP_S + 180:
                rec.update(_attachments_step(cfg, s, runner, python, cfg_args, now, st, left))
            else:
                rec["mail_attachments"] = {"run": {"skipped": "no_time"}}
    # cover sheets from our sent submission mails (transmittals.gmail_fetch, off by default): every round in the window
    # (or with a due mail fetch), at most transmittals.mail_cap per round; it never waits for the 4-hour mail fetch
    if not no_mail and (in_window(now, s) or due):
        rec.update(_transmittals_step(cfg, runner, python, cfg_args, ["mailfetch", "--server", str(s["gmail_server"])],
                                      "transmittals_mail", _tx_cfg(cfg).get("gmail_fetch") is True))
    if not no_mail and not force_mail and _files_wanted(cfg) and not _stopped(repo):   # last: never ahead of the mail
        rec.update(_files_step(cfg, s, runner, python, cfg_args, now, left(), repo / ".sessions" / "file_watches.json")
                   if left() >= MIN_STEP_S
                   else {"files": {"skipped": "no_time"}})
    st["last_run"] = now.isoformat()
    _save(state_file, st)
    return rec


def _stopped(repo: Path) -> bool:
    """STOP_BOT / ZEVBOT_KILL appeared while the round ran: no further step starts."""
    try:
        from zevbot.outbox import kill_switch_active
        return bool(kill_switch_active(repo / "STOP_BOT"))
    except Exception:
        return False


def locked_round(cfg: dict, repo: Path, now: _dt.datetime, stop_file=None, **kw) -> dict:
    """run_round under the round lock (state/dc_autosync.lock), skipped under STOP_BOT / ZEVBOT_KILL or when another
    round holds the lock: the one entry for the scheduled task and the admin's on-demand sync."""
    from zevbot.outbox import kill_switch_active
    from zevbot.watchdog import Lock
    with Lock(repo / "state" / "dc_autosync.lock") as lk:
        if kill_switch_active(stop_file or repo / "STOP_BOT"):
            return {"ts": now.isoformat(timespec="seconds"), "skipped": "STOP_BOT"}
        if not lk.held:
            return {"ts": now.isoformat(timespec="seconds"), "skipped": "another sync round is running"}
        return run_round(cfg, repo, now, **kw)


def write_log(logs: Path, rec: dict) -> str:
    """One JSON line (counts only) into logs/dc_sync.log; -> the line."""
    line = json.dumps(rec, default=str)
    try:
        logs.mkdir(parents=True, exist_ok=True)
        f = logs / "dc_sync.log"
        if f.exists() and f.stat().st_size > 2_000_000:
            os.replace(f, f.with_suffix(".log.1"))
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    return line


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="one Document Control sync round (MASTER LOGS always, mail rarely)")
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument("--config", default=None)
    ap.add_argument("--logon", action="store_true", help="started by the logon trigger (counts as a wake-up)")
    ap.add_argument("--no-mail", action="store_true", help="MASTER LOGS + indexes only")
    ap.add_argument("--force-mail", action="store_true", help="fetch mail now whatever its age (an admin's /sync)")
    ap.add_argument("--result", default=None, help="write the round's record (counts only) to this JSON file")
    ap.add_argument("--trigger", default=None, help="who started it, for the log (on_demand)")
    ap.add_argument("--by", default=None, help="the masked sender, for the log")
    ap.add_argument("--mode", default=None, help="auto / logs / mail, for the log")
    ap.add_argument("--plan", action="store_true", help="print whether mail would be fetched now; run nothing")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    cfg = load_config(a.config or (repo / "config.local.json"))
    now = _dt.datetime.now(DUBAI)
    if a.plan:
        st = _load(repo / "state" / "dc_autosync.json")
        gi = (cfg.get("paths") or {}).get("gmail_index")
        last = last_mail_sync(Path(resolve_repo_path(gi)) if gi else None)
        due, why = mail_due(now, last, _ts(st.get("last_attempt")), _ts(st.get("last_run")), settings(cfg), a.logon,
                            st.get("last_failed") is True)
        print(json.dumps({"mail_due": due, "why": why, "age_h": round((now - last).total_seconds() / 3600, 1)
                          if last else None}))
        return 0
    rec = locked_round(cfg, repo, now, logon=a.logon, no_mail=a.no_mail, force_mail=a.force_mail, config_path=a.config)
    for k in ("trigger", "by", "mode"):
        if getattr(a, k):
            rec[k] = str(getattr(a, k))[:12]
    print(write_log(repo / "logs", rec))
    if a.result:
        try:
            _save(Path(a.result), rec)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
