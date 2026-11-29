<p align="center">
  <img src="docs/assets/hero.svg" alt="Zev Bot: a WhatsApp chat powered by your own Claude. A user asks for a polite reply, the bot drafts it, then answers a thank-you in Arabic and a voice note." width="900">
</p>

<h3 align="center">Turn any WhatsApp number into a chatbot powered by your own Claude subscription.<br>No API key. Runs on your own PC. Private by default.</h3>

<p align="center">
  <img alt="licence: MIT" src="https://img.shields.io/badge/licence-MIT-1a4d2e?style=flat-square">
  <img alt="python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square">
  <img alt="API key: not needed" src="https://img.shields.io/badge/API%20key-not%20needed-e58a65?style=flat-square">
  <img alt="platform: Windows, Linux, Docker" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20Docker-455a64?style=flat-square">
  <img alt="made for WhatsApp" src="https://img.shields.io/badge/made%20for-WhatsApp-25d366?style=flat-square&logo=whatsapp&logoColor=white">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#docker">Docker</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#safety-and-whatsapp-notice">Safety</a> ·
  <a href="#faq">FAQ</a>
</p>

---

**Zev Bot** links to a WhatsApp number and answers the people you allow, using the `claude` command-line program signed in
with **your own Claude subscription**. Clone it, scan one QR code, and chat with Claude from your phone. There is no API key,
no per-message bill and no server of ours: it all runs on your computer.

## Why Zev Bot

- **Your Claude, not another bill.** It calls the `claude` CLI on your Pro or Max login. If `claude` is signed in with a paid
  API key instead, the bot refuses to answer.
- **Local and private.** The bridge to WhatsApp listens on `127.0.0.1` only. Conversations, settings and logs stay on your
  machine, and every person you allow gets a separate conversation.
- **Safe by default.** Only numbers you list are answered, replies are paced like a person typing, there is a daily cap and a
  kill switch, and it starts in dry-run mode so nothing is sent until you say so.
- **Plain chat, in your language.** Ask anything, write in any language, get a short plain WhatsApp reply back.

## Features

| | |
|---|---|
| 💬 **Natural chat in any language**<br>Replies come back short and plain, in the language you wrote in. | 🧠 **Memory per person**<br>It remembers the recent conversation with each allowed number. Nobody sees anyone else's chat. |
| 🔒 **Allow-list only**<br>Other numbers, groups and the bot's own messages are dropped before anything runs. | 🐢 **Human pacing and caps**<br>A short random pause, a per-minute limit and a daily cap. One message is never sent twice. |
| 🛑 **Kill switch**<br>Create a `STOP_BOT` file (or set `ZEVBOT_KILL=1`) and it stops answering at once. | 🙈 **Masking**<br>Phone-number-like digits in a reply are masked and ids in logs are shortened. |
| 🧪 **Dry run first**<br>Replies are written to a local file until you switch real sending on. | 🎛️ **Local control panel**<br>Change settings, see status and stop the bot from a page that only opens on your own PC. |
| 🪄 **Setup wizard**<br>`python -m zevbot.setup` asks a few questions and writes your config. | 🧩 **Optional modules**<br>Document control, approvals, gate passes, noise reports, file index, IMAP mail and voice notes, all off by default. |

## Quick start

You need: Python 3.10 or newer, the [`claude` CLI](https://docs.claude.com/en/docs/claude-code) with a Claude subscription
(Pro or Max), a WhatsApp number for the bot that you can scan a QR code with (a spare SIM, a spare phone or WhatsApp
Business), and Git, [Go](https://go.dev/dl/) and a C compiler (gcc) to build the WhatsApp bridge once.

**1. Get the code**

```
git clone --recurse-submodules <this repository>
cd <the folder>
```

**2. Run the setup wizard.** It asks for your number(s), writes `config.local.json` (never committed) and checks Python, the
`claude` CLI, the bridge and its port.

```
python -m zevbot.setup
```

**3. Sign in to Claude.** `claude auth status` must show a `claude.ai` login, not an API key.

```
claude auth login
claude auth status
```

**4. Link WhatsApp, once.** Build the bridge, show the QR code, then on the bot's phone open WhatsApp, Settings, Linked
devices, Link a device and scan it. When it says connected, press Ctrl+C. The session is saved, so you scan only once.

```
scripts\start_bridge.ps1 -BuildOnly
scripts\start_bridge.ps1 -NoBuild
```

**5. Start the bot and say hi.** From your own phone, message the bot's number.

```
scripts\start_all.ps1
```

While `DRY_RUN` is `true` nothing is sent; the replies it would send go to `out/dry_run.jsonl`. When that looks right, set
`"SEND_ENABLED": true` and `"DRY_RUN": false` in `config.local.json` and restart.

Windows is the most-tested path. On Linux and macOS use `scripts/start_all.sh`; those scripts have been checked for syntax
and their dry-run paths only. All details, both platforms: **[docs/QUICKSTART.md](docs/QUICKSTART.md)**.

## Docker

Prefer a container? The image bundles the bridge, the bot and (optionally) the control panel.

```
docker compose build
docker compose run --rm zevbot setup     # first run only: also sign in to Claude and scan the QR code (see docs/DOCKER.md)
docker compose up -d
```

The Claude login and the WhatsApp session live in Docker volumes, so they survive restarts and rebuilds. The Docker files are
new and have not yet been built on a real Docker host, so treat the first build as a trial. The exact first-run steps
(config folder, sign-in, pairing) are in **[docs/DOCKER.md](docs/DOCKER.md)**.

## How it works

<p align="center">
  <img src="docs/assets/flow.svg" alt="A WhatsApp message goes to a local bridge, then to the pilot with its safety gates, then to your own Claude. The reply goes back through the outbox, which paces it, caps it and honours the kill switch." width="900">
</p>

- The **bridge** links your computer to WhatsApp as a linked device. It listens on `127.0.0.1` only.
- The **pilot** checks the sender against your allow-list, keeps a durable inbox, asks `claude` for a reply using the recent
  chat, and hands it to the **outbox**.
- Only the **outbox** sends, and only through its pacing, caps and kill-switch checks.
- A local **panel** (also `127.0.0.1` only) changes settings and shows status.

## Optional modules

Everything here is **off by default** and not needed for chatting. Modules work in `chat.mode` `project` with their own data
and are switched on in `config.local.json` or by the setup wizard. Each has a guide.

| Module | What it does | Guide |
|---|---|---|
| Document control assistant | Answers questions about submittals and their status from your logs | [DC.md](docs/DC.md) |
| Approvals | Sends gate pass drafts to approvers and records their replies | [APPROVALS.md](docs/APPROVALS.md) |
| Gate passes | Drafts gate passes from photos or text | [GATEPASS.md](docs/GATEPASS.md) |
| HSE noise reports | Builds noise reports from meter photos | [HSE_NOISE.md](docs/HSE_NOISE.md) |
| File index | Keeps a local index of a folder tree and sends files on request | [DC_DATA.md](docs/DC_DATA.md) |
| Mail via IMAP | Reads a mailbox over IMAP to answer mail questions and send attachments | [MAIL_IMAP.md](docs/MAIL_IMAP.md) |
| Voice notes | Transcribes voice messages on your PC and answers them like typed text | [VOICE.md](docs/VOICE.md) |

## Safety and WhatsApp notice

- **Allow-list.** Only the numbers you list are answered, and the bot only ever sends to the numbers you list.
- **Pacing and caps.** A random pause between replies, a per-minute limit and a daily cap. At the cap you get one notice, then
  silence.
- **Kill switch.** A `STOP_BOT` file or `ZEVBOT_KILL=1` stops it at once and it refuses to start until you remove it.
- **Masking.** Phone-number-like digits are masked in replies, and ids in logs are shortened.
- **Local only.** The bridge and the panel listen on `127.0.0.1`. The bot cannot browse the web, open files or links, or
  message anyone else.

> **Use a spare number.** Zev Bot talks to WhatsApp through an **unofficial client**, not the WhatsApp Business API.
> WhatsApp's terms do not allow unofficial clients or automated bulk messaging, and an account can be restricted or banned for
> it. Use a number you can afford to lose, never your main one. Keep the bot to people who expect to hear from it, leave the
> default pacing and caps on, and do not use it to send unsolicited or bulk messages. You are responsible for following
> WhatsApp's terms and the laws where you live. Zev Bot is not affiliated with or endorsed by WhatsApp, Meta or Anthropic.

Never post phone numbers, tokens or config files in an issue. See [SECURITY.md](SECURITY.md).

## FAQ

**Does it cost anything extra?**
No API key and no per-message bill. Replies use your own Claude subscription through the `claude` CLI, so your plan's normal
usage limits apply.

**Where is my data?**
On your computer. The conversation history, config and logs stay there, and the bot has no server of its own. The text of a
message is sent to Claude by the `claude` CLI, the same as when you use Claude yourself, and WhatsApp carries your messages as
usual. Voice notes are transcribed locally.

**Can it run 24/7?**
Yes, as long as the computer stays on and online. Windows can start it at logon and restart it with a watchdog (see
[docs/WATCHDOG.md](docs/WATCHDOG.md)). Docker restarts the container if the bot stops. On Linux, run
`scripts/start_all.sh` from `systemd` or `cron`.

**Which languages does it speak?**
Any language Claude does. It answers in the language you wrote in, for example English or Arabic. Voice notes can be English,
Arabic or mixed.

## Project layout

| Path | Contents |
|---|---|
| `zevbot/` | The bot: pilot, outbox, responder, setup wizard, local panel and the optional modules |
| `scripts/` | Start, stop and build scripts for Windows and Linux |
| `docs/` | Quick start, Docker, one guide per module |
| `docker/`, `Dockerfile` | The container image |
| `tests/` | Unit tests: `python -m unittest discover -s tests -t .` |

## Contributing and licence

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Released under the [MIT licence](LICENSE). The bridge is
built from an upstream project, see [THIRD_PARTY.md](THIRD_PARTY.md).
