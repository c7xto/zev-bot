# Running Zev Bot day to day (owner guide)

Zev Bot has two parts: the **bridge** (talks to WhatsApp, uses the saved session in `bridge_data\store`)
and the **pilot** (reads messages, answers). The scripts below start, watch and stop both.
All commands are run in PowerShell from the repo folder.

## 1. First time only: pairing
1. Build the bridge once: `scripts\start_bridge.ps1 -BuildOnly` (needs the MinGW gcc already set up). This always
   runs `scripts\build_bridge_patched.ps1`: newer whatsmeow plus the zevbot logout marker and the media DirectPath
   fix (patch id `zevbot-bridge-patch-v3`). Every start script refuses a bridge built any other way (no plain
   `go build`, no Docker bridge, no older v1 build), because only the patched bridge writes and clears
   `bridge_data\store\LOGGED_OUT` and downloads /o1/ media.
2. Run `scripts\start_bridge.ps1 -NoBuild`. A QR appears in the window (or `bridge_data\store\qr.png`).
   On the bot phone: WhatsApp > Linked devices > Link a device > scan within 3 minutes.
3. When it says it is connected, press Ctrl+C. The session is saved; you should not need a QR again.

## 1b. The bridge password
The bridge writes a random token to `bridge_data\store\bridge_token` at its first start (kept after that; never
logged, never in Git). Every request except `GET /api/health` must send `Authorization: Bearer <token>`; without it
the answer is 401 with the file's name in it. Browser requests (an `Origin` header) and a `Host` that is not
loopback get 403. The bot reads the file itself. Another script on this PC has to read it too:

```python
token = open(r"<repo>\bridge_data\store\bridge_token").read().strip()
headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
```

It stops web pages and programs that can only reach the port; a program running as your Windows user can read the
file. To change the token, stop everything, delete the file and start again.

**If the file is changed or deleted while the bridge runs**, the bot treats the bridge as down (nothing is sent) and
the watchdog writes `logs\watchdog_alert.txt`. Stop and start the bot.

**Upgrading from a bridge without the password** (`...patch-v2`). Build to a second file first, so a failed build or
a PC restart in between leaves the old bot working:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_bridge_patched.ps1 -Exe "$PWD\bin\whatsapp-bridge.new.exe"
New-Item STOP_BOT          # or the watchdog starts the bot again during the swap
powershell -ExecutionPolicy Bypass -File scripts\stop_all.ps1
Move-Item -Force bin\whatsapp-bridge.new.exe bin\whatsapp-bridge.exe
Remove-Item STOP_BOT
powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1
```

Run it from the repo folder, and go on only if the build ends with `built ...`. Between merging and the swap the
start scripts refuse the older binary and say so, so do not restart the PC in between. A new bot with a
still-running old bridge keeps working, and logs "the running bridge has no password".

## 2. Start, stop, check
| What | Command |
|---|---|
| Start everything | `scripts\start_all.ps1` |
| Check state | `scripts\status.ps1` |
| Stop (gentle) | `scripts\stop_all.ps1` (add `-Hard` only if something refuses to stop) |
| **Stop at once, and keep it stopped** | `New-Item STOP_BOT` (re-allow with `Remove-Item STOP_BOT`) |

`STOP_BOT` makes the pilot stop answering and makes `start_all` and the watchdog refuse to start anything.
`stop_all.ps1` alone only stops the programs; the watchdog would bring them back. To keep the bot off, create
`STOP_BOT` first, then run `stop_all.ps1`. Add `-DryRun` to any script to see what it would do without doing it.
Logs are in `logs\bridge.log` and `logs\pilot.log` (each pilot line starts with the date and time). `status.ps1` shows them with phone numbers hidden.

`status.ps1`, `python -m zevbot.pilot --status` and `--review` only read: they are safe while the bot runs.
Only one bot can run at a time; a second `python -m zevbot.pilot` exits at once.

### Backup of the private folders (off until you set it up)
- First time: `python scripts\backup_private.py --target G:\ --init` (add `--dry-run` to see the counts first).
  It copies `zevbot-private` and `zevbot-state` into `G:\zevbot-backup` (plain copy, no password, checked by hash),
  and the bot's settings file `config.local.json` (that one file only, never session or login files).
- Later: the same without `--init`; `--verify` checks the whole copy. Deletions follow the source; more than 10%
  at once needs `--allow-delete`.
- Daily by itself: in `config.local.json` set `"backup": {"enabled": true, "target": "G:\\"}`. The watchdog starts
  it once a day (`logs\backup.log`) and tells the owner if there has been no good copy for 3 days.

## 3. Starting by itself (install it: without it a PC restart leaves the bot down)
`scripts\install_autostart.ps1` shows exactly what it will create and asks you to type YES. It makes two
tasks for your Windows user, no admin needed, running only while you are logged in:
- **ZevBot-Start**: starts the bot 30 seconds after you log in.
- **ZevBot-Watchdog**: every 5 minutes restarts whatever has died (bridge first, then pilot), with backoff
  (5, 10, 20 min). After 4 restarts in 2 hours it gives up and writes `logs\watchdog_alert.txt`
  (fix the cause, then delete that file). The owner gets ONE WhatsApp line per outage ("back after an outage",
  "gave up"), plus one when the daily send cap was hit and one for a burst of media download failures.
  Details: [WATCHDOG.md](WATCHDOG.md). Its last check is in `state\watchdog_heartbeat.txt`, its log in `logs\watchdog.log`.

`start_all.ps1` and `status.ps1` print `autostart: WARNING ...` while these tasks are missing.

Remove them with `scripts\uninstall_autostart.ps1`. That does not stop a bot that is running.

## 4. When the PC is turned off and on
- While the PC is off or asleep **the bot is down and answers nothing**. Windows sleep pauses it too.
  Set the PC to never sleep while plugged in if you want it always available (the scripts do not change power settings).
- Messages people send meanwhile are not lost: WhatsApp holds them and delivers them when the bridge
  reconnects. The pilot answers those up to `jobs.missed_hard_limit_days` (14) old; anything older gets one short
  note instead of an answer. `max_message_age_s` (600 s) applies only to messages that arrive while the bot runs and the
  bridge is on WhatsApp; if one is dropped by that rule the owner gets an "Old message not handled" card.
- After the PC starts and you log in, the start task (or you, with `start_all.ps1`) brings it back using the
  saved session. No QR is needed.

## 5. If WhatsApp logs the session out
Symptoms: `status.ps1` shows `needs QR flag: YES`, `bridge_data\store\LOGGED_OUT` exists, or the start log says
"session logged out: QR needed". The watchdog will not keep retrying. (`logged_in=False` on its own is usually a
dropped connection that whatsmeow reconnects by itself; it is not a logout.) To fix:
1. `scripts\stop_all.ps1` (if anything is running).
2. `scripts\start_bridge.ps1 -NoBuild` and scan the QR as in section 1, then Ctrl+C. (It refuses an unpatched
   binary; then run it once without `-NoBuild`, which rebuilds the patched bridge.) A successful pairing removes
   `bridge_data\store\LOGGED_OUT` and `state\needs_qr`; a marker left while the device store is paired is removed
   as stale before the bridge starts.
3. `scripts\start_all.ps1`.

## 5b. The morning submittal digest (off until you turn it on)
One WhatsApp message to the owner at a set time, saying what changed in the submittals since yesterday: what came back
from the consultant, new submittals and revisions, items re-issued after a withdrawal, items newly over 14 days,
places where the mail is ahead of MASTER LOGS, and oddities in the log itself (for example one reference number holding
two different items). **When nothing changed, nothing is sent.** Design: [PHASE2_SUBMITTALS.md](PHASE2_SUBMITTALS.md).

To turn it on, add this to `config.local.json` (the example is in `config.example.json`):
```json
"digest": {"enabled": true, "time": "07:30", "overdue_days": 14, "max_late_hours": 12,
           "language": "en", "min_cap_headroom": 5}
```
It goes to the owner only (`owner_jid`, which must also be in `allowed_recipients`); no other recipient can be set. `language` is `en` or `ar`. Restart the
pilot (`scripts\stop_all.ps1`, `scripts\start_all.ps1`) for the setting to take effect.

- **When the PC was off at 07:30:** the first check after the bot is back (it runs at start and every 5 minutes)
  sends the digest late, **once**, up to `max_late_hours` (12) after the set time. After that the day is skipped and
  tomorrow's message covers both days. Restarting the bot never sends it a second time.
- **It counts as one send** against the daily cap and goes through the same pacing and rate limit as every reply. It
  waits while fewer than `min_cap_headroom` (5) sends are left in the 24 hours, so replies are not starved, and it is
  retried (every 10 minutes, 4 tries) when the bridge is still reconnecting.
- **While `SEND_ENABLED` is false or `DRY_RUN` is true** it is only written to `out\dry_run.jsonl`, like every reply.
- **After the digest, reply LIST** to get the full detail in one message (it stays available for 24 hours, until you
  ask something else).
- Its state (yesterday's snapshot, which day was handled) is `dc_digest.json` in the bot's state folder
  (`.sessions`, not in Git). Deleting it makes the next digest a first one (standing numbers only). Nothing in MASTER
  LOGS or the Gmail index is ever changed.

## 6. Other things you may see
- "port <n> is in use ... not starting": something else holds the bridge port (`bridge.port`, default 8080). Run `status.ps1`; do not start a second bridge.
- "bridge did not report connected within N s": the bridge is running but WhatsApp is not reachable (internet?).
  The pilot is not started until it is connected; the watchdog will not double-start the bridge.
- Never run two copies: the scripts refuse if the recorded process is still alive.
