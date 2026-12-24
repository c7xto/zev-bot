# Watchdog: the bot comes back by itself, the owner hears about it once

Code: `zevbot/watchdog.py` (policy, alerts), `scripts/watchdog.ps1` (wrapper the scheduled task runs),
`scripts/probe.ps1` (read-only process check). Tests: `tests/zevbot/test_watchdog.py`, `tests/test_boot_scripts.py`.

## Why it exists (incident 13 Nov 2026)
At 08:44 the PC was powered off from the Start menu (System log: User32 1074, Kernel-Power 109). It booted at
09:12 and the user logged on, but the bridge and the pilot stayed down until `start_all.ps1` was run by hand at
09:46. **Root cause:** the boot-resume work had added `scripts\install_autostart.ps1` (tasks `ZevBot-Start` at
logon and `ZevBot-Watchdog` every 5 min), but the tasks had never been installed, and nothing said so. The old
watchdog also only wrote `logs\watchdog_alert.txt`, so even an installed watchdog would have told nobody.
It was not a crash: `pilot.log` and `bridge.log` simply stop at the shutdown with no error.

## What one round does (every 5 minutes)
1. **Probe.** `probe.ps1` reads `state\pids.json` and checks each PID with the exact path / command checks that
   `start_all` uses (never a name pattern). The bridge health comes from `GET /api/health`.
2. **Decide.**
   | Situation | Action |
   |---|---|
   | `STOP_BOT` present | nothing (an intended stop is not an outage) |
   | all healthy | nothing; an open incident closes with one **recovered** alert |
   | logged out: `state\needs_qr`, or `bridge_data\store\LOGGED_OUT` (see below) | bridge never restarted; the watchdog writes `state\needs_qr`; one **gave up** alert ("scan the QR"); a dead pilot is still restarted while the bridge process runs |
   | `logged_in=false` without that signal, for any length of time (e.g. a 503 stream error) | a connection problem: grace, then a bounce with backoff and give-up. whatsmeow clears the flag on any stream error |
   | internet down (probe: DNS + TCP to `web.whatsapp.com:443`, nothing sent; `net_host`, `net_port`, `net_timeout_s`) while something is wrong | **net_wait**: no restart, nothing counted toward the give-up, no alert file; "network down, waiting" logged at most every 30 min (`net_log_s`). A bridge that is alive and still inside its 15 min grace opens no incident (a short blip stays silent). When the network is back the restart budget is fresh and the bot is restarted once; one **recovered** card ("the internet was down", times and counts only). A give-up caused by the outage clears its own `watchdog_alert.txt`; a give-up made with the network up still needs a human |
   | bridge or pilot process dead | `start_all.ps1` (starts only what is dead, bridge first, never a second copy) |
   | bridge alive but not connected | wait 15 min (whatsmeow reconnects by itself), then `stop_all` + `start_all` |
   | no round for 30 min while the bot was fine, and Windows booted or slept in that time | the PC was off or asleep: an incident from the last round. With the PC on (blocked rounds) it is only logged |
   | bot alive, bridge healthy, heartbeat silent for 20 min while watched | frozen: `stop_all -Hard` + `start_all` |
   | the probe does not answer | unknown: nothing is restarted, nothing is recorded |
   | no round for 30 min (sleep / power-off) | an earlier "not connected" observation is forgotten: a fresh grace period |
   **The logout signal.** `bridge_data\store\LOGGED_OUT` is written by the patched bridge
   (`scripts\bridge_patch\zevbot_logged_out.go`, added by `scripts\build_bridge_patched.ps1`) in exactly two places:
   whatsmeow's `*events.LoggedOut` handler, and a QR pairing request (only reached when the device store has no ID).
   It is removed, together with `state\needs_qr`, on a successful pairing, on `*events.Connected` with a device ID,
   and at bridge startup when the device store has an ID. A marker older than the running bridge process is stale
   and ignored; a marker while whatsmeow's store still holds the paired device is stale and removed (by
   `start_bridge.ps1` before it starts the bridge, and by the watchdog's probe). Every build goes through
   `build_bridge_patched.ps1`, which fails if a patch target or patch file is missing and checks the built binary
   for the patch id `zevbot-bridge-patch-v3` (v3 = v2 plus the API password; v2 = logout marker + media DirectPath, bumped so a v1 build is
   refused too); `start_bridge.ps1` and `start_all` refuse a binary without it, and
   the Docker bridge (unpatched upstream image) is disabled. Nothing else is a logout: not `logged_in=false`
   (cleared by whatsmeow on any stream error), not log text (the startup "not logged in (scan the QR code to pair)"
   notice also prints on a paired bridge when a stream error hits right after start). `start_all` follows the same
   rule: during a start, `logged_in=false` means keep waiting; only the marker stops the bridge and writes
   `state\needs_qr`.
   **Media download (I1).** The same build makes `/api/download_bytes` use the message's real DirectPath, read from
   its stored `raw_proto` (`scripts\bridge_patch\whatsmeow\zevbot_media.go`); the path rebuilt from the CDN URL is
   used only when there is no raw_proto. Upstream's rebuilt path made /o1/ media fail with 403 and a 45 s media
   retry wait.
3. **Backoff and give-up.** Each restart attempt is stamped. Attempt *k* within 2 h waits 5 x 2^(k-1) minutes after
   the previous one (5, 10, 20 min). After **4 attempts in 2 h, or 4 failed attempts in a row**, it gives up:
   no more restarts, `logs\watchdog_alert.txt` is written, one **gave up** alert is queued. It restarts again only
   when you delete that file, or when the bot is found healthy (fixed by hand). A bridge restart is one WhatsApp
   reconnect, so this caps reconnects at 4 per 2 h, never a storm. `start_all` exit 6 (another start holds the
   lock, e.g. the logon task) and exit 2 (STOP_BOT) are not counted as attempts. The watchdog starts `start_all` with
   `-NetWaitMinutes 0` (it has just probed the network); at boot `start_all` itself waits up to 10 min for it
   (`boot.net_wait_min`), then starts anyway, and re-checks STOP_BOT after the wait.
4. **Scan.** Outbox items `blocked` by the daily cap (`daily_cap%` in `.sessions\pilot_state.db`, read-only) and
   media download failures in the inbox (`attachments` rejected with `download_*`, `no_bridge_client`,
   `write_failed*`; policy refusals such as `too_large` do not count), counted per hour: 3 or more in the last
   hour = one alert (`media_burst_count`, `media_burst_window_s` 3600). The cap scan stays quiet when the pilot
   already sent its own cap notice (state db flag `cap_notice_at`, docs/PILOT.md): one owner message per cap
   window.
5. **Alert** the owner (see below).

## Owner alerts
One short WhatsApp line to `owner_jid` (config.local.json) and nobody else, per event type per incident:

| Type | When | Cooldown |
|---|---|---|
| `recovered` | the bot is healthy again after an incident (says from when to when, and why) | 1 h |
| `gave_up` | restart budget used up, or WhatsApp logged out | 6 h |
| `daily_cap` | the daily send cap blocked replies and the pilot did not tell the owner itself; sent once the cap has room again | 12 h |
| `media_burst` | 3+ media download failures in the last hour | 6 h |

- Alerts go through the normal `Outbox`: every gate (kill switch, allowed recipients, bridge health, linked
  account), pacing, the rate limits and the daily cap apply. Counters are shared with the pilot through the state db.
  Caps and pacing were not changed.
- An alert waits in `state\watchdog.json` until the bridge is healthy and the cap has room. While the cap is full it
  is only written to `logs\watchdog.log`; it goes out once when the cap frees.
- A `recovered` alert replaces an unsent `gave_up` of the same incident: one message per outage.
- Idempotency keys start with `notice:watchdog:`, so the pilot never sends a "may not have arrived" note about them.
  A send whose outcome is uncertain is never repeated. A send still held by pacing after 30 s is settled as blocked
  and retried next round with a new key.
- **After downtime** (the first round after the PC was off or asleep, or a fresh state) a waiting `daily_cap` or
  `media_burst` alert raised up to that round is re-checked before it goes out: if the cap has room again, or the failures left the hour
  window, it is dropped (logged), never sent next to the `recovered` line. The re-check waits for a round with a
  working outbox (it needs the real cap state); an alert raised in a later round is not re-checked. While the
  watchdog keeps running, a `daily_cap` alert is still sent once the cap frees.
- **A crash mid-send** is settled on the next run (`OutboxSender.settle_stuck`, rows older than `drain_s` + 60 s only):
  a `notice:watchdog:*` row left `sending` becomes `unknown` by compare-and-set and is never resent; a row left
  `queued` / `deferred` is settled `blocked` (`StateStore.settle_if_held`). Before each send the outbox row behind
  the next key is checked: already `sent` = delivered (the crash came after the send, before the state was saved),
  `sending` / `unknown` = dropped, anything else never went out and the alert is sent once under a fresh key.
- The watchdog opens the shared state db with `StateStore(recover=False)`: it never runs the pilot's restart
  recovery, which would mark the running pilot's held sends as failed.
- Limits: while the bridge itself is down or logged out nothing can be sent; the alert reaches the owner when
  sending works again (as part of the single `recovered` line). While the PC is off nothing runs at all.

## Install (the coordinator does this after review)
```powershell
scripts\install_autostart.ps1 -DryRun   # shows the two tasks
scripts\install_autostart.ps1           # type YES
Get-ScheduledTask -TaskName ZevBot-*  # check
```
- `ZevBot-Start`: at logon (30 s delay) runs `start_all.ps1`.
- `ZevBot-Watchdog`: every 5 minutes runs `watchdog.ps1`; survives reboots (the repetition continues after boot,
  "start when available" catches missed runs). Both run only while the user is logged on, limited rights, no admin.
- `start_all.ps1` and `status.ps1` now print `autostart: WARNING missing or disabled ...` when either task is
  missing, so the 13 Nov gap cannot go unnoticed again.
- Remove: `scripts\uninstall_autostart.ps1`.

## Check and test
- `scripts\watchdog.ps1 -DryRun`: probes for real (read-only) and logs what it would do; restarts nothing, sends
  nothing, writes nothing. Safe against the live bot.
- `state\watchdog.lock` holds the PID of the running round; a lock whose process is gone, or written before the
  last boot (power-off mid-round), is taken over at once.
- `logs\watchdog.log`: one block per round, phone numbers masked. `state\watchdog_heartbeat.txt`: last round.
- Settings (optional, `config.local.json`): `"watchdog": {"max_restarts": 4, "restart_window_s": 7200,
  "backoff_base_s": 300, "unhealthy_grace_s": 900, "gap_outage_s": 1800, "cooldown_s": {"recovered": 3600}}`.

## Back-online message

One message to the owner when an outage closes: `✅ *Zev Bot is back online*`, the offline window and its length
("Offline 00:18 – 09:13 (8 h 55 min)"; with the dates when it spans midnight), the cause, and how many messages from
allowed senders reached the bridge meanwhile ("3 messages came in while it was offline; they are being answered
now"; a count only, read-only from bridge_data/store/messages.db, omitted when unreadable). Arabic when the owner's
`people` entry says `language: ar`.

