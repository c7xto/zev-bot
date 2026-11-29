"""The closeout reminder run: every N days (default 3) at HH:MM (default 09:00) Dubai time, ONE message per recipient with a
compact list of the open items.

Off unless `closeouts.reminders_enabled` is true, and it sends only to `closeouts.reminder_jids` (default empty: nothing is ever
sent; a new recipient needs the owner's written OK). It goes through the normal Outbox (every gate, pacing, rate limit, the daily
cap) with the idempotency key `notice:closeout:<date>:<recipient hash>`, so a restart or a second tick never repeats a run. A
closed item is never in the list; with no open item nothing is sent. The state (last run date) lives in the tracker's file.
"""
from __future__ import annotations

import datetime as _dt
import threading
import time

from zevbot.closeouts import commands as C
from zevbot.closeouts import rules as R
from zevbot.closeouts.tracker import Tracker, settings
from zevbot.config import is_dm_jid, mask_id
from zevbot.messages import msg


DELIVERED = ("sent", "dry_run", "unknown", "sending", "deferred", "queued")   # reached the transport, or waits in the outbox


class ReminderJob:
    def __init__(self, cfg: dict, outbox, tracker: Tracker, clock=time.time, log=None):
        self.s = settings(cfg)
        self.outbox = outbox
        self.tracker = tracker
        self.clock = clock
        self.log = log or (lambda m: None)
        self.recipients = [j for j in self.s["reminder_jids"] if is_dm_jid(j)]
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.s["reminders_enabled"] and bool(self.recipients)

    def due(self, now: float) -> bool:
        """True when this run is due: past HH:MM today, and none ran in the last N days."""
        local = R.to_dubai(now)
        if local < _dt.datetime.combine(local.date(), self.s["reminder_time"], R.DUBAI):
            return False
        data = self.tracker.store.load()
        rem = data.get("reminder") or {}
        if now < float(rem.get("next_try") or 0):
            return False
        last = rem.get("last_run")
        if last:
            try:
                if (local.date() - _dt.date.fromisoformat(last)).days < self.s["reminder_every_days"]:
                    return False
            except ValueError:
                pass
        return True

    def tick(self, now: float | None = None) -> list[dict]:
        if not self.enabled:
            return []
        now = self.clock() if now is None else now
        with self._lock:
            if self.outbox.kill() or not self.due(now):
                return []
            local = R.to_dubai(now)
            today = local.date()
            # an item opened today waits for the next run: a reminder is for what has been open for a while
            items = [it for it in self.tracker.open_items() if R.to_dubai(it["opened_at"]).date() < today]
            if not items:
                return []
            due_at = _dt.datetime.combine(today, self.s["reminder_time"], R.DUBAI)
            if local - due_at > _dt.timedelta(hours=self.s["max_late_hours"]):
                self._record(last_run=today.isoformat(), next_try=0, outcome="missed")     # PC off at 09:00: this run is skipped
                self.log(f"closeouts: reminder {today.isoformat()} missed (PC was off), the next run is in {self.s['reminder_every_days']} days")
                return []
            headroom = self.s["min_cap_headroom"]
            if self.outbox.daily_cap - self.outbox.state.attempts_since(now - 24 * 3600) <= headroom + len(self.recipients):
                self._record(next_try=now + 900)
                self.log("closeouts: reminder waiting, the daily send cap has no room left for it")
                return []
            tries = int((self.tracker.store.load().get("reminder") or {}).get("tries") or 0)
            out, queued, keys, done = [], 0, set(), 0
            for jid in self.recipients:
                text = self.text(items, now)
                key = f"notice:closeout:{today.isoformat()}:{self.outbox.state.hid(jid)[:12]}" + (f":{tries}" if tries else "")
                item = self.outbox.enqueue(jid, text, key, now)
                if item["status"] == "queued":
                    queued += 1
                    keys.add(key)
                elif item.get("reason") == "duplicate_key":
                    done += 1                          # this run was already queued (a restart between enqueue and the save): done
                else:
                    self.log(f"closeouts: reminder to {mask_id(jid)} refused ({item.get('reason')})")
            if queued:
                out = self.outbox.flush()
            delivered = [r for r in out if r.get("key") in keys and r.get("status") in DELIVERED]
            seen = {r.get("key") for r in delivered}
            for key in keys - {r.get("key") for r in out}:
                # another thread's flush sent it between our enqueue and our flush: the outbox row is the truth (as the digest does)
                row = (self.outbox.item_state(key)[0] if hasattr(self.outbox, "item_state") else None) or {}
                if row.get("status") in DELIVERED and key not in seen:
                    delivered.append({"key": key, "status": row["status"]})
            if delivered or done:
                self._record(last_run=today.isoformat(), next_try=0, tries=0, open_items=len(items))
                self.log(f"closeouts: reminder run {today.isoformat()} sent to {len(delivered) + done} recipient(s), {len(items)} open item(s)")
            else:
                # refused, blocked (the bridge is down) or failed before the transport: not a run, try again in an hour under a new key
                self._record(next_try=now + 3600, tries=tries + 1 if queued else tries)
                self.log("closeouts: reminder not delivered, will try again")
            return out

    def _record(self, **kw) -> None:
        with self.tracker.store.lock:          # one read-modify-write: an add / close on another thread is never overwritten
            data = self.tracker.store.load()
            rem = dict(data.get("reminder") or {})
            rem.update(kw)
            data["reminder"] = rem
            self.tracker.store.save(data)

    def text(self, items: list[dict], now: float) -> str:
        """One compact message: the header with the count, then the list (cut to max_items, then '+N')."""
        lang = self.s["language"]
        body = C.list_text(items, now, lang, self.s["max_items"])
        head = msg("closeout.reminder_head", lang)
        text = f"{head}\n{body}"
        limit = int(getattr(self.outbox, "max_chars", 1000))
        while len(text) > limit and "\n" in text:        # cut at a line boundary: never half an item with an open *
            text = text.rsplit("\n", 1)[0]
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
