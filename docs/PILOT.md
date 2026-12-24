# Pilot: owner's WhatsApp -> Claude (subscription) -> gated outbox

Status (9 Nov 2026): built and tested offline only (stub bridge, stubbed `claude`). The bridge has
not been started, nothing has been paired, nothing has been sent. Default mode is dry run.

## Pieces
- `scripts/start_bridge.ps1` (native): builds through `scripts/build_bridge_patched.ps1` (pinned source + newer
  whatsmeow + zevbot logout marker, see docs/WATCHDOG.md) into `bin\`, refuses an unpatched binary, runs it from
  `bridge_data\` with `WA_BRIDGE_BIND=127.0.0.1`, webhook variables removed. Refuses any other bind
  or host; once the API listens it checks that only 127.0.0.1 listens, else stops the bridge.
- `scripts/start_bridge_docker.ps1` (Docker): DISABLED (refuses): the image is the unpatched upstream build, which
  never writes or clears the logout marker. It used to build the image from the pinned Dockerfile and run
  container `zevbot-bridge` with `-p 127.0.0.1:<port>:8080`, `--restart no`, store mounted from
  `bridge_data\store`. Refuses any other publish address; checks `docker port` and the listener.
- `zevbot/bridge.py`: loopback-only client (refuses non-loopback hosts, never uses a proxy, never follows a redirect), SSE
  reader with reconnect + backoff, linked-account reader.
- `zevbot/ingest.py`: filters every event before Claude is called.
- `zevbot/responder.py` + `zevbot/lookup_server.py`: isolated `claude -p`, one tool (company_lookup,
  synthetic fixtures), per-sender history in `.sessions/`.
- `zevbot/outbox.py`: the only send path (text and files, recipient classes). `zevbot/state.py`: SQLite
  state in `.sessions/`.
- `zevbot/media.py`: inbound photos / PDFs / voice notes. `zevbot/jobs.py`: durable inbox, job queue,
  model file ids.
- `zevbot/pilot.py`: the loop (stream + message-store safety net -> inbox -> job workers).
  `scripts/send_test.py`: one fixed test message to the owner.

## Verified contract (read from `third_party/whatsapp-mcp-server/whatsapp-bridge/main.go`)
- Upstream has no auth. The Zev Bot patch (`zevbot_auth.go`) asks for `Authorization: Bearer <token>` on every
  endpoint (the token is `bridge_data/store/bridge_token`), refuses a non-loopback `Host` or any `Origin` header
  (403), and answers only `GET /api/health` without the token (no `push_name`). Default bind `0.0.0.0` (`WA_BRIDGE_BIND` overrides). Port 8080 or
  `WHATSAPP_BRIDGE_PORT`. **The REST server starts only after pairing succeeds.**
- `GET /api/health` -> `{"connected": bool, "logged_in": bool, "push_name"?: string}`. No own JID.
- `GET /api/events/stream` -> SSE. Each event: `event: message` / `data: <json>`; a comment
  `: ping - <time>` every 15 s. No event ids, no `Last-Event-ID`, no replay: events emitted while no
  client is connected are lost from the stream; a slow client's events are dropped (buffer 64).
  Upstream's 5-minute `WriteTimeout` cut this stream every 5 minutes; the Zev Bot patch (`zevbot_stream.go`) moves
  the write deadline forward before each write, on this endpoint only. A dead connection is still noticed: the
  client's 45 s read timeout (three missed pings) reconnects it.
- Event JSON (`bridgeEvent`): `type` ("message" is the only value emitted), `chat_jid`,
  `message_id`, `sender`, `is_from_me` (omitted when false), `content`, `media_type` (omitted when
  empty), `timestamp` (RFC 3339 with offset).
- `POST /api/send` body `{"recipient", "message"}`; optional `media_path`, `reply_to_message_id`,
  `reply_to_sender_jid`, `mentioned_jids`, `view_once` (never used here). Query
  `delivery_timeout_seconds` (default 15). **No idempotency field, no message id in the response.**
  Responses: 200 `{"success": true, "message": "Message sent to <recipient>"}`; 500
  `{"success": false, ...}` for any send error including a timeout after the message may have left;
  plain-text 400 (bad body), 405, 413, 429 (bridge limiter 5/s burst 10), 503 (not connected),
  all returned before WhatsApp is called. The 200 message echoes the recipient, so it is never logged.
- `GET /api/qr` -> PNG from `store/qr.png`, 404 when logged in. Because the REST server only starts
  after pairing, **`/api/qr` cannot serve a pairing QR in this pinned version**: pair from the
  terminal QR or by opening `bridge_data\store\qr.png`. The QR wait times out after 3 minutes.
- How to tell event kinds apart:
  - from_me: `is_from_me` true. Our own sends are also emitted as events with `is_from_me` true.
  - group vs DM: `chat_jid` ends in `@g.us` (group) vs `<digits>@s.whatsapp.net` (DM).
  - status / broadcast / newsletter: `status@broadcast`, `...@broadcast`, `...@newsletter`.
  - history sync: never emitted on the stream (only stored in the bridge db). Offline messages
    delivered on reconnect arrive as normal events with old timestamps -> max-age filter.
  - edits, deletes (revokes), reactions, poll votes, stickers, locations, contacts: no event (the
    bridge returns before emitting, or the content is empty). Media: `media_type` set (caption, if
    any, in `content`). Poll creation and business template/list/button messages arrive as plain
    text (`content` = question/body); they only matter if an allowlisted sender sends them.
  - LID vs phone: the bridge maps LID -> phone with whatsmeow's LID store before emitting.
    `chat_jid` is a full JID; `sender` is only the user part (no server). An unmapped contact shows
    as `<lid>@lid`. Rule used: a DM is accepted only if `chat_jid` is `<digits>@s.whatsapp.net` and
    `sender` equals those digits; anything else is dropped as `unresolved_lid` / `identity_mismatch`.
- Linked account: no endpoint exposes it. Read-only from `bridge_data\store\whatsapp.db`
  (whatsmeow sqlstore, table `whatsmeow_device`, column `jid` = `<user>:<device>@s.whatsapp.net`).
  Exactly one row is required, normalised to `<user>@s.whatsapp.net`, compared with
  `bot_account_jid`. Missing file, zero or several rows, or a read error = fail closed.
- Build: `mattn/go-sqlite3` needs cgo. `CGO_ENABLED=0 go build` compiles (checked) but the binary
  cannot open its databases. This machine has no gcc, so `start_bridge.ps1` refuses to build; use the Docker script.

### Media contract (verified in main.go, used by `zevbot/bridge.py`)
- `POST /api/download_bytes` body `{"message_id", "chat_jid"}` (`DownloadMediaRequest`). 200 = the raw
  bytes with `Content-Type` (`mimeForFilename`), `Content-Length`, `X-Media-Type`
  (`image|audio|video|document`) and `X-Filename`; 500 JSON `{"success": false, "message"}`; 413
  plain text above 20 MiB (`maxInlineBytes`); 400/405 plain text. The older `/api/download` only
  writes into the bridge's own `store/<chat>/` and returns a path, so it is not used.
- `media_type` values come from `extractMediaInfo`: `image` (name `image_<sha>.jpg`), `video`,
  `audio` (`audio_<sha>.ogg`), `document` (the sender's own file name). The caption is the event
  `content`.
- File send: `POST /api/send` with `{"recipient", "message", "media_path"}`. The BRIDGE process opens
  `media_path` (stat first: 400 if not accessible, 413 above 64 MiB). The extension decides the type
  (jpg/jpeg/png/gif/webp image, ogg audio, mp4/avi/mov video, anything else document); a document is
  shown to the recipient as `filepath.Base(media_path)`, and `message` becomes the caption. Default
  delivery timeout 15 s; we pass `delivery_timeout_seconds=60` (`files.delivery_timeout_s`, max 300).
  **Docker caveat:** inside the container `media_path` is a container path, so file sends need the
  native bridge or `paths.out_dir` mounted at the same path in the container (not set up; the boot
  scripts are owned elsewhere). `/api/send_bytes` (multipart upload) exists but is not used.
- Message store: `store/messages.db`, table `messages(id, chat_jid, sender, content, timestamp,
  is_from_me, media_type, filename, url, media_key, file_sha256, file_enc_sha256, file_length)`,
  primary key `(id, chat_jid)`, written with INSERT OR REPLACE BEFORE the event is emitted.
  `timestamp` is go-sqlite3 text `2006-01-02 15:04:05.999999999-07:00`. The event bus (256) drops
  events when full and each SSE client buffer (64) drops for slow clients: the safety net below reads
  this table.

## Inbound filter (before any Claude call)
non-message -> from_me -> the ONE `media.capture_group` goes to read-only capture; every other
group/status/broadcast/newsletter/LID/non-DM is dropped -> identity mismatch -> self chat -> no id ->
history flag -> duplicate (durable `seen` table, marked before Claude, so a restart never reprocesses)
-> sender not in `allowed_senders` (silent, masked log) -> role (`role_for`, trusted config) -> no /
stale / future timestamp -> media -> empty -> accept.
- Stale: older than `max_message_age_s` (600 s) is dropped, EXCEPT messages received while the bot
  was down (see "Durable inbox") and any stale message of the owner, an admin or an approver; these are
  processed up to `jobs.missed_hard_limit_days` (14).
- Media: with `media.enabled` false (the default) a media message gets the old fixed "text only"
  note. With it on, image / PDF / voice become a job; video and anything else are dropped silently.
- Call order: `role_for` -> `hooks.intercept(event, role, cfg)` -> job -> responder. A handled event
  (dict result) never reaches the model; its replies still pass every outbox gate. Approver roles,
  and every role that may not chat with the model (`zevbot.roles.may_chat_with_model`, e.g. a `viewer`
  with no `roles` entry), go to the interceptor only and are silent when not handled (no ack, no download,
  no note). The run-time job check uses the same function. `responder.is_silent(status)` (e.g.
  `role_no_model`) means nothing is sent, not even the "could not answer" note.

## Media in (`zevbot/media.py`)
- `paths.work_dir` must be outside the repo (else media stays off). Files land in
  `<work_dir>/senders/<keyed hash of sender>/<YYYY-MM-DD>/<hash of message id>.<ext>`; capture in
  `<work_dir>/capture/<keyed hash of group>/<day>/`. Nothing in a path comes from the sender; a path
  in `X-Filename` is refused; the final path must resolve inside the work dir; writes are atomic.
- Allow-list jpg, jpeg, png, webp, pdf, ogg, opus (config can only narrow); the bridge MIME type and
  the magic bytes must match the extension; per-type caps `media.max_bytes` (never above 20 MiB),
  checked from `Content-Length` before the body is read and again on the bytes.
- Metadata only (type, size, time, message id, sha256, caption kept as DATA) in the inbox db.
- Album batching: media (and follow-up text) from one sender within `media.album_window_s` (60 s,
  counted from the first item) is ONE job with N attachments. A text after the photos completes the request:
  the album then closes `jobs.album_text_close_s` (3 s) later (gate pass photos: at once). The model gets a count and the
  captions marked as data; it cannot open the files (engines will).
- Group capture: exactly one group id, media only: saved with time, sender key and type. Never a
  job for the model, never a reply, never a send, never a notice.

## Durable inbox and jobs (`zevbot/jobs.py`, `zevbot/pilot.py`)
- Every accepted event is written to SQLite (`inbox.db_path`, default next to the pilot state db)
  BEFORE it is processed. Senders are stored as keyed hashes and mapped back through the allow-list
  after a restart; message text is erased when its job ends.
- Job states queued / running / done / failed / expired. One job at a time per sender, at most
  `jobs.max_concurrency` overall, oldest first. Timeouts: `jobs.timeout_s` 90 s, 300 s for jobs with
  attachments (`attachment_timeout_s`), plus a wall-clock guard of `timeout_grace_s`.
- Gate pass messages (roles allowed `gatepass_prepare`) are routed to the deterministic flow, which sends its
  own one-line answers (no ack, no timer); see `docs/ROUTER.md`. "On it" acknowledgement otherwise: at most one per job; only when the job is still running after
  `ack_after_s` (20 s; `ack_media_after_s` for jobs with attachments, 0 = at once): a reply that comes sooner gets no
  "On it"; at most one per sender per `ack_min_interval_s`.
- Restart: jobs left running are re-queued once (the reply idempotency key prevents a double send);
  queued jobs are all processed.
- PC off / reconnect: a message first seen within `jobs.catchup_minutes` (15) after a start or a
  stream reconnect, or timestamped inside a recorded downtime, counts as received while down. Downtime is: the
  bot stopped, the stream lost, the bridge off WhatsApp (health checked each housekeeping turn, counted from 5
  minutes before it was noticed) and the PC asleep (no heartbeat for two turns). A stale message of the owner,
  an admin or an approver (role, or `approvals.cm_jid` / `re_jid`) always counts as received while down. It is
  read and acted on (all filters still apply). Any other message older than 600 s from an allowed sender is not
  acted on, and the owner gets a card naming the chats (no content; at most one card per 10 minutes). If new
  messages show up on that card, the PC clock is wrong. Consecutive missed messages from one sender whose send
  times are within `catchup_batch_gap_s` (300 s) become one job (text + photos together). The
  responder gets `sent_at` and `delay_minutes` and each message's own time; a reply later than
  `late_reply_after_minutes` (60) starts with "Sorry for the late reply, I was offline." once per
  sender per catch-up; the model is told not to apologise and any offline apology it writes is removed in
  code (`jobs.strip_late_apology`), so one apology at most. Only messages older than `missed_hard_limit_days` (14, WhatsApp's linked-device
  offline limit) are skipped, logged, and the sender gets ONE short note. Approver events received late
  go to the interceptor with their original time.
- Startup never asks for a QR: the pilot waits (backoff 1 s to 60 s) for `/api/health` connected and
  logged in, then resumes from the inbox and the `seen` table.
- SSE-gap safety net: after every stream (re)connect and every `gap_scan_interval_s` (60 s) the
  pilot reads `inbox.bridge_messages_db` (default `bridge_data/store/messages.db`) read-only (URI
  `mode=ro`) by rowid cursor and passes unseen rows through the same filters; dedupe by message id.

Gate pass and approvals wiring (photo staging, draft hand-off, approval timers): `docs/INTEGRATION.md`.

## Files out (`zevbot/outbox.py`)
Recipient classes, each with its own rules in `files.<class>`:
- `reply`: the job's verified sender; origin `model` or `engine`. The model can only name a file id
  (`[[send_file:<12 hex>]]` in its reply) from its own job folder `<out_dir>/<recipient key>/job-<id>/`
  via `JobFiles.request_reply_file`; a path is refused.
- `approver`: PDF only (hard), origin `approvals` only, recipient also in `files.approver.recipients`.
  Texts may name a class too (`Outbox.enqueue(..., klass, origin)`): `approver` texts need the same list.
- `scheduled`: origin `scheduler` only, recipient also in `files.scheduled.recipients`.
File rules: absolute path under `paths.out_dir/<recipient key>/` (outside the repo), no `..`, no
symlink or junction on the way, realpath inside that folder, regular file, extension on the class
list, size within the class cap and 64 MiB, safe file name (letters, digits, space, `_ . -`; the
recipient sees it), caption within the reply cap. Checked at enqueue and again right before the
send. Every text gate below still applies, plus idempotency and "uncertain = unknown, never retried".
Dry run records `{"recipient": masked, "message": caption, "media_path": file NAME only}`.

## Outbox gates (each must pass, checked just before every send)
1. `SEND_ENABLED` is exactly `true` and 2. `DRY_RUN` is exactly `false` (snapshot at start;
   otherwise the exact would-be payload, recipient masked, goes to `out/dry_run.jsonl`, no network).
3. Kill switch: no `STOP_BOT` file in the repo root and `ZEVBOT_KILL` is not `1` (also at enqueue
   and before Claude is called).
4. Recipient is an exact JID in `allowed_recipients`, a plain DM JID, not the bot itself. The
   recipient is always the verified sender from the bridge event, never anything from text.
5. Origin younger than `max_message_age_s` (also checked at enqueue). For job replies the origin is
   the time the job started (message age is governed by the inbox rules above); for notices it is now.
   Pacing (live only): two sends to the same chat are at least a random `send_pacing_s` apart (default 1-3 s);
   a send inside the gap is held and goes out by the pump thread (every 0.5 s), never dropped. Failure notes are
   capped at `failure_note.max_per_hour` (10) so one line never goes to many chats at once. The live benchmark
   (`bench.run --live`) refuses every bridge send while it runs: it only talks to the model.
6. Rate limit (default 20 per 60 s for all recipients and 10 per 60 s per recipient: `rate_limit.max`,
   `window_s`, `per_recipient_max`, `per_recipient_window_s`), 7. daily cap `daily_cap` (default 100) per rolling 24 h (one slot is kept for the owner's cap notice; persisted,
   survive restarts). A reply stopped ONLY by a rate limit or pacing is held (`deferred`, at most
   `rate_limit.max_deferred`, default 500) and sent by the worker tick (`Pilot.pump`) as soon as the window
   allows, in order per recipient and **round-robin across recipients** (`rate_limit.fair`, default on): each
   free slot goes to the person served least recently, counted in buckets of one rate window; inside the same
   bucket an approval-flow message (CM / RE ask, the pass) goes ahead of a chat reply. This changes the order, never the volume: the global and per-person limits, pacing and the daily cap are
   untouched, so two people using the bot at once interleave instead of one waiting for the other's whole gate
   pass. Measured in `tests/zevbot/test_fair_outbound.py` (reactive gate passes, `python -m
   tests.zevbot.test_fair_outbound`): no flow finishes later and several sooner, but one message of the busiest
   person can wait longer (worst case seen: 101 s instead of 59.5 s at 5 / 60 s with three passes; tests bound it at
   105 s); at the live limits two concurrent passes (14 sends) never contend at all.
   `fair: false` restores the old oldest-first drain. Every other gate is checked again at that moment (a held
   reply can still hit the daily cap or the kill switch). A held reply may wait up to `held_max_age_s` (1800 s,
   never less than `max_message_age_s`); older, it ends `failed` (`expired_while_held`) and the sender gets the
   "may not have arrived" line. **Queued and held replies survive a crash or restart**: their text is saved in the state db
   (`pending` table, `.sessions/`, gitignored, recipient as a keyed hash) and the next run puts them back in the
   held queue (`Outbox.restore_pending`, run only by the pilot loop, never by `--status` or the watchdog), or
   gives the line if they are too old. A saved text that says something was sent is not resent when the file of the
   same step was lost in the restart (file sends are not saved): its recipient gets the line. **Never twice**: the saved text is deleted in the same transaction that
   marks the send `sending`, before the network call, and that mark is a compare-and-set (only a queued or
   deferred row can be claimed), so when the pilot and the watchdog hold the same row exactly one sends. Only
   rows still `deferred` are restored, never the watchdog's alerts (it never saves them, and the pilot's startup
   recovery leaves its rows alone); a crash after that point leaves `unknown` (never resent). Held file sends are not saved (`failed` at the next start).
   **Daily cap notice** (`cap_notice.enabled`, on when `owner_jid` is set): normal sends stop at `daily_cap - 1`;
   the first send the cap blocks queues ONE line to the owner that may use the kept slot, so the total never
   exceeds `daily_cap`; at most one per 24 h (state db flag, survives restarts). The cap is never raised.
8. `/api/health` connected and logged_in, and the bridge port does NOT accept a TCP connection on
   any of this machine's non-loopback IPv4 addresses (LAN exposure self-check, cached 300 s, fail
   closed; reason shows only the last octet). 9. Linked account == `bot_account_jid` (both sides
   normalised, so a `:device` suffix cannot slip through), re-read every 300 s.
Plus: idempotency key per reply (persisted; a key is used once), text cap 1000 chars, and no
automatic retry ever. A 500, timeout or crash mid-send is `unknown`: check the phone, see
`python -m zevbot.pilot --review`. A reply that ended `unknown` / `failed`, or that was blocked only because the
bridge was down or disconnected (`bridge_connected:*`, `no_bridge_client`), gets ONE line to its recipient once
the bridge is healthy again ("⚠️ My last reply may not have arrived. Please ask again.", Arabic for Arabic
writers; one per recipient per batch, at most one per `failure_note.min_interval_s` (600), only for failures
younger than `failure_note.max_age_s` (3600); `failure_note.enabled: false` turns it off). Approver /
scheduled sends never notify their recipient; the owner gets one line instead. Failures recorded before this
release are never noted (bridge-down blocks recorded before the no-lost-replies release neither). After a
restart between the send and the end of the job, the model is not called again for that message (the reply's
outbox key is checked first).
Media that cannot be downloaded (`download_*`, `no_bridge_client`, `write_failed*`) gets ONE line when nothing
usable arrived in that batch: "⚠️ I could not open your photo, please send it again" ("file" for a PDF; Arabic
for Arabic writers). It replaces the gate pass "send the truck photos" ask (the request and its text are kept,
the resent photo continues it); with text the model is told the files did not download instead of "not
allowed". The patched bridge downloads with the message's real DirectPath (docs/WATCHDOG.md).

## Responder
`claude -p --input-format text` with the prompt on stdin (not argv, so message text never shows in
the process list; the installed CLI documents `[prompt]` as optional and `--input-format text` as
the default for `--print`; not yet exercised live). run_demo's env stripping plus
`CLAUDE_CONFIG_DIR` (stripped in zevbot/responder.py because channel/ is outside the pilot's paths;
adding it to `run_demo.STRIP_ENV` itself is a one-line follow-up for the channel owner) and
isolation flags (tool list narrowed to `mcp__zevbot__company_lookup`). Refused unless
`claude auth status` says `claude.ai` + `firstParty` and the stream init says `apiKeySource: none`;
a paid key source latches all further Claude calls off until the process restarts. Timeout 90 s. Role from config `roles` only. Reply is
masked (phone-like numbers, 7+ digit runs) and capped. Any failure: no answer, at most the fixed
"I could not answer right now" text through the outbox; no retry, nothing paid.

## Native or Docker
- Native (`start_bridge.ps1`) needs a MinGW-w64 gcc on PATH (cgo for go-sqlite3). This PC has none.
- Docker (`start_bridge_docker.ps1`) needs Docker Desktop running; the image compiles with cgo and
  `-tags sqlite_fts5` inside the build stage. Inside the container the bridge binds 0.0.0.0 (needed
  for the port mapping); on the host the port is published on 127.0.0.1 only. Not yet run here.
Either way the session lives in `bridge_data\store` and the pilot code is the same.
Pairing in both: the QR expires after about 3 minutes (the bridge then exits; start again), and the
REST API (health, stream, send) only starts after pairing succeeds.

## Owner procedure
Prerequisite: `config.local.json` filled in, `SEND_ENABLED` false, `DRY_RUN` true.
1. Pair: `powershell -File scripts\start_bridge.ps1` (the Docker script is disabled, see above). Scan the terminal QR (or open `bridge_data\store\qr.png`) from
   the bot phone: WhatsApp > Linked devices > Link a device, within about 3 minutes.
2. Check the bind: `Get-NetTCPConnection -LocalPort <port> -State Listen` must show only 127.0.0.1
   (both scripts also check this; `--status` shows the LAN exposure self-check).
3. Status: `python -m zevbot.pilot --status` (mode DRY-RUN, linked_account PASS, bridge PASS).
4. Receive-only check: `python -m zevbot.pilot --once`, then send a text from the owner phone to the
   bot number. Expect `ingest accept`, a responder status, and a new line in `out/dry_run.jsonl`
   with the masked recipient. Nothing is sent.
5. First real send: stop the pilot loop first (Ctrl+C). Set `SEND_ENABLED` true and `DRY_RUN`
   false in `config.local.json`, run `python scripts/send_test.py` (gates only), then
   `python scripts/send_test.py --i-confirm`.
   Confirm on the owner phone. Then `python -m zevbot.pilot` for live replies.

## Stop
- Immediate (the only immediate stop): create `STOP_BOT` in the repo root (`New-Item STOP_BOT`).
  Running processes see it before every Claude call and every send (text and file); job workers
  pause and leave queued jobs queued, the housekeeping loop stops the pilot within `heartbeat_s`
  (30 s), and the stream loop exits on the next event. Queued jobs stay in the inbox and are processed
  after a restart without `STOP_BOT` (subject to the 14-day hard limit). To drop them instead, stop
  the pilot and delete the `inbox.db_path` file.
- Messages sent while `STOP_BOT` was set are not lost: after the restart those of the last hour
  (`jobs.late_reply_after_minutes`) are answered; the sender of older ones gets one "please send again"
  note per stop. An approver's words always reach the approvals engine, with their original time.
  This holds only when `STOP_BOT` is set while the bot runs: stop the programs first and create it afterwards, and
  the time counts as an ordinary outage (everything up to 14 days old is answered).
- `ZEVBOT_KILL=1` only works for processes started after it is set in their own shell: a running
  pilot does not see a variable set in another shell.
- Then Ctrl+C the pilot and the bridge window (Docker: `docker stop zevbot-bridge`, later
  `docker rm zevbot-bridge`). Set `SEND_ENABLED` false / `DRY_RUN` true again.
- To unlink: WhatsApp on the bot phone > Linked devices > log out the device, then delete
  `bridge_data\` (holds the session and message db).

## Not verified
Anything against a real bridge or phone; the real `claude -p` path with the lookup-only server
(the channel smoke run covered the same flags with two tools, with the prompt on argv); prompt on
stdin; the bridge build with cgo; the Docker build/run (Docker Desktop not running, script only
parse-checked), including whether the distroless user can write the Windows bind mount.
Media/files/inbox (offline tests only): `/api/download_bytes` and `/api/send` with `media_path`
against a real bridge; the real go-sqlite3 timestamp text in a live `messages.db`; file sends from the
Docker bridge (path mapping); real WhatsApp catch-up delivery after the PC was off; voice notes are
transcribed locally when `voice.enabled` (docs/VOICE.md; not yet tried on a real note).
