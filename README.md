<p align="center">
  <img src="docs/assets/hero.svg" alt="Zev Bot: a WhatsApp chatbot powered by your own Claude" width="900">
</p>

<p align="center">
  <img alt="licence" src="https://img.shields.io/badge/licence-MIT-1a4d2e?style=flat-square">
  <img alt="python" src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square">
  <img alt="cost" src="https://img.shields.io/badge/paid%20APIs-none-6b7280?style=flat-square">
</p>

**Zev Bot** turns a WhatsApp number into a chatbot that is powered by **your own Claude**. It uses the `claude` command-line
program signed in with your Claude subscription, so there is no API key and no per-message bill. Clone it, link your
WhatsApp, and chat with Claude from your phone.

It runs on your own computer (Windows, Linux, or Docker). Your conversations stay there: the bot has no server of its own.

## Features

- **Natural chat in any language.** Ask anything; replies come back as short, plain WhatsApp messages in the language you
  wrote in.
- **Memory.** It remembers the recent conversation with each person. Every allowed person has a private conversation; people
  never see each other's messages.
- **Voice notes (optional).** Voice messages are transcribed on your computer and answered like typed text.
- **Safety by default.** Only numbers you list are answered. Replies are paced like a person types, capped per minute and per
  day, and one message is never sent twice. A kill switch stops it at once. Phone numbers are masked in replies and logs.
  It starts in dry-run mode, so nothing is sent until you switch it on.
- **A local control panel.** Change settings, see status and stop the bot from a page that only opens on your own computer.
- **A setup wizard.** `python -m zevbot.setup` asks a few questions and writes your config.

## Quick start

What you need: Python 3.10 or newer, the [`claude` CLI](https://docs.claude.com/en/docs/claude-code) signed in with a Claude
subscription (Pro or Max), and a WhatsApp number for the bot that you can scan a QR code with (a spare SIM, a spare phone or
WhatsApp Business).

```
git clone --recurse-submodules <this repository>
cd <the folder>
python -m zevbot.setup          # asks for your number and writes config.local.json
claude auth login              # once; "claude auth status" must show a claude.ai login
```

Then link WhatsApp by QR code and start the bot. The full steps, for Windows and Linux, are in
**[docs/QUICKSTART.md](docs/QUICKSTART.md)**. Prefer a container? See **[docs/DOCKER.md](docs/DOCKER.md)**.

## How it works

```mermaid
flowchart LR
    P[Your phone] <--> W[WhatsApp]
    W <--> B[Bridge<br/>local only]
    B --> I[Bot<br/>allow-list, durable inbox]
    I --> C[claude CLI<br/>your subscription]
    C --> I
    I --> O[Outbox<br/>pacing, caps, kill switch]
    O --> B
    N[Local panel] -.settings.-> I
```

- The **bridge** is a small program that links your computer to WhatsApp as a linked device. It listens on `127.0.0.1` only.
- The **bot** checks the sender against your allow-list, asks `claude` for a reply using the recent chat, and hands it to the
  **outbox**. Only the outbox sends, and only through its pacing, caps and kill-switch checks.
- The bot refuses to answer if `claude` is signed in with a paid API key instead of a subscription.

## Optional modules

Everything below is **off by default** and not needed for chatting. Modules need `chat.mode` set to `project` and their own
data, and each has a guide in [docs](docs). The setup wizard can switch them on.

| Module | What it does | Guide |
|---|---|---|
| Document control assistant | Answers questions about submittals and their status from your logs | [DC.md](docs/DC.md) |
| Gate pass approvals | Drafts gate passes from photos or text and collects approvals | [GATEPASS.md](docs/GATEPASS.md), [APPROVALS.md](docs/APPROVALS.md) |
| HSE noise reports | Builds noise reports from meter photos | [HSE_NOISE.md](docs/HSE_NOISE.md) |
| File index | Keeps a local index of a folder tree and sends files on request | [DC_DATA.md](docs/DC_DATA.md) |
| Mail via IMAP | Reads a mailbox over IMAP to answer mail questions and send attachments | [MAIL_IMAP.md](docs/MAIL_IMAP.md) |

## Safety and WhatsApp notice

Zev Bot talks to WhatsApp through an **unofficial client**, not the WhatsApp Business API. WhatsApp's terms do not allow
unofficial clients or automated bulk messaging, and an account can be restricted or banned for it. Use a **spare number you can
afford to lose**, never your main one. Keep the bot to people who expect to hear from it, leave the default pacing and caps
on, and do not use it to send unsolicited or bulk messages. You are responsible for following WhatsApp's terms and the laws
where you live. Zev Bot is not affiliated with or endorsed by WhatsApp, Meta or Anthropic.

Never post phone numbers, tokens or config files in an issue. See [SECURITY.md](SECURITY.md).

## Project layout

| Path | Contents |
|---|---|
| `zevbot/` | The bot: pilot, outbox, responder, setup wizard, local panel and the optional modules |
| `scripts/` | Start, stop and build scripts for Windows and Linux |
| `docs/` | Quick start, Docker, one guide per module |
| `docker/`, `Dockerfile` | The container image |
| `tests/` | Unit tests: `python -m unittest discover -s tests -t .` |

## Contributing and licence

See [CONTRIBUTING.md](CONTRIBUTING.md). Released under the [MIT licence](LICENSE). The bridge is built from an upstream
project, see [THIRD_PARTY.md](THIRD_PARTY.md).
