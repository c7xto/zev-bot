"""Read-mostly views for the panel: dashboard, STOP_BOT switch, approvals adapter, rules adapter.

Nothing here prints or returns a full number. The pilot database and the approvals store are opened
read-only; the approvals engine is built on another branch, so its store is read through a tiny
adapter that reports 'not installed yet' when the package or the store is absent.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path

from zevbot import profiles as P
from zevbot.bridge import BridgeClient, BridgeError
from zevbot.config import mask_id
from zevbot.state import hash_id

OPEN_PASS_STATES = {"await_proceed": "waiting for the requester", "await_cm": "waiting for the CM",
                    "await_re": "waiting for the RE"}


def pid_alive(pid) -> bool:
    """True if a process with this PID exists. Never sends a signal (os.kill would terminate on Windows)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_pids(repo: Path) -> dict | None:
    p = Path(repo) / "state" / "pids.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


class Status:
    def __init__(self, cfg_loader, repo: Path, sessions_dir: Path, clock=time.time, bridge_factory=None,
                 runner=None):
        self.cfg_loader = cfg_loader            # () -> dict (fresh config)
        self.repo = Path(repo)
        self.sessions_dir = Path(sessions_dir)
        self.clock = clock
        self.bridge_factory = bridge_factory or (lambda host, port: BridgeClient(host, port, timeout=2.0))
        self.runner = runner or self._spawn

    # ---------- STOP_BOT ----------
    @property
    def stop_file(self) -> Path:
        return self.repo / "STOP_BOT"

    def stopped(self) -> bool:
        return self.stop_file.exists()

    def set_stopped(self, stop: bool) -> None:
        if stop:
            self.stop_file.write_text("stopped from the control panel\n", encoding="utf-8")
        else:
            try:
                self.stop_file.unlink()
            except FileNotFoundError:
                pass

    # ---------- restart (only when the boot scripts and their PID file exist) ----------
    def restart_available(self) -> bool:
        s = self.repo / "scripts"
        return (s / "start_all.ps1").exists() and (s / "stop_all.ps1").exists() and read_pids(self.repo) is not None

    def _spawn(self, args: list[str]) -> None:
        flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        subprocess.Popen(args, cwd=str(self.repo), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)

    def restart(self) -> None:
        if not self.restart_available():
            raise RuntimeError("restart_unavailable")
        s = self.repo / "scripts"
        f = self._restart_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        q = lambda p: str(p).replace("'", "''")  # noqa: E731
        # stop FIRST and check it worked, only then start; each step leaves a line in the status file the panel reads back
        cmd = (f"$f='{q(f)}'; function W($s,$ok){{ (@{{step=$s;ok=$ok;ts=(Get-Date).ToString('s')}} | ConvertTo-Json) | "
               f"Set-Content -Encoding utf8 $f }}; W 'stopping' $true; "
               f"try {{ & '{q(s / 'stop_all.ps1')}'; if ($LASTEXITCODE) {{ W 'stop_failed' $false; exit 1 }} }} "
               f"catch {{ W 'stop_failed' $false; exit 1 }}; W 'stopped' $true; Start-Sleep -Seconds 3; "
               f"try {{ & '{q(s / 'start_all.ps1')}'; if ($LASTEXITCODE) {{ W 'start_failed' $false; exit 1 }} }} "
               f"catch {{ W 'start_failed' $false; exit 1 }}; W 'started' $true")
        self.runner(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd])

    def _restart_file(self) -> Path:
        return self.repo / "state" / "panel_restart.json"

    def restart_result(self) -> dict | None:
        """How the last restart went ({'step': stopping|stopped|started|stop_failed|start_failed, 'ok', 'ts'}), or None."""
        try:
            d = json.loads(self._restart_file().read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        return {"step": str(d.get("step", ""))[:20], "ok": d.get("ok") is True, "ts": str(d.get("ts", ""))[:20]} \
            if isinstance(d, dict) else None

    # ---------- dashboard ----------
    def _bridge(self, cfg: dict) -> dict:
        b = cfg.get("bridge") if isinstance(cfg.get("bridge"), dict) else {}
        try:
            h = self.bridge_factory(b.get("host", "127.0.0.1"), b.get("port", 8080)).health()
        except (BridgeError, ValueError, OSError):
            return {"reachable": False, "connected": False, "logged_in": False}
        return {"reachable": True, "connected": bool(h.get("connected")), "logged_in": bool(h.get("logged_in"))}

    def _counts(self) -> dict | None:
        db = self.sessions_dir / "pilot_state.db"
        if not db.exists():
            return None
        midnight = datetime.fromtimestamp(self.clock()).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        try:
            con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
            try:
                q = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
                return {"messages_today": q("SELECT COUNT(*) FROM seen WHERE seen_at >= ?", midnight),
                        "replies_today": q("SELECT COUNT(*) FROM outbox WHERE status='sent' AND updated_at >= ?",
                                           midnight),
                        "dry_run_today": q("SELECT COUNT(*) FROM outbox WHERE status='dry_run' AND updated_at >= ?",
                                           midnight),
                        "unknown": q("SELECT COUNT(*) FROM outbox WHERE status='unknown'"),
                        # when the newest message arrived (epoch s, None when none yet) and how many replies wait to go out
                        "last_message_at": q("SELECT MAX(seen_at) FROM seen"),
                        "queued": q("SELECT COUNT(*) FROM outbox WHERE status IN ('queued','deferred')"),
                        "now": self.clock()}
            finally:
                con.close()
        except sqlite3.Error:
            return None

    def watches(self) -> list[dict]:
        """The active and lately failed file watches (zevbot/watcher.py), read-only: reference, kind, status and age. No
        sender, no phone number."""
        try:
            d = json.loads((self.sessions_dir / "file_watches.json").read_text(encoding="utf-8"))
            now = self.clock()
            ws = [v for v in (d.get("watches") or {}).values() if isinstance(v, dict) and (
                v.get("status") in ("active", "notifying") or (v.get("status") == "failed"
                                                               and now - float(v.get("ended") or now) <= 7 * 86400))]
            return [{"ref": "-".join((str(r[0]), str(r[1]), f"{int(r[2]):04d}")), "rev": v.get("rev"),
                     "kind": str(v.get("kind") or "")[:20], "status": "failed" if v.get("status") == "failed" else "active",
                     "age_days": round((now - float(v.get("created") or now)) / 86400, 1)}
                    for v in sorted(ws, key=lambda v: v.get("created") or 0) for r in [v.get("ref")]
                    if isinstance(r, list) and len(r) == 3][:50]
        except (OSError, ValueError, TypeError, AttributeError):
            return []

    def claude_login(self) -> dict | None:
        """The watchdog's last Claude login check ({'state': ok|out|unknown, 'checked': epoch s}), or None."""
        try:
            c = json.loads((self.repo / "state" / "watchdog.json").read_text(encoding="utf-8"))["claude"]
            return {"state": str(c["state"])[:10], "checked": float(c["checked"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def dashboard(self) -> dict:
        cfg = self.cfg_loader()
        pids = read_pids(self.repo)
        procs = None
        if pids is not None:
            procs = {k: pid_alive(pids.get(k)) for k in ("bridge", "pilot")}
        return {"processes": procs, "bot_running": bool(procs and procs["pilot"]),
                "bridge": self._bridge(cfg), "counts": self._counts(), "stopped": self.stopped(),
                "send_live": cfg.get("SEND_ENABLED") is True and cfg.get("DRY_RUN") is False,
                "restart_available": self.restart_available(), "watches": self.watches(),
                "claude": self.claude_login()}

    # ---------- approvals adapter ----------
    def approvals_store(self) -> dict:
        cfg = self.cfg_loader()
        installed = importlib.util.find_spec("zevbot.approvals") is not None
        ap = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
        store = ap.get("store_dir") if isinstance(ap.get("store_dir"), str) else ""
        path = (Path(store) if Path(store).is_absolute() else self.repo / store) / "passes.json" if store else None
        if not installed and (path is None or not path.exists()):
            return {"installed": False, "passes": []}
        if path is None or not path.exists():
            return {"installed": True, "store": False, "passes": []}
        try:
            db = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"installed": True, "store": True, "error": "The approvals store could not be read.", "passes": []}
        timers = ap.get("timers") if isinstance(ap.get("timers"), dict) else {}
        expire_h = float(timers.get("expire_after_h") or 24)
        now = self.clock()
        out = []
        for rec in (db.get("passes") or {}).values() if isinstance(db, dict) else []:
            if not isinstance(rec, dict) or rec.get("state") not in OPEN_PASS_STATES:
                continue
            st = rec["state"]
            role = {"await_cm": "cm", "await_re": "re"}.get(st)
            sent = rec.get("sent") if isinstance(rec.get("sent"), dict) else {}
            start = sent.get(role) if role else rec.get("created")
            try:
                waited = max(0.0, now - float(start))
            except (TypeError, ValueError):
                waited = 0.0
            out.append({"id": str(rec.get("id", ""))[:20], "state": OPEN_PASS_STATES[st],
                        "requester": mask_id(rec.get("requester")),
                        "waiting_h": round(waited / 3600, 1),
                        "expires_in_h": round(max(0.0, expire_h - waited / 3600), 1)})
        out.sort(key=lambda r: -r["waiting_h"])
        return {"installed": True, "store": True, "passes": out}

    # ---------- rules and suggestions (profiles) ----------
    def _sender_key(self, jid: str) -> str | None:
        """Same keyed hash the responder uses for profiles. Read-only: never creates the key file."""
        try:
            key = (self.sessions_dir / ".idkey").read_bytes()
        except OSError:
            return None
        return hash_id(key, "dc-topic:" + jid)

    @staticmethod
    def suggestion_id(s: dict) -> str:
        raw = json.dumps([s.get("sender_key"), s.get("date"), s.get("phrase")], ensure_ascii=False)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def rules_view(self, people: list[dict], jid_for_pid) -> dict:
        cfg = self.cfg_loader()
        store = P.ProfileStore(cfg, clock=self.clock)
        names = {}
        persons = []
        for p in people:
            key = self._sender_key(jid_for_pid(p["id"]))
            if key:
                names[key] = p["name"] or p["masked"]
            persons.append({"id": p["id"], "name": p["name"], "masked": p["masked"], "role": p["role"],
                            "rules": [{"date": r["date"], "phrase": r["phrase"]} for r in store.rules(key)]
                            if key else []})
        sugg = [{"id": self.suggestion_id(s), "date": P.neutral(s.get("date"), 10),
                 "phrase": P.neutral(s.get("phrase"), P.MAX_RULE_CHARS),
                 "from": names.get(s.get("sender_key"), "unknown person"), "role": P.neutral(s.get("role"), 20)}
                for s in store.suggestions()]
        return {"enabled": store.dir is not None, "reason": store.disabled_reason,
                "key_ready": (self.sessions_dir / ".idkey").exists(),
                "people": persons, "suggestions": sugg,
                "banned_enabled": store.banned_path is not None,
                "banned": store.banned_phrases()}

    def _store(self) -> P.ProfileStore:
        store = P.ProfileStore(self.cfg_loader(), clock=self.clock)
        if store.dir is None:
            raise ValueError("The profiles folder is not set up (it must be outside the repo).")
        return store

    def decide_suggestion(self, sid: str, approve: bool) -> dict:
        store = self._store()
        pending = store.suggestions()
        hit = next((s for s in pending if self.suggestion_id(s) == sid), None)
        if hit is None:
            raise ValueError("That suggestion is no longer pending. Reload the page.")
        result = "rejected"
        if approve:
            res = store.learn_rule(str(hit.get("sender_key") or ""), str(hit.get("phrase") or ""), role="owner")
            result = res.get("status", "error")
            if result not in ("rule_recorded", "rule_exists"):
                raise ValueError({"rejected_protected": "This rule touches a protected area (roles, recipients, "
                                  "approvals, settings) and cannot be taught.",
                                  "bad_sender_key": "The person for this suggestion could not be identified."}
                                 .get(result, "The rule could not be recorded."))
        rest = [s for s in pending if self.suggestion_id(s) != sid]
        P._atomic_write_json(store.dir / P.SUGGESTIONS_FILE, {"pending": rest})
        return {"result": result, "phrase": P.neutral(hit.get("phrase"), 80),
                "from_key": str(hit.get("sender_key") or "")[:6]}

    def remove_rule(self, jid: str, phrase: str) -> None:
        store = self._store()
        key = self._sender_key(jid)
        d = store._sender_dir(key) if key else None
        if d is None:
            raise ValueError("No rules for this person.")
        rules = store.rules(key)
        keep = [r for r in rules if r["phrase"] != phrase]
        if len(keep) == len(rules):
            raise ValueError("That rule is not there any more. Reload the page.")
        P._atomic_write_json(d / "rules.json", {"rules": keep})

    def set_banned(self, text: str) -> int:
        store = P.ProfileStore(self.cfg_loader(), clock=self.clock)
        if store.banned_path is None:
            raise ValueError("The banned phrases file is not set up (it must be outside the repo).")
        lines = []
        for ln in str(text or "").splitlines():
            ln = "".join(ch for ch in ln if ch >= " ").strip()[:200]
            if ln:
                lines.append(ln)
        if len(lines) > P.MAX_BANNED:
            raise ValueError(f"At most {P.MAX_BANNED} lines.")
        from zevbot.panel.configsvc import _atomic_write_text
        _atomic_write_text(store.banned_path, "\n".join(lines) + ("\n" if lines else ""))
        return len([ln for ln in lines if not ln.startswith("#")])

