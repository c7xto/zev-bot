"""Watchdog: bring zevbot back by itself and tell the owner about an outage ONCE (docs/WATCHDOG.md).

Run every 5 minutes by the ZevBot-Watchdog scheduled task (scripts/watchdog.ps1 -> python -m zevbot.watchdog).
One run = one round, then exit:

  1. probe     scripts/probe.ps1 (exact PID + path checks from start_all, read-only) + GET /api/health
  2. decide    Supervisor.decide(): ok / watch / wait (backoff) / restart / gave_up / idle
  3. restart   scripts/start_all.ps1 (starts only what is dead, never a second copy, holds the boot lock);
               a hung bridge (alive, not connected for unhealthy_grace_s) gets stop_all.ps1 first
  4. scan      outbox table for blocked:daily_cap (skipped when the pilot already sent its own cap notice),
               inbox attachments: media download failures per hour above a threshold
  5. alert     AlertBook: one WhatsApp line to the owner per event type per incident, with a cooldown per type,
               sent through the normal Outbox (every gate, pacing, rate limit and the daily cap apply)

RESTART SAFETY (WhatsApp reconnect storms are a ban risk): every restart attempt is stamped in a global list;
attempt k (within restart_window_s) waits backoff_base_s * 2**(k-1) after the previous one (5, 10, 20 min), and
after max_restarts attempts in the window the watchdog GIVES UP: it stops restarting, writes
logs/watchdog_alert.txt and queues one "gave up" alert. It restarts again only after a human deletes that file
or the bot is found healthy (then the incident closes with one "recovered" alert). STOP_BOT -> does nothing.
Logged out (state/needs_qr, or bridge_data/store/LOGGED_OUT, written only by the patched bridge on whatsmeow's
events.LoggedOut or a QR pairing request) -> the bridge is never restarted.
logged_in=false alone, however long, is a connection problem (whatsmeow clears it on any stream error).

TIME LIMITS: every outside step has one (STEP_LIMITS_S; the panel step in watchdog.ps1), so a round ends inside the
scheduled task's 10 minutes. A probe that does not answer is "unknown", never "down". "PC off" is recorded only when
Windows booted or slept during the gap. A bot that is alive but whose heartbeat (inbox.db meta last_alive) is silent
for heartbeat_silence_s, with the bridge healthy and the PC awake all that time, is restarted as frozen.

BACKUP: with backup.enabled, scripts/backup_private.py is started detached once a day; no good run for 3 days gives
the owner one alert.

Silent breakage, told once a day while it lasts: claude_out (claude auth status says signed out; claude_ok once it is
back), masterlogs (a sheet lost its sent / return column or many dates) and disk_low (system drive under disk_min_gb).

ALERTS: event types recovered, gave_up, daily_cap, media_burst and the ones above. An alert is raised at most once per incident and
not again within cooldown_s[type] of the last one sent. It waits in state/watchdog.json until the bridge is
healthy and the daily cap has room; while the cap is full it is only logged locally (logs/watchdog.log) and goes
out once when the cap frees. A recovered alert replaces an unsent gave_up of the same incident (one message).
Only the owner (config owner_jid) is ever alerted. No phone number is printed or logged (mask_id only).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot import names
from zevbot import profile as P
from zevbot.config import REPO, SESSIONS, is_dm_jid, load_config, mask_id

DAY_S = 24 * 3600
SCRIPTS = REPO / "scripts"         # the code's scripts; --repo only names the bot folder they act on
EVENTS = ("recovered", "gave_up", "daily_cap", "media_burst", "mail_stale", "mail_giveup",
          "claude_out", "claude_ok", "masterlogs", "disk_low", "backup_stale")
# the longest each outside step of one round may take (claude auth status has its own 60 s in channel/run_demo.py)
STEP_LIMITS_S = {"probe": 90, "stop_all": 60, "start_all": 210, "claude": 60, "drain": 30, "backup_start": 30,
                 "panel": 30}
BACKUP_STALE_S = 3 * DAY_S
DEFAULTS = {
    "unhealthy_grace_s": 900,      # alive bridge not connected this long before a bounce (whatsmeow retries itself)
    "backoff_base_s": 300,         # wait before attempt k: base * 2**(k-1)
    "backoff_max_s": 3600,
    "max_restarts": 4,             # attempts per window, then give up
    "restart_window_s": 7200,
    "gap_outage_s": 1800,          # no round for this long AND the PC booted / slept in it: the PC was off / asleep
    "heartbeat_silence_s": 1200,   # alive, bridge healthy, PC awake, and no heartbeat this long: frozen
    "cooldown_s": {"recovered": 3600, "gave_up": 21600, "daily_cap": 43200, "media_burst": 21600,
                   "mail_stale": 43200, "mail_giveup": 43200},
    "mail_stale_s": 86400,         # mail index not synced for this long: the owner hears ONCE per stale episode
    "media_burst_count": 3,        # media download failures per hour at or above which the owner hears (once) ...
    "media_burst_window_s": 3600,  # ... counted over this window (one hour)
    "claude_check_s": 1800,        # claude auth status is asked at most this often
    "disk_min_gb": 5,              # free space on the system drive below this: the owner hears, once a day
    "drain_s": 30,                 # how long a round waits for a paced / rate-held alert to go out
    "net_host": "web.whatsapp.com",  # connectivity probe: DNS + TCP connect (no data sent) before any restart
    "net_port": 443,
    "net_timeout_s": 10,
    "net_log_s": 1800,             # "network down, waiting" is logged at most this often
    "max_alert_tries": 50,         # an alert the outbox keeps refusing is dropped (logged) after this many rounds
}
# Attachment reasons that mean "could not download / store", not a policy refusal (type, size, content).
from zevbot.media import DOWNLOAD_FAIL_PREFIXES as MEDIA_FAIL_PREFIXES   # noqa: E402
# start_all exit codes that are not a restart attempt: 2 STOP_BOT appeared, 6 another start/stop holds the lock.
NOT_AN_ATTEMPT = (2, 6)
CAUSE_TEXT = {"pc_off": "the PC was off or asleep", "bridge": "the WhatsApp bridge stopped",
              "pilot": "the bot program stopped", "both": "the bridge and the bot program stopped",
              "unhealthy": "the bridge lost its WhatsApp connection", "net": "the internet was down",
              "frozen": "the bot program stopped answering",
              "logged_out": "WhatsApp logged the bot out"}


def settings(cfg: dict) -> dict:
    w = cfg.get("watchdog") if isinstance(cfg.get("watchdog"), dict) else {}
    s = {**DEFAULTS, **{k: v for k, v in w.items() if k in DEFAULTS and k != "cooldown_s"}}
    s["cooldown_s"] = {**DEFAULTS["cooldown_s"], **(w.get("cooldown_s") or {})}
    return s


def hhmm(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


CAUSE_AR = {"pc_off": "كان الجهاز مطفأً أو في وضع السكون", "bridge": "توقف جسر واتساب",
            "pilot": "توقف برنامج البوت", "both": "توقف الجسر وبرنامج البوت",
            "unhealthy": "انقطع اتصال الجسر بواتساب", "net": "انقطع الإنترنت",
            "logged_out": "سجّل واتساب خروج البوت"}


def duration(seconds: float, lang: str = "en") -> str:
    """'25 min', '8 h 55 min', '1 d 2 h' (Arabic: د / س / ي)."""
    m = max(0, int(round(seconds / 60)))
    d, h, mi = m // 1440, (m % 1440) // 60, m % 60
    u = {"en": ("d", "h", "min"), "ar": ("ي", "س", "د")}["ar" if lang == "ar" else "en"]
    if d:
        return f"{d} {u[0]} {h} {u[1]}" if h else f"{d} {u[0]}"
    if h:
        return f"{h} {u[1]} {mi} {u[2]}" if mi else f"{h} {u[1]}"
    return f"{mi} {u[2]}"


def recovered_text(start: float, end: float, cause: str, received: int | None = None, gave_up: bool = False,
                   lang: str = "en") -> str:
    """The one 'back online' message to the owner: a heading, the offline window and its length (with the dates when
    it spans midnight), why, and how many messages came in meanwhile (a count only). The count is read at the first
    healthy round, when messages held on the phone may not have reached the bridge store yet: so it says "at least N",
    and nothing at all when it is 0 or unknown (never a "no messages" that may be wrong)."""
    a, b = datetime.fromtimestamp(start), datetime.fromtimestamp(end)
    span = (f"{a:%H:%M} – {b:%H:%M}" if a.date() == b.date() else
            f"{a.day} {a:%b} {a:%H:%M} – {b.day} {b:%b} {b:%H:%M}")
    if lang == "ar":
        lines = [f"✅ *عاد {P.get_str('bot.name_en')} للعمل*", f"متوقف {span} ({duration(end - start, 'ar')})",
                 f"السبب: {CAUSE_AR.get(cause, cause)}."]
        if received:
            n = ("رسالة واحدة" if received == 1 else "رسالتان" if received == 2 else
                 f"{received} رسائل" if received <= 10 else f"{received} رسالة")
            lines.append(f"وصلت {n} على الأقل أثناء التوقف، ويجري الرد عليها الآن.")
        if gave_up:
            lines.append("كانت إعادة التشغيل التلقائية قد توقفت، وهي تعمل الآن من جديد.")
        return "\n".join(lines)
    lines = [f"✅ *{P.get_str('bot.name_en')} is back online*", f"Offline {span} ({duration(end - start)})",
             f"Cause: {CAUSE_TEXT.get(cause, cause)}."]
    if received:
        lines.append(f"At least {received} message{'s' if received != 1 else ''} came in while it was offline; "
                     f"{'they are' if received != 1 else 'it is'} being answered now.")
    if gave_up:
        lines.append("Auto-restart had given up; it is restarting by itself again.")
    return "\n".join(lines)


def owner_lang(cfg: dict) -> str:
    """The owner's language from trusted config `people` ('ar' -> the Arabic message)."""
    people = cfg.get("people") if isinstance(cfg.get("people"), dict) else {}
    person = people.get(cfg.get("owner_jid")) if isinstance(people.get(cfg.get("owner_jid")), dict) else {}
    return "ar" if str(person.get("language") or "").lower().startswith("ar") else "en"


def offline_count(db_path, start: float, end: float, senders) -> int | None:
    """Messages from allowed senders in direct chats that reached the bridge while the bot was offline (count only,
    read-only); None when the bridge's store cannot be read."""
    from zevbot.bridge import parse_db_ts
    db = Path(db_path)
    if not db.is_file():
        return None
    allowed = {str(x) for x in senders or []}
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute("SELECT chat_jid, sender, timestamp, is_from_me FROM messages "
                               "ORDER BY rowid DESC LIMIT 5000").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    n = 0
    for chat, sender, ts, from_me in rows:
        dt_ = parse_db_ts(ts)
        t = dt_.timestamp() if dt_ is not None else None
        if from_me or not is_dm_jid(chat) or (allowed and str(chat) not in allowed and str(sender) not in allowed):
            continue
        if t is not None and start <= t <= end:
            n += 1
    return n


def new_state() -> dict:
    return {"last_beat": None, "last_ok": None, "unhealthy_since": None, "incident": None, "restarts": [],
            "fails": 0, "alerts": {}, "pending": [],
            "cap": {"active": False, "seen_until": 0.0, "incident": None}, "media": {"seen_until": 0.0}}


def load_state(path: Path) -> dict:
    st = new_state()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            st.update(raw)
    except (OSError, ValueError):
        pass
    return st


def save_state(path: Path, st: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class Probe:
    bridge_alive: bool | None    # None = unknown (the query failed or timed out): never treated as down
    pilot_alive: bool | None
    health: dict | None          # {"connected": bool, "logged_in": bool}; None = unreachable
    stop_bot: bool = False
    needs_qr: bool = False       # state/needs_qr exists (set by start_all, or by the watchdog from the marker)
    logout_marker: bool = False  # bridge_data/store/LOGGED_OUT exists (scripts/bridge_patch/zevbot_logged_out.go)
    net_up: bool | None = True   # DNS + TCP to WhatsApp worked; False = internet down (restarts cannot help); None = unknown

    beat: float | None = None     # the bot's last heartbeat (epoch), None when there is none to judge
    auth_refused: bool = False    # the bridge is up but refuses the token the bot reads: nothing can be sent

    @property
    def bridge_healthy(self) -> bool:
        return bool(self.bridge_alive and self.health and self.health.get("connected") and self.health.get("logged_in"))

    @property
    def logged_out(self) -> bool:
        """Only an explicit signal is a logout, never how long logged_in=false lasts: whatsmeow clears that flag on
        any stream error (503 included) until it reconnects. A healthy bridge overrides a leftover flag."""
        return (self.needs_qr or self.logout_marker) and not self.bridge_healthy


@dataclass
class Decision:
    action: str                  # ok | watch | wait | net_wait | restart | gave_up | idle
    detail: str = ""


class AlertBook:
    """Dedupe (one per type per incident) + cooldown (per type) + a durable pending list, all in the state dict."""

    def __init__(self, st: dict, s: dict, log):
        self.st, self.s, self.log = st, s, log

    def raise_(self, kind: str, incident: str, text: str, now: float) -> bool:
        a = self.st["alerts"].setdefault(kind, {})
        if a.get("last_incident") == incident:
            return False                                     # already raised for this incident
        a["last_incident"] = incident
        if any(p["type"] == kind for p in self.st["pending"]):
            self.log(f"alert {kind} not queued: one is already waiting")
            return False
        last = a.get("last_sent")
        if last is not None and 0 <= now - last < float(self.s["cooldown_s"].get(kind, 0)):
            self.log(f"alert {kind} suppressed (cooldown, last sent {hhmm(last)})")
            return False
        self.st["pending"].append({"type": kind, "incident": incident, "text": text, "created": now, "tries": 0})
        self.log(f"alert {kind} queued")
        return True

    def drop(self, kind: str, incident: str) -> None:
        before = len(self.st["pending"])
        self.st["pending"] = [p for p in self.st["pending"] if not (p["type"] == kind and p["incident"] == incident)]
        if len(self.st["pending"]) != before:
            self.log(f"alert {kind} dropped (superseded)")

    def _delivered(self, p: dict, now: float, how: str) -> None:
        self.st["pending"].remove(p)
        self.st["alerts"].setdefault(p["type"], {})["last_sent"] = now
        self.log(f"alert {p['type']} {how}")

    def deliver(self, sender, now: float) -> list[str]:
        """Send what is pending, oldest first. Stops at the first item that has to wait. Before a send the outbox row
        behind the next key is looked at (sender.prior): a run that crashed after sending, before its state was saved,
        left the same key behind. Sent there = delivered (never twice); 'sending' / 'unknown' = uncertain, dropped
        (never resent blindly); any other leftover never reached the network, so the next try number is used."""
        sent = []
        prior = getattr(sender, "prior", None)
        for p in list(self.st["pending"]):
            if not sender.cap_free(now):
                self.log(f"alert {p['type']} waiting: daily send cap is full (logged here; sent once it frees)")
                break
            p["tries"] += 1
            key = f"notice:watchdog:{p['type']}:{p['incident']}:{p['tries']}"
            was = prior(key) if prior else None
            while was in ("blocked", "failed", "expired", "refused", "queued", "deferred"):
                p["tries"] += 1                              # that attempt never went out: a fresh key
                key = f"notice:watchdog:{p['type']}:{p['incident']}:{p['tries']}"
                was = prior(key)
            if was in ("sent", "dry_run"):
                self._delivered(p, now, f"{was} by an earlier run (settled, not resent)")
                sent.append(p["type"])
                continue
            if was in ("sending", "unknown"):
                self.st["pending"].remove(p)
                self.log(f"alert {p['type']} dropped: an earlier run may have sent it ({was}), never resent")
                continue
            status, reason = sender.send(p["text"], key, now)
            if status in ("sent", "dry_run"):
                self._delivered(p, now, status)
                sent.append(p["type"])
                continue
            permanent = reason in ("recipient_not_allowed", "no_owner", "too_long", "empty") or \
                status in ("unknown", "failed")              # an uncertain send is never repeated
            if permanent or p["tries"] >= int(self.s["max_alert_tries"]):
                self.st["pending"].remove(p)
                self.log(f"alert {p['type']} dropped: {status}:{reason}")
                continue
            self.log(f"alert {p['type']} not sent yet: {status}:{reason}")
            break
        return sent


class Supervisor:
    """The restart policy. Pure apart from the state dict, the clock passed in and the alert-file check."""

    def __init__(self, st: dict, s: dict, book: AlertBook, alert_file: Path, log, dry_run: bool = False,
                 needs_qr_file: Path | None = None, received=None, lang: str = "en", power: tuple = (0.0, 0.0)):
        self.st, self.s, self.book, self.alert_file, self.log = st, s, book, Path(alert_file), log
        self.dry_run = dry_run
        self.received = received          # (start, end) -> messages that came in meanwhile, or None
        self.lang = "ar" if lang == "ar" else "en"
        self.needs_qr_file = Path(needs_qr_file) if needs_qr_file else None
        self.power = power

    def _mark_needs_qr(self, now: float) -> None:
        """Turn the bridge's logout marker into state/needs_qr, the flag start_all / status / probe share."""
        if self.dry_run or self.needs_qr_file is None:
            self.log("DRY RUN: would write state/needs_qr" if self.dry_run else "needs_qr path unknown")
            return
        try:
            self.needs_qr_file.parent.mkdir(parents=True, exist_ok=True)
            self.needs_qr_file.write_text(datetime.fromtimestamp(now).isoformat(timespec="seconds"), encoding="ascii")
            self.log("bridge logout marker present: wrote state/needs_qr")
        except OSError:
            pass

    def _incident(self, now: float, cause: str, start: float | None = None) -> dict:
        inc = self.st["incident"]
        if inc is None:
            start = now if start is None else start
            inc = {"id": "inc-" + datetime.fromtimestamp(start).strftime("%d%b-%H%M%S"), "start": start,
                   "cause": cause, "attempts": 0, "gave_up": False}
            self.st["incident"] = inc
            self.log(f"incident {inc['id']} opened: {cause}")
        return inc                                           # an open incident keeps its first cause

    def _give_up(self, inc: dict, now: float, why: str, text: str) -> None:
        inc["gave_up"] = True
        inc["gave_up_at"] = now
        inc["giveup_net_up"] = True                          # a real give-up: the network was up (a human must clear it)
        self.book.raise_("gave_up", inc["id"], text, now)
        self.log(f"GAVE UP: {why}")
        if self.dry_run:
            self.log("DRY RUN: would write logs/watchdog_alert.txt")
            return
        try:
            self.alert_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.alert_file, "a", encoding="ascii", errors="replace") as f:
                f.write(f"{datetime.fromtimestamp(now).isoformat(timespec='seconds')} watchdog gave up: {why}. "
                        "Fix the cause, then delete this file.\n")
        except OSError:
            pass

    def alert_token_refused(self, now: float) -> None:
        """WhatsApp cannot be used to say this, so it goes to the alert file (once until the file is deleted).
        No restart budget is touched: the fix is the token file."""
        line = ("the bridge refuses the token in bridge_data/store/bridge_token, nothing can be sent. "
                "Restart the bot (docs/RUNNING.md 1b), then delete this file.")
        try:
            if self.alert_file.exists() and line in self.alert_file.read_text(encoding="ascii", errors="replace"):
                return
            self.alert_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.alert_file, "a", encoding="ascii", errors="replace") as f:
                f.write(f"{datetime.fromtimestamp(now).isoformat(timespec='seconds')} watchdog: {line}\n")
            self.log("bridge refuses the token: written to logs/watchdog_alert.txt")
        except OSError:
            self.log("bridge refuses the token: could not write logs/watchdog_alert.txt")

    def _net_caused_giveup(self, inc: dict) -> bool:
        """A give-up the internet outage caused: the outage was seen in this incident and the give-up was not made
        with the network known to be up (give-ups from this version carry giveup_net_up; older ones do not). An
        older give-up counts only if its time (gave_up_at, else the alert file's mtime) falls inside this incident,
        so a stale file from an earlier real give-up is never cleared."""
        if not (inc.get("net") and inc.get("gave_up")) or inc.get("giveup_net_up") is True:
            return False
        ts = inc.get("gave_up_at")
        if ts is None:
            try:
                ts = self.alert_file.stat().st_mtime
            except OSError:
                return False
        return float(ts) >= float(inc["start"])

    def _clear_alert_file(self) -> None:
        if self.dry_run:
            self.log("DRY RUN: would delete logs/watchdog_alert.txt (network-caused give-up)")
            return
        try:
            self.alert_file.unlink()
            self.log("network-caused give-up: logs/watchdog_alert.txt cleared by itself")
        except OSError:
            pass

    def decide(self, p: Probe, now: float) -> Decision:
        st, s = self.st, self.s
        last_beat, last_ok = st.get("last_beat"), st.get("last_ok")
        st["last_beat"] = now
        boot, slept = self.power                             # last boot (epoch), seconds asleep since that boot
        prev_slept, st["slept"] = st.get("slept"), slept
        slept_for = slept - prev_slept if prev_slept is not None else 0.0
        booted = last_beat is not None and boot > last_beat - 60
        gap = last_beat is not None and now - last_beat >= float(s["gap_outage_s"])
        was_off = gap and (booted or slept_for >= float(s["gap_outage_s"]) / 2)
        if gap:
            # after a sleep / power-off the old observations say nothing about the processes running now. The sleep
            # threshold, not the grace: with rounds further apart than the grace (missed task runs) a grace-based
            # reset would wipe the timer every round and a wedged bridge would never be bounced again.
            st["unhealthy_since"] = None
        logged_out = p.logged_out
        if p.stop_bot:
            st["incident"], st["unhealthy_since"] = None, None   # an intended stop is not an outage
            st["pilot_seen"] = None
            return Decision("idle", "STOP_BOT present")
        # No round for a long time while the bot was fine at the last one, and Windows says the PC was off or asleep
        # (13 Nov). A gap with the PC on (blocked rounds) is only logged (M29).
        if gap and not was_off:
            self.log(f"no round for {int((now - last_beat) / 60)} min while the PC was on")
        if was_off and st["incident"] is None and last_ok is not None and last_ok >= last_beat:
            self._incident(now, "pc_off", start=last_beat)
        dead = [n for n, alive in (("bridge", p.bridge_alive), ("pilot", p.pilot_alive)) if alive is False]
        unknown = p.bridge_alive is None or p.pilot_alive is None
        unhealthy = bool(p.bridge_alive) and not p.bridge_healthy and not logged_out
        if unhealthy:
            st["unhealthy_since"] = st.get("unhealthy_since") or now
        elif p.bridge_alive is not None:
            st["unhealthy_since"] = None
        # frozen (M30): silence counts only from when this watch saw the bot up with a healthy bridge and the PC awake
        woke = gap or booted or slept_for > 60
        # it also starts again when the heartbeat moved, and after a late round (nobody watched in between: a standby
        # Windows does not count, a clock step, blocked rounds)
        woke = woke or (last_beat is not None and now - last_beat >= float(s["heartbeat_silence_s"]) / 2)
        if p.beat is not None and p.beat != st.get("beat_seen"):
            st["beat_seen"], woke = p.beat, True
        if p.pilot_alive and p.bridge_healthy:
            st["pilot_seen"] = now if woke else st.get("pilot_seen") or now
        elif p.pilot_alive is not None or woke:              # stopped or bridge not healthy: nothing was judged
            st["pilot_seen"] = None
        frozen = bool(p.pilot_alive and p.bridge_healthy and p.beat is not None
                      and now - max(p.beat, st["pilot_seen"]) >= float(s["heartbeat_silence_s"]))
        if unknown and not dead and not logged_out:
            if last_ok is not None and last_beat is not None and last_ok >= last_beat:
                st["last_ok"] = now                          # a round that could not tell is not an outage
            return Decision("unknown", "process state unknown; nothing restarted")

        if not dead and not unhealthy and not logged_out and not frozen:
            st["last_ok"], st["fails"] = now, 0
            inc = st["incident"]
            if inc is not None:
                st["incident"] = None
                self.book.drop("gave_up", inc["id"])
                try:
                    got = self.received(inc["start"], now) if self.received else None
                except Exception:
                    got = None
                text = recovered_text(inc["start"], now, inc["cause"], got, bool(inc["gave_up"]), self.lang)
                self.book.raise_("recovered", inc["id"], text, now)
                self.log(f"incident {inc['id']} closed after {int((now - inc['start']) / 60)} min")
                if inc["gave_up"] and self.alert_file.exists():
                    if self._net_caused_giveup(inc):
                        self._clear_alert_file()
                    else:
                        self.log("bot healthy again: logs/watchdog_alert.txt can be deleted")
            return Decision("ok")

        if p.net_up is False and not logged_out:
            # Internet down: a restart cannot help and must not count toward the give-up (24 Nov: 4 restarts spent
            # during an office outage, then the watchdog gave up and stayed idle all night). Wait, check next round.
            if unhealthy and not dead and now - st["unhealthy_since"] < float(s["unhealthy_grace_s"]):
                # a short blip with the bridge process alive: whatsmeow reconnects by itself, no incident, no card
                return Decision("net_wait", "network down; within the bridge's grace")
            inc = self._incident(now, "net")                 # a new incident takes "net"; an open one keeps its cause
            inc["net"] = True
            inc.setdefault("net_since", now)
            st["unhealthy_since"] = None                     # the bridge's grace starts when the network is back
            if st.get("net_logged") is None or now - float(st["net_logged"]) >= float(s["net_log_s"]):
                st["net_logged"] = now
                self.log("network down, waiting (no restart, not counted)")
            return Decision("net_wait", "network down")
        if unhealthy and not dead and now - st["unhealthy_since"] < float(s["unhealthy_grace_s"]):
            return Decision("watch", "bridge not connected; waiting for it to reconnect by itself")

        cause = "logged_out" if logged_out else ("both" if len(dead) == 2 else dead[0] if dead else
                                                 "unhealthy" if unhealthy else "frozen")
        inc = self._incident(now, cause)
        if logged_out:
            # The bridge needs a QR scan: never restarted (start_all would clear needs_qr and log in again).
            # Not a give-up: no alert file, so the pilot is still looked after on its own.
            if p.logout_marker and not p.needs_qr:
                self._mark_needs_qr(now)
            if not inc.get("qr"):
                inc["qr"] = True
                self.log("WhatsApp logged the bot out (QR needed); the bridge is not restarted")
                self.book.raise_("gave_up", inc["id"], f"{P.notice_name()} is down: WhatsApp logged the bot out. Scan the QR "
                                 "again (docs/RUNNING.md section 5). The watchdog will not restart the bridge.", now)
            if not (p.bridge_alive and not p.pilot_alive):
                return Decision("idle", "logged out: QR needed, the bridge is never restarted automatically")
            # bridge process alive (start_all leaves it alone), pilot dead: restart the pilot under the same budget
        if inc.get("net") and not inc.get("net_back"):
            # the internet is back: one fresh restart budget; a give-up the outage caused is cleared, a real one stands
            inc["net_back"] = now
            self.log("network is back: restart budget reset")
            if self._net_caused_giveup(inc):
                inc["gave_up"] = False
                self._clear_alert_file()
            if not inc["gave_up"]:
                st["restarts"], st["fails"] = [], 0
        if inc["gave_up"]:
            if self.alert_file.exists():
                return Decision("idle", "gave up earlier; delete logs/watchdog_alert.txt to allow restarts")
            inc["gave_up"] = False                           # a human cleared it: fresh budget
            st["restarts"], st["fails"] = [], 0
            self.log("logs/watchdog_alert.txt deleted: restarts allowed again")
        recent = sorted(t for t in st["restarts"] if 0 <= now - t < float(s["restart_window_s"]))
        st["restarts"] = recent
        fails = int(st.get("fails") or 0)
        if len(recent) >= int(s["max_restarts"]) or fails >= int(s["max_restarts"]):
            tries = max(len(recent), fails)
            self._give_up(inc, now, f"{tries} restarts did not help ({len(recent)} in the last "
                                    f"{int(s['restart_window_s'] / 60)} min, {fails} failed in a row)",
                          f"{P.notice_name()} is down since {hhmm(inc['start'])} "
                          f"({CAUSE_TEXT.get(cause, cause)}) and auto-restart gave up after {tries} tries. "
                          "Check the PC: scripts\\status.ps1.")
            return Decision("gave_up", cause)
        if recent:
            delay = min(float(s["backoff_base_s"]) * 2 ** (len(recent) - 1), float(s["backoff_max_s"]))
            left = delay - (now - recent[-1])
            if left > 0:
                return Decision("wait", f"backoff: next restart in {int(left // 60) + 1} min")
        return Decision("restart", "start" if dead else "frozen" if frozen else "bounce")

    def record_restart(self, code: int, now: float) -> None:
        if code in NOT_AN_ATTEMPT:
            self.log(f"restart skipped (start_all exit {code}); not counted")
            return
        self.st["restarts"].append(now)
        self.st["fails"] = 0 if code == 0 else int(self.st.get("fails") or 0) + 1
        self.st["unhealthy_since"] = None                    # a restarted bridge gets a fresh grace period
        self.st["pilot_seen"] = None
        if self.st["incident"] is not None:
            self.st["incident"]["attempts"] += 1
        self.log(f"restart attempt {'ok' if code == 0 else 'FAILED'} (start_all exit {code})")


# ---------------------------------------------------------------- scanners (read-only)


def _ro(path: Path) -> sqlite3.Connection | None:
    if not Path(path).exists():
        return None
    try:
        return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None


def scan_daily_cap(state_db: Path, since: float) -> tuple[int, float]:
    """(count, latest updated_at) of outbox items blocked by the daily cap after `since` (watchdog alerts excluded)."""
    con = _ro(state_db)
    if con is None:
        return 0, since
    try:
        n, last = con.execute("SELECT COUNT(*), MAX(updated_at) FROM outbox WHERE status='blocked' AND reason LIKE "
                              "'daily_cap%' AND updated_at > ? AND key NOT LIKE 'notice:%'",
                              (since,)).fetchone()
        return int(n or 0), float(last or since)
    except sqlite3.Error:
        return 0, since
    finally:
        con.close()


def pilot_cap_notice_at(state_db: Path) -> float | None:
    """When the pilot last sent its own daily cap notice to the owner (zevbot.outbox, state db flag), or None."""
    con = _ro(state_db)
    if con is None:
        return None
    try:
        row = con.execute("SELECT v FROM cursor WHERE k='cap_notice_at'").fetchone()
        return float(row[0]) if row else None
    except (sqlite3.Error, ValueError):
        return None
    finally:
        con.close()


def scan_media(inbox_db: Path, since: float, window_s: float, now: float) -> tuple[int, float, str]:
    """(failures in the window newer than `since`, newest ts, last reason) for media download failures."""
    con = _ro(inbox_db)
    if con is None:
        return 0, since, ""
    try:
        rows = con.execute("SELECT ts, reason FROM attachments WHERE status='rejected' AND ts > ? AND ts > ? "
                           "ORDER BY ts", (since, now - window_s)).fetchall()
    except sqlite3.Error:
        return 0, since, ""
    finally:
        con.close()
    rows = [(ts, r) for ts, r in rows if str(r).startswith(MEDIA_FAIL_PREFIXES)]
    if not rows:
        return 0, since, ""
    return len(rows), float(rows[-1][0]), str(rows[-1][1]).split(":", 1)[0]


def check_cap_and_media(st: dict, s: dict, book: AlertBook, state_db: Path, inbox_db: Path, cap_free: bool,
                        daily_cap: int, now: float, log) -> None:
    cap = st["cap"]
    n, last = scan_daily_cap(state_db, float(cap.get("seen_until") or now - DAY_S))   # first run: last 24 h only
    if n:
        cap["seen_until"] = last
        if not cap.get("active"):
            cap.update(active=True, incident="cap-" + datetime.fromtimestamp(last).strftime("%d%b-%H%M"))
            told = pilot_cap_notice_at(state_db)
            if told is not None and 0 <= now - told < DAY_S:
                log(f"daily send cap hit ({n} blocked); the pilot already told the owner at {hhmm(told)}")
            else:
                log(f"daily send cap hit ({n} blocked); the owner is told once the cap frees")
                book.raise_("daily_cap", cap["incident"],
                            f"{P.notice_name()} hit its daily send cap ({daily_cap} messages in 24 h) at {hhmm(last)}. "
                            "Replies were blocked until it freed.", now)
    elif cap.get("active") and cap_free:
        cap["active"] = False                                # the next block opens a new episode
    m = st["media"]
    k, newest, why = scan_media(inbox_db, float(m.get("seen_until") or 0), float(s["media_burst_window_s"]), now)
    if k >= int(s["media_burst_count"]):
        m["seen_until"] = newest
        span = "hour" if int(s["media_burst_window_s"]) == 3600 else f"{int(s['media_burst_window_s'] / 60)} min"
        log(f"media download failures: {k} in the last {span} ({why})")
        book.raise_("media_burst", "media-" + datetime.fromtimestamp(newest).strftime("%d%b-%H%M"),
                    f"{P.notice_name()} could not download {k} photos/files in the last {span} ({why}). The senders were "
                    "asked to send them again.", now)


RECHECKED = ("daily_cap", "media_burst")      # alerts about a condition that can clear on its own


def recheck_conditions(st: dict, s: dict, inbox_db: Path, cap_free: bool, now: float, log,
                       upto: float | None = None) -> None:
    """First round after the watchdog was down (PC off / asleep, or a fresh state): a waiting condition alert goes out
    only if its condition is still true now. A daily cap that freed, or a media burst that left the window, while the
    watchdog was down is old news: dropped, never sent next to the 'recovered' line. (While the watchdog runs, the
    daily cap alert is still sent once the cap frees: that is when it learns the cap was hit.)"""
    keep = []
    for p in st["pending"]:
        still = True
        if p["type"] not in RECHECKED or (upto is not None and float(p.get("created") or 0) > upto):
            keep.append(p)                                   # raised while the watchdog was running again: kept
            continue
        if p["type"] == "daily_cap":
            still = not cap_free
            if not still:
                st["cap"]["active"] = False
        elif p["type"] == "media_burst":
            k, _newest, _why = scan_media(inbox_db, 0, float(s["media_burst_window_s"]), now)
            still = k >= int(s["media_burst_count"])
        if still:
            keep.append(p)
        else:
            log(f"alert {p['type']} dropped: the condition cleared while the watchdog was down")
    st["pending"] = keep


# ---------------------------------------------------------------- real-world adapters

class OutboxSender:
    """Owner alerts through the normal Outbox (same gates, pacing, rate limit and daily cap as the pilot; the
    attempt counts live in the shared state db). Opened with recover=False so the running pilot's held sends
    are never touched."""

    def __init__(self, cfg: dict, s: dict, log, state_db: Path | None = None, sleep=time.sleep, clock=time.time,
                 **outbox_kw):
        from zevbot.bridge import BridgeClient
        from zevbot.outbox import Outbox
        from zevbot.state import StateStore
        self.owner = cfg.get("owner_jid") if is_dm_jid(cfg.get("owner_jid")) else None
        self.state = StateStore(state_db, clock=clock, recover=False)
        self.outbox = Outbox(cfg, self.state, bridge=BridgeClient.from_config(cfg), log=log, clock=clock,
                             persist_held=False, **outbox_kw)   # a held alert dies with this process
        self.drain_s, self.sleep, self.log = float(s["drain_s"]), sleep, log

    def close(self) -> None:
        self.state.close()

    def cap_free(self, now: float) -> bool:
        return self.state.attempts_since(now - DAY_S) < self.outbox.user_cap()   # the slot kept for the pilot notice

    def prior(self, key: str) -> str | None:
        """Status of the outbox row an earlier run left under this key, or None."""
        row = self.state.outbox_get(key)
        return row["status"] if row else None

    def settle_stuck(self, now: float) -> dict:
        """Startup: settle watchdog alert rows a crashed earlier run left behind (the pilot's recovery never touches
        notice:watchdog:* rows, and only one watchdog runs at a time: the lock). 'sending' -> 'unknown' (it may have
        gone out: never resent), by compare-and-set; 'queued' / 'deferred' (never reached the network) -> 'blocked'
        via StateStore.settle_if_held. Only rows older than drain_s + 60 s, never this run's own. No failure note."""
        rows = self.state._read("SELECT key, status FROM outbox WHERE key LIKE 'notice:watchdog:%' AND status IN "
                                "('sending', 'queued', 'deferred') AND updated_at < ?",
                                (now - self.drain_s - 60,)).fetchall()
        out = {"unknown": 0, "blocked": 0}
        for key, status in rows:
            if status == "sending":
                with self.state._lock:
                    n = self.state.con.execute("UPDATE outbox SET status='unknown', reason='watchdog_crash_mid_send', "
                                               "updated_at=? WHERE key=? AND status='sending'", (now, key)).rowcount
                out["unknown"] += n
            elif self.state.settle_if_held(key, "blocked", "watchdog_crash_before_send"):
                out["blocked"] += 1
            self.state.mark_notified([key])
        if any(out.values()):
            self.log(f"alerts: settled rows left by a crashed run: {out['unknown']} unknown (never resent), "
                     f"{out['blocked']} never sent")
        return out

    def send(self, text: str, key: str, now: float) -> tuple[str, str]:
        if self.owner is None:
            return "refused", "no_owner"
        item = self.outbox.enqueue(self.owner, text, key, now)
        if item["status"] == "refused":
            return item["status"], item["reason"]
        res = {r["key"]: r for r in self.outbox.flush()}.get(key, {"status": "deferred", "reason": ""})
        waited = 0.0
        while res["status"] == "deferred" and waited < self.drain_s:
            self.sleep(0.5)
            waited += 0.5
            for r in self.outbox.pump():
                if r["key"] == key:
                    res = r
        if res["status"] == "deferred":                      # this process exits: settle it so no failure note fires
            self.outbox.deferred = [d for d in self.outbox.deferred if d["key"] != key]
            # only while nobody claimed it (compare-and-set), and its saved text (if any) goes too
            self.state.settle_if_held(key, "blocked", "watchdog_not_sent_in_time")
            self.state.mark_notified([key])
        return res["status"], res.get("reason", "")


def ps_exe() -> str:
    return names.getenv("ZEVBOT_POWERSHELL", default="powershell.exe")


def run_ps(script: Path, args: list[str], timeout: float) -> tuple[int, str]:
    """Output goes to a file, not a pipe: a program the script starts (the panel) inherits the handle and would
    otherwise keep this call waiting far past its timeout (M29). On a timeout only the PowerShell is ended."""
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen([ps_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
                             stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        try:
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(10)
            raise
        out.seek(0)
        return code, out.read().decode("utf-8", "replace")


def clear_stale_marker(repo: Path, log, linked_reader=None, dry_run: bool = False) -> bool:
    """bridge_data/store/LOGGED_OUT while whatsmeow's store still holds the paired device is stale (a real logout
    deletes the device row): remove it and state/needs_qr. True if something was cleared. Never logs the JID."""
    from zevbot.bridge import read_linked_account
    marker = repo / "bridge_data" / "store" / "LOGGED_OUT"
    if not marker.exists():
        return False
    jid, why = (linked_reader or read_linked_account)(repo / "bridge_data")
    if jid is None:
        return False                                         # no paired device: the marker stands
    if dry_run:
        log("DRY RUN: would clear a stale logout marker (the device store is paired)")
        return True
    for f in (marker, repo / "state" / "needs_qr"):
        try:
            f.unlink()
        except FileNotFoundError:
            pass
    log("stale logout marker cleared: the device store is paired")
    return True


def network_up(host: str = "web.whatsapp.com", port: int = 443, timeout: float = 4.0, resolve=None, connect=None) -> bool:
    """DNS resolution plus a TCP connect to the FIRST address looked up, nothing sent. One overall `timeout`:
    the connect gets what the lookup left. True only if both work."""
    import socket
    import threading
    resolve = resolve or (lambda h, p: socket.getaddrinfo(h, p, type=socket.SOCK_STREAM))

    def _connect(entry, t):
        s = socket.socket(entry[0], entry[1], entry[2])
        try:
            s.settimeout(t)
            s.connect(entry[4])
        finally:
            s.close()

    connect = connect or _connect
    box: list = []

    def work():
        try:
            box.append(resolve(host, port))
        except Exception:
            box.append(None)

    t0 = time.monotonic()
    th = threading.Thread(target=work, daemon=True)          # getaddrinfo has no timeout of its own
    th.start()
    th.join(timeout)
    if not box or not box[0]:
        return False
    try:
        connect(box[0][0], max(0.2, timeout - (time.monotonic() - t0)))
        return True
    except Exception:
        return False


def real_probe(repo: Path, host: str = "127.0.0.1", log=lambda m: None, dry_run: bool = False,
               net_fn=None, data_dir: Path | None = None) -> Probe:
    from zevbot.bridge import BridgeClient, BridgeError
    try:
        code, out = run_ps(SCRIPTS / "probe.ps1", ["-Repo", str(repo)], STEP_LIMITS_S["probe"])
        line = next((ln for ln in reversed(out.strip().splitlines()) if ln.startswith("{")), "")
        if code != 0 or not line:
            raise ValueError(f"exit 0x{code & 0xFFFFFFFF:X}")
        j = json.loads(line)
    except (subprocess.TimeoutExpired, ValueError) as e:     # a busy PC: unknown, never "down"
        log(f"probe did not answer ({type(e).__name__}): state unknown")
        return Probe(None, None, None, stop_bot=(Path(repo) / "STOP_BOT").exists())
    health = None
    if j.get("port"):
        try:
            health = BridgeClient(host, int(j["port"]), timeout=5).health()
        except (BridgeError, ValueError):
            health = None
    alive = lambda v: None if v is None else bool(v)
    p = Probe(alive(j["bridge_alive"]), alive(j["pilot_alive"]), health, bool(j["stop_bot"]), bool(j["needs_qr"]),
              bool(j.get("logged_out")) and not clear_stale_marker(repo, log, dry_run=dry_run))
    if health is not None and data_dir is not None:
        try:
            BridgeClient(host, int(j["port"]), timeout=5, data_dir=data_dir).health()
        except (BridgeError, ValueError) as e:
            p.auth_refused = str(e).startswith("health_refused:")
    if net_fn is not None and not p.bridge_healthy:          # only when something is wrong: no probe traffic otherwise
        p.net_up = bool(net_fn())
    return p


def real_restart(repo: Path, kind: str, log) -> int:
    scripts = SCRIPTS
    if kind in ("bounce", "frozen"):   # hung bridge: graceful stop of both, then a normal start; a frozen bot also
        try:                           # ignores Ctrl+C, so it is ended (-Hard) when it does not stop by itself
            hard = ["-Hard"] if kind == "frozen" else []
            code, out = run_ps(scripts / "stop_all.ps1", ["-Repo", str(repo), *hard], STEP_LIMITS_S["stop_all"])
            log(f"stop_all exit {code}")
        except subprocess.TimeoutExpired:
            log("stop_all timed out")
    try:
        code, out = run_ps(scripts / "start_all.ps1", ["-Repo", str(repo), "-NetWaitMinutes", "0",
                                                       "-WaitTimeoutSec", "120"], STEP_LIMITS_S["start_all"])
    except subprocess.TimeoutExpired:                      # counted as a failed attempt, never retried at once
        log(f"start_all timed out after {STEP_LIMITS_S['start_all']} s")
        return 124
    tail = " | ".join(ln.strip() for ln in out.strip().splitlines()[-3:])
    log(f"start_all exit {code}: {mask_text(tail)}")
    return code


def mask_text(t: str) -> str:
    import re
    t = re.sub(r"\+?\d{5,}(:\d+)?@[A-Za-z0-9.\-]+", "<jid>", t)
    return re.sub(r"\+?\d[\d \-]{7,}\d", "<num>", t)


def pid_alive(pid: int) -> bool:
    """True if a process with this PID exists. Windows: OpenProcess + GetExitCodeProcess (os.kill(pid, 0) would
    send CTRL_C_EVENT there). Elsewhere: os.kill(pid, 0)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5              # access denied: it exists
    try:
        code = wintypes.DWORD()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def slept_s() -> float:
    """Seconds the PC has spent asleep / hibernating since the last boot (0.0 when unknown). Works on Modern Standby,
    where Windows' "last wake time" stays 0: all time since boot minus the time it was awake."""
    if os.name != "nt":
        return 0.0
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetTickCount64.restype = ctypes.c_ulonglong
        awake = ctypes.c_ulonglong()                         # 100 ns units, stands still during sleep
        if not k32.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            return 0.0
        return max(0.0, k32.GetTickCount64() / 1000.0 - awake.value / 1e7)
    except Exception:
        return 0.0


def read_beat(inbox_db: Path) -> float | None:
    """The pilot's heartbeat (zevbot.jobs: meta last_alive, every 30 s from its own thread), read-only."""
    try:
        con = _ro(inbox_db)
        if con is None:
            return None
        try:
            row = con.execute("SELECT v FROM meta WHERE k='last_alive'").fetchone()
        finally:
            con.close()
        return float(row[0]) if row else None
    except (sqlite3.Error, ValueError, TypeError):
        return None


def start_backup(repo: Path, config: Path, log) -> None:
    """scripts/start_backup.ps1 starts the copy detached and returns at once."""
    try:
        code, _ = run_ps(SCRIPTS / "start_backup.ps1", ["-Repo", str(repo), "-Python", sys.executable,
                                                        "-Config", str(config)], STEP_LIMITS_S["backup_start"])
        log(f"backup start exit {code}")
    except (subprocess.TimeoutExpired, OSError) as e:
        log(f"backup did not start ({type(e).__name__})")


def check_backup(st: dict, book: AlertBook, start_fn, status_file: Path | None, now: float, log) -> None:
    """start_fn is None when the backup is off. Starts one copy a day (again after an hour when it failed); no good run for 3 days: ONE alert."""
    if start_fn is None:
        st.pop("backup", None)
        _unqueue(st, "backup_stale", log)
        return
    b = st.setdefault("backup", {})
    b.setdefault("since", now)
    try:
        d = json.loads(Path(status_file).read_text(encoding="utf-8"))
        last_ok, error = float(d.get("last_ok") or 0), str(d.get("error") or "")
    except (OSError, ValueError, TypeError, AttributeError):
        last_ok, error = 0.0, ""
    started = float(b.get("started") or 0)
    wait = DAY_S if last_ok >= started else 3600             # no good run since the last start: again in an hour
    if not 0 <= now - started < wait:
        b["started"] = now
        start_fn()
    ref = max(last_ok, float(b["since"]))
    if now - ref < BACKUP_STALE_S:
        _unqueue(st, "backup_stale", log)
        return
    from zevbot import housestyle as HS
    when = datetime.fromtimestamp(last_ok).strftime("%d %b %H:%M") if last_ok else "never"
    book.raise_("backup_stale", f"backup-{int(ref)}", HS.card(
        "⚠️", "Backup is not running",
        [(HS.ICON_NOTE, "Last good copy", when),
         (HS.ICON_PENDING, "Fix", "Check the backup drive is plugged in, then see logs\\backup.log")]
        + ([(HS.ICON_WARN, "Reason", error[:200])] if error else []),
        footer="The private folders have not been copied for 3 days"), now)


def boot_time() -> float:
    """Epoch seconds of the last boot (0.0 when unknown)."""
    try:
        if os.name == "nt":
            import ctypes
            ms = ctypes.windll.kernel32.GetTickCount64
            ms.restype = ctypes.c_ulonglong
            return time.time() - ms() / 1000.0
        return time.time() - time.monotonic()
    except Exception:
        return 0.0


class Lock:
    """One watchdog round at a time (the scheduled task also refuses a second instance). The file holds the owner's
    PID; it is stale (taken over) when that process is gone, when it was written before the last boot (a power-off
    mid-round; the PID may be reused since), or after 30 min."""

    def __init__(self, path: Path, clock=time.time, pid_alive=pid_alive, boot_time=boot_time):
        self.path, self.clock, self.held = Path(path), clock, False
        self.pid_alive, self.boot_time = pid_alive, boot_time

    def _stale(self) -> bool:
        try:
            mtime = self.path.stat().st_mtime
            pid = int(self.path.read_text(encoding="ascii").strip() or 0)
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True                                      # unreadable / no PID: an old-format or broken lock
        return (self.clock() - mtime > 1800 or mtime < self.boot_time() or not self.pid_alive(pid))

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.path.exists() and self._stale():
                self.path.unlink()
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            self.held = True
        except OSError:
            self.held = False
        return self

    def __exit__(self, *exc):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------- one round

MAIL_STALE_GRACE_S = 1800   # after the PC was off: give the sync task time to fetch before telling the owner


def check_mail_stale(st: dict, s: dict, book: AlertBook, mail_index: Path | None, now: float, log,
                     sync_state: Path | None = None) -> None:
    """Mail not synced for over mail_stale_s (24 h): ONE line to the owner per stale episode (the episode is named by
    the last sync time, so the next one after a sync is a new episode). Fresh again: a waiting alert is dropped.
    Grace: the watchdog must have seen it stale for 30 min, and the sync task (state/dc_autosync.json) must not have
    tried a fetch in the last 30 min, so a PC switched on after a long break fetches before anyone is told."""
    if mail_index is None:
        return
    from zevbot.dc.autosync import last_mail_sync
    last = last_mail_sync(mail_index)
    if last is None:
        return
    if now - last.timestamp() > float(s["mail_stale_s"]):
        episode = "mail-" + last.isoformat(timespec="minutes")
        m = st.setdefault("mail", {})
        if m.get("episode") != episode:                      # a new stale episode: its own grace
            m.update(episode=episode, stale_seen=now)
        seen = m["stale_seen"]
        attempt = None
        if sync_state is not None:
            try:
                v = json.loads(Path(sync_state).read_text(encoding="utf-8")).get("last_attempt")
                attempt = datetime.fromisoformat(v).timestamp() if v else None
            except (OSError, ValueError, TypeError, AttributeError):
                attempt = None
        if now - seen < MAIL_STALE_GRACE_S or (attempt is not None and 0 <= now - attempt < MAIL_STALE_GRACE_S):
            return
        from zevbot.dc.autosync import DUBAI
        when = last.astimezone(DUBAI)
        if book.raise_("mail_stale", "mail-" + last.isoformat(timespec="minutes"),
                       f"{P.notice_name()}: mail has not synced since {when.day} {when:%b %H:%M} (over 24 h). Document Control "
                       "answers use MASTER LOGS only until mail syncs again.", now):
            log("mail index stale over 24 h; the owner is told once")
    else:
        st["mail"] = {}
        before = len(st["pending"])
        st["pending"] = [p for p in st["pending"] if p["type"] != "mail_stale"]
        if len(st["pending"]) != before:
            log("alert mail_stale dropped (mail synced again)")


def check_mail_giveups(st: dict, s: dict, book: AlertBook, mail_index: Path | None, now: float, log) -> None:
    """The mail fetch gave up on some threads (too large / always erroring): the owner hears ONE short card per new
    give-up (the incident is the time the latest one was first given up; scripts/dc_gmail_fetch.py writes
    gmail_raw/giveups.json, counts only). When none is left (they aged out of the search windows) a waiting card is
    dropped and the next give-up is a new incident."""
    if mail_index is None:
        return
    try:
        d = json.loads((Path(mail_index).parent / "gmail_raw" / "giveups.json").read_text(encoding="utf-8"))
        count, last_new = int(d.get("count") or 0), str(d.get("last_new") or "")
    except (OSError, ValueError, TypeError, AttributeError):
        return
    if count <= 0 or not last_new:
        before = len(st["pending"])
        st["pending"] = [p for p in st["pending"] if p["type"] != "mail_giveup"]
        if len(st["pending"]) != before:
            log("alert mail_giveup dropped (nothing is given up any more)")
        return
    from zevbot import housestyle as HS
    text = HS.card("⚠️", "Mail sync incomplete",
                   [(HS.ICON_NOTE, "Not read", f"{count} mail thread{'s' * (count != 1)} could not be fetched and "
                                               "were skipped")],
                   footer="The rest of the mail is up to date. I will keep trying while they are in the search window")
    if book.raise_("mail_giveup", "giveup-" + last_new, text, now):
        log("mail fetch gave up on threads; the owner is told once")


# ---------------------------------------------------------------- silent breakage (once a day while it lasts)


def _daily(book: AlertBook, kind: str, text: str, now: float) -> None:
    """Queue `kind` unless one is waiting or one was queued / sent in the last 24 h."""
    a = book.st["alerts"].get(kind, {})
    last = max(a.get("last_sent") or 0, a.get("raised_at") or 0)
    if 0 <= now - last < DAY_S or any(p["type"] == kind for p in book.st["pending"]):
        return
    if book.raise_(kind, f"{kind}-{int(now)}", text, now):
        book.st["alerts"][kind]["raised_at"] = now


def _unqueue(st: dict, kind: str, log) -> None:
    before = len(st["pending"])
    st["pending"] = [p for p in st["pending"] if p["type"] != kind]
    if len(st["pending"]) != before:
        log(f"alert {kind} dropped (the condition cleared)")


def claude_login() -> str:
    """'ok' | 'out' | 'unknown', asked the way the bot runs Claude (every paid-API switch stripped). A missing, failed
    or slow check is 'unknown', never 'out'."""
    try:
        from channel import run_demo
        claude = shutil.which("claude")
        if not claude:
            return "unknown"
        a = run_demo.auth_fields(claude, run_demo.child_env()[0])
        if a.get("loggedIn") is False:
            return "out"
        ok = a.get("authMethod") == "claude.ai" and a.get("apiProvider") == "firstParty"
    except Exception:
        return "unknown"
    return "ok" if ok else "unknown"


def check_claude(st: dict, s: dict, book: AlertBook, check, now: float, log) -> None:
    """state["claude"] = {state, checked, since}: the panel and status.ps1 read it too."""
    if check is None:
        return
    c = st.setdefault("claude", {})
    if c.get("checked") is None or not 0 <= now - c["checked"] < float(s["claude_check_s"]):
        c.update(state=check(), checked=now)
        log(f"claude login: {c['state']}")
    from zevbot import housestyle as HS
    if c["state"] == "out":
        c.setdefault("since", now)
        _unqueue(st, "claude_ok", log)
        _daily(book, "claude_out", HS.card(
            "⚠️", "Claude is signed out on the office PC",
            [(HS.ICON_NOTE, "Not working", "AI chat answers, mail sync, cover sheets from mail and smart photo reading"),
             (HS.ICON_PENDING, "Fix", "Run claude auth login on the office PC")],
            footer="I will remind you once a day until it is signed in"), now)
    elif c["state"] == "ok" and c.get("since") is not None:
        since = c.pop("since")
        _unqueue(st, "claude_out", log)
        told = st["alerts"].get("claude_out", {})
        if (told.pop("last_sent", None) or 0) >= since:
            book.raise_("claude_ok", f"claude_ok-{int(now)}", HS.card(
                "✅", "Claude is working again",
                [(HS.ICON_NOTE, "Status", "Signed in on the office PC")],
                footer="Mail sync and AI answers carry on by themselves"), now)
        told.pop("raised_at", None)                          # the next sign-out is told at once


def check_masterlogs(st: dict, book: AlertBook, mail_index: Path | None, now: float, log) -> None:
    """zevbot.dc.sync writes masterlogs_health.json next to the mail index (sheet names only)."""
    if mail_index is None:
        return
    try:
        d = json.loads((Path(mail_index).parent / "masterlogs_health.json").read_text(encoding="utf-8"))
        bad = [(k, [str(x) for x in d.get(k) or []]) for k in ("no_sent", "no_return", "dropped")]
    except (OSError, ValueError, TypeError, AttributeError):
        return
    from zevbot import housestyle as HS
    label = {"no_sent": (HS.ICON_SUBMITTED, "No sent column"), "no_return": (HS.ICON_RETURNED, "No return column"),
             "dropped": (HS.ICON_WARN, "Far fewer dates")}
    rows = [(*label[k], ", ".join(v[:8]) + (f" and {len(v) - 8} more" if len(v) > 8 else "")) for k, v in bad if v]
    if not rows:
        _unqueue(st, "masterlogs", log)
        return
    _daily(book, "masterlogs", HS.card("⚠️", "MASTER LOGS dates are not being read", rows,
                                       footer="Check the column headers of these sheets. Date answers may be wrong"), now)


def check_disk(st: dict, s: dict, book: AlertBook, free_fn, now: float, log) -> None:
    if free_fn is None:
        return
    try:
        gb = free_fn() / (1 << 30)
    except OSError:
        return
    if gb >= float(s["disk_min_gb"]):
        _unqueue(st, "disk_low", log)
        return
    from zevbot import housestyle as HS
    drive = os.getenv("SystemDrive") or "the system drive"
    _daily(book, "disk_low", HS.card(
        "⚠️", f"Low disk space on {drive}",
        [(HS.ICON_NOTE, "Free", f"{gb:.1f} GB, under {s['disk_min_gb']} GB"),
         (HS.ICON_WARN, "Risk", "A full disk can damage the bot's databases")],
        footer="Free some space on the office PC"), now)


def run_round(st: dict, s: dict, probe_fn, restart_fn, sender_fn, log, now: float, alert_file: Path,
              state_db: Path, inbox_db: Path, daily_cap: int, dry_run: bool = False,
              needs_qr_file: Path | None = None, mail_index: Path | None = None,
              sync_state: Path | None = None, received=None, lang: str = "en", claude_fn=None,
              disk_free_fn=None, power: tuple = (0.0, 0.0), backup_fn=None,
              backup_status: Path | None = None) -> Decision:
    """probe_fn() -> Probe; restart_fn(kind) -> start_all exit code; sender_fn() -> sender (lazy: built only when
    an alert is due and the bridge is healthy). In dry_run nothing is restarted or sent (state is not saved by
    the caller either)."""
    book = AlertBook(st, s, log)
    sup = Supervisor(st, s, book, alert_file, log, dry_run=dry_run, needs_qr_file=needs_qr_file, received=received,
                     lang=lang, power=power)
    prev_beat = st.get("last_beat")
    if prev_beat is None or now - prev_beat >= float(s["gap_outage_s"]):
        st["recheck"] = now          # back after downtime: alerts raised up to this round are re-checked first
    p = probe_fn()
    if p.beat is None and p.pilot_alive:
        p.beat = read_beat(inbox_db)
    d = sup.decide(p, now)
    if p.auth_refused and not dry_run:
        sup.alert_token_refused(now)
    word = {True: "up", False: "DOWN", None: "unknown"}
    log(f"probe bridge={word[p.bridge_alive]} health={'ok' if p.bridge_healthy else p.health} "
        f"pilot={word[p.pilot_alive]} -> {d.action} {d.detail}".rstrip())
    if d.action == "restart":
        if dry_run:
            log(f"DRY RUN: would run {'stop_all.ps1 then ' if d.detail == 'bounce' else ''}start_all.ps1")
        else:
            sup.record_restart(restart_fn(d.detail), now)
    sender = None
    if p.bridge_healthy and not dry_run:
        try:
            sender = sender_fn()
        except Exception as e:  # no content in logs
            log(f"alerts: outbox unavailable ({type(e).__name__})")
    settle = getattr(sender, "settle_stuck", None)
    if settle is not None:
        try:
            settle(now)                                      # rows a crashed earlier run left mid-send
        except Exception as e:  # deliver() still never resends such a row (prior() sees 'sending')
            log(f"alerts: could not settle leftover rows this round ({type(e).__name__})")
    try:
        cap_free = sender.cap_free(now) if sender is not None else not st["cap"].get("active")
        check_cap_and_media(st, s, book, state_db, inbox_db, cap_free, daily_cap, now, log)
        check_mail_stale(st, s, book, mail_index, now, log, sync_state)
        check_mail_giveups(st, s, book, mail_index, now, log)
        check_claude(st, s, book, claude_fn, now, log)
        check_masterlogs(st, book, mail_index, now, log)
        check_disk(st, s, book, disk_free_fn, now, log)
        check_backup(st, book, None if dry_run else backup_fn, backup_status, now, log)
        if st.get("recheck") and sender is not None:         # needs the real cap state, so a working outbox
            upto = st["recheck"] if isinstance(st["recheck"], (int, float)) and st["recheck"] is not True else None
            recheck_conditions(st, s, inbox_db, cap_free, now, log, upto)
            st["recheck"] = False
        if dry_run:
            for a in st["pending"]:
                log(f"DRY RUN: would alert the owner ({a['type']}): {a['text']}")
        elif sender is not None and st["pending"]:
            book.deliver(sender, now)
        elif st["pending"]:
            log(f"{len(st['pending'])} alert(s) waiting for a healthy bridge")
    finally:
        if sender is not None and hasattr(sender, "close"):
            sender.close()
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="zevbot watchdog: one supervision round")
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument("--config", default=None)
    ap.add_argument("--clear-stale-marker", action="store_true",
                    help="only remove bridge_data/store/LOGGED_OUT (and state/needs_qr) if the device store is "
                         "paired; used by start_bridge.ps1")
    ap.add_argument("--dry-run", action="store_true", help="probe and decide only: log, restart nothing, send "
                                                           "nothing, write nothing")
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    if a.clear_stale_marker:
        clear_stale_marker(repo, print)
        return 0
    logs, state_dir = repo / "logs", repo / "state"
    log_file = logs / "watchdog.log"

    def log(msg: str) -> None:
        line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {mask_text(msg)}"
        print(line, flush=True)
        if not a.dry_run:
            try:
                logs.mkdir(parents=True, exist_ok=True)
                if log_file.exists() and log_file.stat().st_size > 2_000_000:
                    os.replace(log_file, log_file.with_suffix(".log.1"))
                with open(log_file, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    try:
        cfg = load_config(a.config or (repo / "config.local.json"))
    except (OSError, ValueError) as e:
        log(f"config problem: {e}")
        return 3
    s = settings(cfg)
    from zevbot.jobs import inbox_path
    sessions = repo / SESSIONS.name                       # = zevbot.config.SESSIONS for the real repo
    state_db = sessions / "pilot_state.db"
    inbox_db = inbox_path(cfg, sessions)
    state_file = state_dir / "watchdog.json"
    gi = (cfg.get("paths") or {}).get("gmail_index")
    from zevbot.config import resolve_repo_path
    mail_index = Path(resolve_repo_path(gi)) if gi else None
    with Lock(state_dir / "watchdog.lock") if not a.dry_run else _NoLock() as lk:
        if not lk.held:
            log("another watchdog round is running; skipping")
            return 0
        st = load_state(state_file)
        now = time.time()
        rc, beat = 0, "round failed"
        cfg_file = Path(a.config) if a.config else repo / "config.local.json"
        backup_on = isinstance(cfg.get("backup"), dict) and cfg["backup"].get("enabled") is True
        try:
            d = run_round(st, s, lambda: real_probe(repo, cfg["bridge"]["host"], log, a.dry_run,
                                             lambda: network_up(s["net_host"], int(s["net_port"]),
                                                                float(s["net_timeout_s"])),
                                             resolve_repo_path(cfg.get("bridge_data_dir", "bridge_data"))),
                          lambda kind: real_restart(repo, kind, log),
                          lambda: OutboxSender(cfg, s, log, state_db), log, now,
                          logs / "watchdog_alert.txt", state_db, inbox_db, int(cfg.get("daily_cap", 100)),
                          dry_run=a.dry_run, needs_qr_file=state_dir / "needs_qr", mail_index=mail_index,
                          sync_state=state_dir / "dc_autosync.json",
                          received=lambda a_, b_: offline_count(repo / "bridge_data" / "store" / "messages.db", a_,
                                                                b_, cfg.get("allowed_senders")),
                          lang=owner_lang(cfg), claude_fn=claude_login,
                          disk_free_fn=lambda: shutil.disk_usage((os.getenv("SystemDrive") or "") + os.sep).free,
                          power=(boot_time(), slept_s()),
                          backup_fn=(lambda: start_backup(repo, cfg_file, log)) if backup_on else None,
                          backup_status=state_dir / "backup_status.json")
            beat = f"{d.action} {d.detail}".rstrip()
        except Exception as e:  # never crash the scheduled task silently: log the type
            log(f"round failed: {type(e).__name__}: {mask_text(str(e))[:200]}")
            rc = 1
        finally:
            if not a.dry_run:                                # always: a restart already made must stay counted
                save_state(state_file, st)
                try:
                    (state_dir / "watchdog_heartbeat.txt").write_text(
                        f"{datetime.now().isoformat(timespec='seconds')} {beat}\n", encoding="ascii",
                        errors="replace")
                except OSError:
                    pass
    return rc


class _NoLock:
    held = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    sys.exit(main())
