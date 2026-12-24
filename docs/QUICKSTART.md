# Quick start: a WhatsApp chatbot powered by your own Claude

Zev Bot links to a WhatsApp number and answers the people you allow, using the `claude` command-line program on **your
own Claude subscription**. There is no paid API and no key: if `claude` is logged in with an API key instead of a
subscription, the bot refuses to answer.

Out of the box it is a general assistant: ask it anything, in any language, and it answers in short plain WhatsApp
messages and remembers the recent conversation. Everything else (gate passes, document control, file index, mail, HSE,
voice notes) is an optional module that is **off** until you turn it on (last section).

## 1. What you need

- A computer that stays on while the bot should answer (Windows 10/11; Linux is possible, see the note at the end).
- **A WhatsApp number for the bot** that you can scan a QR code with (a second SIM, a spare phone or WhatsApp Business).
  The bot ignores messages sent from its own account, so you write to it from your normal number.
- Python 3.10 or newer.
- The `claude` CLI, installed and signed in with a Claude subscription (Pro or Max).
- Git, [Go](https://go.dev/dl/) and a C compiler (gcc) to build the WhatsApp bridge once.

## 2. Install

```
git clone <this repository>
cd <the folder>
git submodule update --init --recursive
copy config.example.json config.local.json        (Linux / macOS: cp config.example.json config.local.json)
```

`config.local.json` is your private config. It is never committed. The settings in `config.example.json` already make a
general chatbot that only **pretends to send** (dry run) until you say otherwise.

**Faster: run the setup wizard** instead of copying the file and editing it by hand (it also does step 5):

```
python -m zevbot.setup
```

It asks for your number(s), the chat mode (general chatbot is the default) and which optional modules to switch on (each
yes/no, default no; for mail the IMAP host, user name and folders, never the password: set the environment variable
`ZEVBOT_IMAP_PASSWORD`). It then checks Python, the `claude` CLI and its login, the bridge program and the bridge port, and only
reports. It never overwrites an existing `config.local.json` unless you pass `--force` (the old file is saved to a backup
first). For scripts: `python -m zevbot.setup --yes --number 15551234567`. Running in Docker instead? See [DOCKER.md](DOCKER.md).

## 3. Sign in to Claude

```
claude auth login
claude auth status
```

`claude auth status` must show a `claude.ai` login (a subscription), not an API key. Do not set `ANTHROPIC_API_KEY`;
the bot strips it from the environment of every call and stops if a paid source is detected.

## 4. Pair WhatsApp (scan a QR code once)

Windows (PowerShell, from the repo folder):

```
scripts\start_bridge.ps1 -BuildOnly      # builds the bridge once (needs Go and gcc)
scripts\start_bridge.ps1 -NoBuild        # shows a QR code
```

On the bot's phone: WhatsApp > Settings > Linked devices > Link a device, then scan the QR code within 3 minutes (it
is also saved as `bridge_data\store\qr.png`). When the window says it is connected, press Ctrl+C. The session is saved
in `bridge_data/`, so you do not need the QR again.

## 5. Set your number

(Skip this if you ran the setup wizard.) Open `config.local.json` and replace the placeholder numbers. A number is written as digits only (country code first,
no `+`) followed by `@s.whatsapp.net`, for example `15551234567@s.whatsapp.net`.

| Key | Put |
|---|---|
| `bot_account_jid` | the number of the **bot's** WhatsApp account |
| `owner_jid` | your own number |
| `allowed_senders` | the numbers the bot may answer, yours first. Anyone not listed is ignored |
| `allowed_recipients` | the same numbers: the bot only ever sends to these |
| `roles` | optional. Your number as `"owner"`; a friend you add to `allowed_senders` needs no entry (`default_role` is `director`, which may chat) |

Everyone in `allowed_senders` has their own private conversation; people never see each other's messages.

## 6. Start it and talk to it

Windows:

```
scripts\start_all.ps1        # bridge + pilot (+ the local control panel); scripts\status.ps1 shows the state
```

Linux / macOS: `scripts/start_all.sh` (see the note at the end).

From your own phone, send the bot a message ("hi", "what is the capital of France?", "help me write a polite message
to my landlord", or the same in Arabic). While `DRY_RUN` is `true` nothing leaves your computer: the replies it would
send are written to `out/dry_run.jsonl` (recipient masked). When that looks right, make it real in `config.local.json`:

```
"SEND_ENABLED": true,
"DRY_RUN": false,
```

and restart (`scripts\stop_all.ps1`, then `scripts\start_all.ps1`).

## 7. Safety switches that are always on

- **Allowed senders only**: other numbers, groups and your own account's messages are dropped before anything runs.
- **Pacing and caps**: a short random pause between replies (`send_pacing_s`), a per-minute rate limit (`rate_limit`)
  and a daily cap (`daily_cap`). When the cap is reached the bot sends you one notice and then stays quiet.
- **One message per event**: a message is answered once, never twice, even after a restart.
- **Kill switch**: create a file named `STOP_BOT` in the repo folder (or set the environment variable `ZEVBOT_KILL=1`)
  and the bot stops answering at once and refuses to start. Delete the file to allow it again.
- **Privacy**: phone-number-like digit runs in a reply are masked, ids in logs are shortened, and the bridge listens on
  `127.0.0.1` only.
- The bot cannot browse the web, open files or links, or message anyone else: it only answers in the chat.

Useful settings in `config.local.json`: `responder.model` (`sonnet`, `haiku`, `opus`), `max_reply_chars`,
`history_turns` (how many past turns it remembers), `claude_timeout_s`, `daily_cap`.

## 8. Optional modules (all off)

`config.example.json` lists every module with its switch in the `_modules` block. They only work in **project mode**:

```
"chat": {"mode": "project"}
```

Project mode is the document-control assistant (the answers become bold-heading cards, with the lookups and handlers of
the modules you turn on). It also needs a project profile (`profile` in the config; the synthetic `profiles/demo` shows
the shape). Then turn on only what you need:

| Module | Switch | Read |
|---|---|---|
| Gate pass drafts | `gatepass.enabled`, `media.enabled` | `docs/GATEPASS.md`, `docs/APPROVALS.md` |
| Document control lookup | `paths.master_logs`, `paths.gmail_index` | `docs/DC.md`, `docs/DC_DATA.md` |
| DC sync (scheduled) | install `scripts\install_dc_autosync.ps1` | `docs/DC_DATA.md` |
| Cover sheets | `transmittals.enabled` | `docs/COVER_SHEETS.md` |
| File index | `file_index.enabled` | `docs/DC_DATA.md` |
| Mail | `mail_files.enabled`, `codes.enabled` | `docs/MAIL_FILES.md`, `docs/CODES.md` |
| HSE reports | `hse.noise.enabled`, `closeouts.reminders_enabled` | `docs/HSE_NOISE.md`, `docs/CLOSEOUTS.md` |
| Voice notes | `voice.enabled` (needs `media.enabled`) | `docs/VOICE.md` |
| Brain extras | `local_brain`, `brain.vault`, `brain.lessons`, `agent` | `docs/BRAIN.md`, `docs/AGENT.md` |

A config with no `chat.mode` at all is project mode, so a config written before this switch behaves as it always did.
To go back to the general chatbot, set `"mode": "general"`.

## Linux and macOS

The bot itself (`python -m zevbot.pilot`) is plain Python and uses no Windows-only calls. `scripts/start_all.sh` and
`scripts/stop_all.sh` start and stop the bridge and the pilot (`--dry-run` prints the plan). What is different:

- Build the bridge with PowerShell 7 (`pwsh scripts/build_bridge_patched.ps1 -Exe bin/whatsapp-bridge`), which needs Go
  and gcc. The start script refuses a bridge binary without the Zev Bot patch id.
- Pair once by hand: `mkdir -p bridge_data/store && cd bridge_data && WA_BRIDGE_BIND=127.0.0.1 WHATSAPP_BRIDGE_PORT=8080 ../bin/whatsapp-bridge`,
  scan the QR code, Ctrl+C when it is connected.
- There is no autostart, watchdog or panel launcher yet: use `systemd`/`cron @reboot` to run `scripts/start_all.sh`, and
  `python -m zevbot.panel` for the control panel.
- These shell scripts have been checked for syntax and for their refuse and dry-run paths only; report any problem you meet.
