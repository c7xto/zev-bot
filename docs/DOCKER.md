# Run Zev Bot in Docker (Linux)

One container runs the patched WhatsApp bridge, the bot (the pilot) and, if you ask for it, the local control panel. The
bot answers through the `claude` command-line program on **your own Claude subscription**: no paid API and no key.

> **Status: unbuilt and untested.** The Dockerfile, compose file and entry point were written on a machine with no
> running Docker daemon, so the image has never been built or started. The pieces they use are checked by tests that need
> no Docker (`tests/test_docker_files.py`: pinned base images, non-root user, loopback-only ports, the bridge patch table
> applied to the real bridge source). Treat the first build as a trial and report what breaks.

## What you need

- Docker Engine with Compose v2 (or Docker Desktop).
- This repository **with its submodule** (the bridge source): `git clone --recurse-submodules <repo>` or
  `git submodule update --init --recursive`.
- A WhatsApp number for the bot that you can scan a QR code with, and a Claude subscription (Pro or Max).

## First run (once)

```
docker compose build

mkdir docker-config                        # the config folder; on Linux the container user (uid 10001) must own it:
sudo chown 10001:10001 docker-config       # (not needed on Docker Desktop)

docker compose run --rm zevbot setup       # the setup wizard: your number(s), chat mode, optional modules
docker compose run --rm zevbot claude auth login     # sign in to your Claude subscription (prints a link to open)
docker compose run --rm zevbot claude auth status    # must say claude.ai (subscription), not an API key
docker compose run --rm zevbot pair        # shows the WhatsApp QR code: scan it, wait for "connected", press Ctrl+C
docker compose up -d
docker compose logs -f
```

The wizard writes `docker-config/config.local.json`. It starts in **dry run**: replies are written to
`out/dry_run.jsonl` inside the container and nothing is sent. To go live, edit the file on the host (set `SEND_ENABLED` to
`true` and `DRY_RUN` to `false`, see [QUICKSTART.md](QUICKSTART.md) step 6) and run `docker compose restart`.

The Claude login is kept in the `zevbot-home` volume, the WhatsApp session in `zevbot-bridge`, the bot's data in
`zevbot-state`, `zevbot-data` and `zevbot-out`, so they survive `docker compose down` and image rebuilds. Only
`docker compose down -v` deletes them (you would sign in and scan the QR code again).

## Everyday

| Do | Command |
|---|---|
| Start / stop | `docker compose up -d` / `docker compose stop` |
| Logs | `docker compose logs -f` |
| Kill switch (stop answering at once) | `docker compose exec zevbot touch /app/zevbot/STOP_BOT`, or start with `ZEVBOT_KILL=1 docker compose up -d`. Remove the file or the variable and restart to allow it again |
| Change settings | edit `docker-config/config.local.json`, then `docker compose restart` |
| Update | `git pull && git submodule update --init --recursive && docker compose build --pull && docker compose up -d` |
| Check the CLI login | `docker compose run --rm zevbot claude auth status` |

The container restarts itself if the bridge or the bot stops. If WhatsApp logs the device out (you removed the linked device
on the phone), run `pair` again.

## The control panel (optional, off by default)

```
ZEVBOT_PANEL=1 docker compose up -d
```

Then open `http://127.0.0.1:8095` on the same machine. The panel only ever listens on `127.0.0.1` inside the container; a
small forwarder makes it reachable there, and compose publishes it on the host's `127.0.0.1` only. Keep `panel.port` at its
default 8095 (the panel checks the address it is reached at). Set the panel password on first visit, as in
[PANEL.md](PANEL.md). Do not publish it on another address or put it behind a public proxy.

## Mail over IMAP (optional)

Switch the mail module on in the wizard (or see [MAIL_IMAP.md](MAIL_IMAP.md)), then give the password through the
environment, never the config: put `ZEVBOT_IMAP_PASSWORD=...` in a `.env` file next to `docker-compose.yml` (keep it out of
Git) or export it before `docker compose up -d`.

## Safety notes

- The bridge port (8080) is **not published**. Bridge and bot share the container, and the bridge listens on `127.0.0.1`
  inside it. The start-up check refuses to continue if the port answers on any other address.
- The container runs as a non-root user (uid 10001) with `no-new-privileges` and all Linux capabilities dropped. Base
  images are pinned to exact versions. The `claude` CLI version is the build argument `CLAUDE_CODE_VERSION` (default
  `latest`; pin it with `docker compose build --build-arg CLAUDE_CODE_VERSION=<version>`).
- `docker-config/` holds your allowed numbers: it is in `.gitignore`; never commit it. The panel's own saves go to a plain
  file inside the container and are copied back to `docker-config/` when the container stops; edit on the host when you can.
- Everything in [QUICKSTART.md](QUICKSTART.md) section 7 (allow-list, pacing, daily cap, kill switch, privacy masking) is
  active in the container too. WhatsApp is used through an unofficial client: use a spare number and read the notice in the
  [README](../README.md).

## If something fails

| Message | Fix |
|---|---|
| `bridge source missing` while building | `git submodule update --init --recursive`, then build again |
| `... is not writable by uid ...` | `sudo chown 10001:10001 docker-config` |
| `no config yet` | `docker compose run --rm zevbot setup` |
| `WhatsApp not paired yet` | `docker compose run --rm zevbot pair` |
| `claude is not signed in` | `docker compose run --rm zevbot claude auth login` |
| `bridge not connected within 180 s` | the session is gone or WhatsApp refused it: run `pair` again; see [WATCHDOG.md](WATCHDOG.md) |
| The container is `unhealthy` | `docker compose logs`; usually not paired or not signed in |
