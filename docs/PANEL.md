# Control panel (owner guide)

Status: in use with the live bot. Its tests use a synthetic config and temp folders only.

The control panel is a small web page that runs **on this PC only**. It lets an owner manage the bot
in a browser, without a developer: who may talk to the bot, approvals, taught rules, the sending
switches, and a big Stop button.

## First install

The panel changes settings of an existing config. To create `config.local.json` in the first place, run the setup wizard: `python -m zevbot.setup` (see [QUICKSTART.md](QUICKSTART.md)).

## Starting it

```
powershell -ExecutionPolicy Bypass -File scripts\start_panel.ps1
```

Then open **http://127.0.0.1:8095/** in a browser on this PC. (Port: `panel.port` in
`config.local.json`, default 8095.) To run it in a terminal window instead:
`python -m zevbot.panel` (stop with Ctrl+C).

The panel can run while the bot is off. Once the boot scripts start it, it comes up with the bot.

## First time: set the password
The first visit asks for a new password (at least 10 characters, typed twice). It is stored only as a
salted PBKDF2-SHA256 hash in the panel state folder (`panel.state_dir`, default
`..\zevbot-state\panel\`, outside Git). There is no "forgot password": to reset it, stop the panel,
delete `password.json` from that folder and open the page again.

After **5 wrong passwords** the panel locks for **15 minutes**. After **30 minutes without use**
you are logged out.

## The pages

The menu has three groups: Now (Dashboard, Brain, Lessons), Control (Control, People, Approvals) and History (Files, Rules,
Settings, Activity log). *Bot brain page* opens a separate page that holds counts only.

**Dashboard**: is the bot program running (from the boot scripts' `state\pids.json`), is WhatsApp
connected and logged in (asks the local bridge), sending mode (test or real), today's counts
(messages received, replies sent, test replies, deliveries to check). The big **Stop the bot**
button creates the `STOP_BOT` file: nothing is sent until you press **Start the bot** again. This
works immediately, no restart needed. A **Restart the bot** button appears only when the boot scripts
and their PID file are present.

**Brain**: a live picture of the bot's parts and how the local AI answered lately. It only reads.

**Control**: the Control board. Each ability on or off, sending limits and pacing, approval timers, voice, chat model and mail
settings. Each row says whether it applies at once or needs a restart; guarded ones ask for a word. *Undo* puts back the last
change made anywhere in the panel.

**People**: everyone the bot knows, with name, number (hidden, last 3 digits only), role, language, access and reply mode
(*Normal*, *Commands only* or *Silent*; it applies within seconds).
- *Add a person*: name, number (UAE numbers may be typed as `050 123 4567`, `+971 50 123 4567`
  or `00971...`; other countries need `+` and the country code), role, language. The person can then
  message the bot and receive replies.
- *Edit*: change name, role, language or number.
- *Disable*: the person stays in the list but the bot ignores them and never messages them.
  *Enable* gives access back.
- *Remove*: deletes the person, their role and their access.
- More than one owner is fine. The panel will not let you remove, disable or demote the last
  active owner, or remove, disable, renumber or demote the person who is currently the CM or RE. Change the approver first.
- One exception: a person who is both the current CM and the current RE can change their own number; both roles move
  with the name and signature, after you type `CHANGE`. Demoting them stays blocked.
- A changed number takes its rights along; a removed or demoted person loses the approval rights.

**Approvals**: the gate pass approval settings: on/off, mode (test or LIVE), the CM and RE numbers
(hidden) and the timers. Changing the CM or RE needs you to type `CHANGE`; switching to LIVE needs
`LIVE`. The page also lists the pending passes and how long they have waited. A new CM or RE never keeps the old
person's name or signature: the page says when a signature image is missing, and passes stop at that step until one is added to
the config. A new CM or RE must also be in People
with role `approver` so the bot accepts their messages.

**Lessons**: corrections owners and admins made to document control answers, files and cover sheets
([BRAIN_LESSONS.md](BRAIN_LESSONS.md)), masked, newest first. *Approve*, *Reject* or *Delete* each one.

**Files**: what the file index knows about the server folders and mail attachments: counts, last crawl, errors, recent arrivals,
and a look-up by reference. It only reads.

**Rules**: suggestions from people who may not teach the bot ("from now on...").
*Approve* records the rule for that person as if an owner taught it; *Reject* drops it. Rules about
roles, recipients, approvals, settings and similar protected areas are refused. You can also remove
a person's rule and edit the banned-phrases list (one phrase per line; the bot removes these from
every reply).

**Settings**: *Sending enabled* (`SEND_ENABLED`) and *Test mode* (`DRY_RUN`). Real messages go out
only when sending is enabled AND test mode is off; allowing that needs you to type `SEND`. Also
the rate limit and the daily cap.

**Activity log**: every change made in the panel, newest first: when, which panel session, what.
Numbers show only their last 4 digits.

## What needs a bot restart
The bot reads `config.local.json` when it starts. After changing **people, approvals or settings**
the panel shows "Restart the bot to apply". Restart with the boot scripts (or the Restart button if
shown). **No restart needed** for: reply modes, the Stop/Start button, rule approvals, removed rules and banned
phrases (the bot reads those files as it works).

## How to stop the panel
Close it with Task Manager (the python process whose PID is `panel` in `state\pids.json`), or press
Ctrl+C if it runs in a terminal. Stopping the panel does not stop the bot.

## Safety
- Listens on `127.0.0.1` only; any other address is refused. Requests whose Host header is not
  `127.0.0.1:<port>` or `localhost:<port>` are refused (blocks DNS-rebinding tricks from websites).
- Session cookie is HttpOnly and SameSite=Strict; every change needs a per-session security token
  (CSRF) and must come from the panel's own page. Strict Content-Security-Policy, no framing, no
  caching, no directory listing; the browser never sends file paths.
- Every config change is validated, written atomically (temp file then replace) and a dated backup
  of the previous file is kept (last 20, in `<state_dir>\backups\`, outside Git). Backups hold full
  numbers: keep that folder private.
- The pages never show a number in full; the audit log stores only the last 4 digits.
- Anyone who can log in to this Windows account and knows the panel password can use the panel. The
  very first visit sets the password, so open it yourself right after the first start.

## Limits
- **The second admin cannot use it from another device** (phone or laptop) without extra setup: the panel is
  deliberately reachable only from this PC. Remote access would need a secure tunnel or remote
  desktop to this PC; do not change the panel to listen on the network.
- One shared panel password (no per-person panel accounts); the activity log records the session,
  not the person.
- The panel does not start or stop the bridge itself (only the Restart button through the boot
  scripts, when present).
