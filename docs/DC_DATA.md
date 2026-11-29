# Document Control data: keeping MASTER LOGS + mail current

The bot answers submittal questions from two sources, both outside Git:

| Source | Where | How the bot reads it |
|---|---|---|
| MASTER LOGS workbook | `paths.master_logs` (the owner's OneDrive file) | byte-copied and parsed by `zevbot/dc/masterlogs.py`; parsed rows cached in `.sessions/dc_index.json`, keyed by the workbook's mtime + size. The lookup server is a fresh process per message, so every lookup stats the workbook and re-parses it when it changed. Read-only: the workbook may stay open in Excel. |
| Mail index | `paths.gmail_index` (`zevbot-state/gmail_index.sqlite`) | SQLite, opened read-only with normal locks (`zevbot/dc/gmail.py`). Mail older than 48 h makes answers say "this answer uses MASTER LOGS only". |

Mail cannot be fetched by the bot itself (no Gmail API key, no paid API). It is fetched by Claude with the
Gmail connector on the owner's subscription, saved as JSON, and imported.

## What is in the mail index

| Table / index | Purpose |
|---|---|
| `gmail` | one row per mail: id, thread, date, subject, refs, rev, status codes, direction, snippet (no bodies) |
| `gmail_date`, `gmail_thread`, `gmail_dir_date`, `gmail_has_status` | indexes on date, thread, direction + date, mails with a status |
| `gmail_refs` (+ `gmail_refs_key`) | one row per (mail, reference key): a reference lookup is an index seek |
| `gmail_fts` (FTS5) | full-text search over subject / refs / snippet |
| `docs`, `sources`, `docs_fts` | the MASTER LOGS mirror: every parsed row (source `master_logs`), the workbook's mtime / size / row count, and FTS over ref + title |
| `sync_cursor` | `gmail_last_sync` (when mail was last checked), `gmail_newest_date`, `dc_schema_version` |

`zevbot.dc.indexdb.migrate` creates all of it idempotently; `scripts/gmail_import.py` runs it after every import,
so a newly imported mail is in `gmail_refs` at once.

Measured on the real data (Nov 2026, thousands of mails and log rows; `python scripts/dc_timing.py`):

| Lookup | Before | After |
|---|---|---|
| mail events for one reference | 6.1 ms (LIKE scan) | 0.3 ms (index seek) |
| "is quillcell submitted?" (warm) | 14.6 ms | 2.4-4.1 ms |
| MIR reference (warm) | 7.1 ms | 1.1-1.7 ms |
| WIR reference (warm) | 6.7 ms | 1.0-1.1 ms |
| first lookup in a new process (cached workbook) | 197 ms | 183-193 ms (JSON cache load, unchanged) |
| workbook changed: re-parse | ~1.1 s | ~1.1 s |

## Commands

```
python -m zevbot.dc.sync                     # indexes + MASTER LOGS re-index when the workbook changed
python -m zevbot.dc.sync --pages DIR         # also import mail saved in DIR (pages or raw connector responses)
python -m zevbot.dc.sync --cursor            # the Gmail query for the next fetch, e.g. after:2026/11/11
python scripts/dc_gmail_fetch.py --server <gmail server> [--dry-run]   # claude -p fetch, then sync
python scripts/dc_timing.py                 # lookup timings on the real data (counts / ms only)
```

All print one JSON line of counts (mail rows, newest mail date, refs, docs, timings), never subjects,
addresses or phone numbers. Re-running is safe: mail is upserted by id, the workbook is re-indexed only when its
mtime or size changed, and a locked or half-saved workbook is retried and otherwise left for the next run
(the previous mirror and cache stay).

## Freshness in answers

When mail was used, answers where its freshness matters (`any update on …`, "nothing found", an item not
returned yet) end with `📬 Mail checked up to 12 Nov 21:30` (Dubai time of the last mail sync). When mail is
older than 48 h they say so instead and use MASTER LOGS only.

## Running it automatically: ZevBot-DCSync

One per-user scheduled task keeps both sources current. **Install it only after the dc-autosync branch is merged**,
from the main checkout:

```
scripts\install_dc_autosync.ps1 -DryRun     # shows exactly what it will create
scripts\install_dc_autosync.ps1             # asks you to type YES
```

It runs `scripts\dc_autosync.ps1` (-> `python -m zevbot.dc.autosync`) **every 30 minutes and at logon**, hidden, no
admin, only while you are logged on, starting a missed run when the PC is back, never two copies at once (30 min
limit). It refuses to point at a `.claude\worktrees` copy. Remove it with
`Unregister-ScheduledTask -TaskName ZevBot-DCSync -Confirm:$false`.

| Every run | When due only |
|---|---|
| MASTER LOGS + indexes (`python -m zevbot.dc.sync`): local and free; only a file check when the workbook did not change | Mail: `scripts/dc_gmail_fetch.py` = `claude -p` with the Gmail connector's read tools on your subscription |

When mail is fetched (`zevbot.dc.autosync.mail_due`):
- only when the last mail sync is **4 h or older** AND the last attempt (even a failed one) is 4 h or older; every
  `claude -p` run spends subscription usage, so a failure is not retried sooner;
- during **07:00-19:00 Dubai**, or on the **first run after the PC was off, asleep or logged off** (45 min without a
  run, or the logon trigger) when mail is that old.

Safety: a lock (`state\dc_autosync.lock`) keeps rounds from overlapping; both child processes have a hard timeout
(`dc_sync.sync_timeout_s` 300 s, `dc_sync.fetch_timeout_s` 900 s for `claude -p`, plus 120 s around it), clamped so a
whole round stays under 25 minutes, inside the lock's 30-minute stale age and the task's 30-minute limit; `STOP_BOT`
skips the round. The installer refuses any git worktree (a `.git` file) and finds the main checkout with
`git rev-parse --git-common-dir`.
`dc_gmail_fetch.py` refuses anything but a claude.ai subscription login and strips API-key variables (no paid API).
Log: `logs\dc_sync.log`, one JSON line per run with counts, dates and status words only (a whitelist: never
subjects, senders, addresses or phone numbers). State: `state\dc_autosync.json` (last run, last attempt). Config
(`config.local.json`, block `dc_sync`, all optional): `gmail_server` (`claude_ai_Gmail`), `mail_every_hours` (4),
`window` ("07:00-19:00"), `fetch_timeout_s`, `sync_timeout_s`, `wake_gap_minutes` (45), `retry_minutes` (45).
`python -m zevbot.dc.autosync --plan` (or `dc_autosync.ps1 -Plan`) prints whether mail would be fetched now and runs
nothing.

- **Failed attempt:** a non-zero exit or a timeout means the next attempt waits `retry_minutes`, not the whole
  interval.
- **Spill:** a result too big for the tool ("... exceeds maximum allowed tokens ... saved to <file>", exit 6 on 16 Nov
  13:23) is never imported or read from its file. The whole run is done again with pageSize 5, then 3, inside the
  same timeout. The spill notice can carry a 2 KB preview, so only its head is checked.
- **Gaps:** what is still missing after that (a search page, or a get_thread result too big, `skipped_large`) is a
  gap. Every complete page is imported, but `gmail_newest_date` and `gmail_last_sync` stay put, so the next run
  covers the gap again (exit 10, `partial: true`). A last page with a nextPageToken, or a get_thread error body
  (`thread_errors`), is a gap too. A thread whose result was too big is tracked: it holds the cursor every run
  until it comes back complete, and is given up after 3 runs (`given_up_large`). A partial page or thread is never
  imported.
- **Debug:** `--debug` prints, per result, the tool, length, class (`page`, `thread`, `spill`, `truncated_json`, ...)
  and whether it has a next page. Never mail text. Each run's summary carries `result_classes`.
- **Model:** the child runs on `gmail.model` (default haiku).
- **Transmittal cover mails** (`transmittals.gmail_fetch`) run every round in the window, up to
  `transmittals.mail_cap` per round. They do not wait for the 4-hour mail fetch.

The automatic fetch asks Gmail for `after:YYYY/MM/DD` (the newest indexed mail's day minus one day). Epoch seconds
(`after:<unix seconds>`) worked until 19 Nov 2026, then the connector answered `{}` to every one, so `--epoch-query` is
opt-in only. `--day-query` is accepted and does nothing (it is the default).

Since 24 Nov 2026 the connector's `search_threads` carries no message date, no snippet and no `nextPageToken`. The fetch
detects that (pages without a date are never imported), remembers it for a week (`gmail_raw/search_mode.json`) and
asks per day window, split into `in:sent` / `-in:sent` (50 threads max each), then reads with `get_thread` only the
threads that hold a message the index does not have. A window with more matches than threads, or a thread that could
not be read, holds the cursor (exit 10) and the next run continues.

The child's one built-in tool is ToolSearch: the claude.ai connectors are still connecting when `claude -p` starts and
the model needs it to load the Gmail tools (without it the call was written as plain text: zero results, "fetch
failed"). A child that makes no Gmail call is retried twice; a connector that was renamed is found from the child's own
init event and remembered (`zevbot/gmailserver.py`, cache file read by the codes, mail-file and transmittal fetchers).

**Completeness rules (review follow-ups).** A window is complete only when the child asked for the full 50-thread page
(a missing or smaller `pageSize` proves nothing), no page token came back, the list does not fill the page, and the
estimate is within `max(5, a fifth of the list)` of it. A short window is split again by attachment, then inbox, then
category; one that is still short is counted as `unsplittable_windows` and holds the cursor. The paged path applies the
same test and switches to day windows when it fails. A message without a readable date is skipped by the importer, so
that run does NOT stamp `gmail_last_sync` or move `gmail_newest_date`; after 3 such runs in a row it moves on and
reports `bad_date_given_up`. A thread that cannot be read (too large, an error body, never answered) holds the cursor
3 rounds, then is counted every round as `incomplete_threads` and shown on the Sync card ("N threads could not be
read"); running out of time is a backlog (`threads_unasked`), never counted as a failure. Exit 10 shows on the card as
"Partly fetched, continues next round". The `newer_than:2d` canary is one more query in the same search child; a
thread it lists that neither a window listed nor the index holds fails the round (exit 11). The child runs with
`--permission-mode dontAsk` and every Gmail write tool denied. `gmail_newest_date` is never set to the future.

**Silent-empty canary.** After a search that found no thread, one `newer_than:2d` probe runs. Mail found = the round
FAILS (exit 11): nothing imported, `gmail_last_sync` does not move. No mail found = a normal empty check. A probe that
cannot answer also fails safe. `--no-canary` skips it for a manual run.

**Stale mail alert.** When mail has not synced for over 24 h, the watchdog (ZevBot-Watchdog) sends the owner ONE
line through the normal outbox ("zevbot: mail has not synced since 13 Nov 07:00 (over 24 h). Document Control
answers use MASTER LOGS only until mail syncs again."), once per stale episode; a waiting alert is dropped when mail
syncs again. Grace: the watchdog must have seen the episode for 30 minutes and the sync task must not have tried a
fetch in the last 30 minutes, so a PC switched on after a long break fetches before the owner is told.

### Verified end to end (14 Nov 2026)

- `claude auth status`: claude.ai login, Max subscription (authMethod claude.ai, apiProvider firstParty).
- `claude mcp list`: `claude.ai Gmail` connected; in tool names it is `claude_ai_Gmail` (`--server claude_ai_Gmail`).
- `--dry-run`, then one real fetch (query `after:<date>`, about 18 minutes): a few hundred messages
  fetched and indexed (0 skipped, 0 flagged, 0 codes from text); the index grew by about a hundred mails (the rest was
  overlap, upserted by id); the cursor moved forward to the newest mail; MASTER LOGS re-indexed. The index was backed up
  first (`zevbot-state/gmail_index.backup_<date>.sqlite`).
- The connector's tool parameters match the prompt (`query`, `view`, `pageSize`, `pageToken`; `get_thread` with
  `threadId` + `messageFormat`).
- The first run let the child save the responses through the Write tool (about 30 KB per page, 18 minutes). Since
  the Fable review the child has **no built-in tools at all** (`--tools ""`: no Bash, no Write, no file access) and
  may call only `search_threads` / `get_thread`; this script reads the results from the child's `stream-json` output
  and saves them itself. The whole run is refused (nothing imported, the cursor does not move) when any non-empty line
  of the transcript is not one JSON event (exit 8); the child exited non-zero, returned no result, an error result or
  left a tool call unanswered (5); the last search page is not a finished page: a nextPageToken, not JSON, [] / null /
  a string / a number, or an object that is neither {} (the connector's "zero results") nor a thread list (7); any
  other result is not a complete JSON object (6).
- Re-verified with that path (query `after:<epoch>` = newest mail - 6 h): a few search pages, a few dozen messages
  (all overlap: the index size stayed the same), 0 errors, the cursor moved forward, in under a minute.

## Status codes from return mails

**Off by default: MASTER LOGS is the only source of a code.** Measured on the real index (Nov 2026, about a thousand
consultant return mails): **0** subjects carry a labelled code ("Code X" / "Status X"); 18 end in a lone letter A-D, and
in every one of them that letter follows a word such as "Part" (9), a dash (4) or another word (5): part / zone names,
not codes. Two rounds of pattern rules still produced codes from text that was not a code (Fable reviews of 769c805 and
dd2f9e3), so `zevbot/dc/mailcode.py` only does anything when `gmail.text_codes` is true (config, default false).

Even then it accepts exactly ONE template, matched over the whole subject (no trailing newline): `RE: <full
reference>_<NN> - Code <A-D>` ("RE: " optional, once; nothing before or after). The reference must have the project's
7-segment shape (PROJECT-SITE-TYPE-DISC-FROM-TO-NNNN, so a prefixed "X-<ref>" never matches) and its TYPE-DISC-NNNN
must be the mail's one key. Snippets are never a
source. The code is stored without a revision, handed out by `zevbot.dc.gmail` as `text_status` (never `status`), and
used by the lookup only for a revision whose return MASTER LOGS already holds, dated within 7 days, with no decision
(`zevbot.dc.service._text_code_ok`). Bench case `sub-50` checks that any code it ever takes agrees with MASTER LOGS.

Do not restart the bot for any of this: the lookup server reads the files per message.

## On-demand sync from WhatsApp (owners only)

`/sync`, `sync now`, `sync the logs`, `refresh the data`, `update master logs`, `sync mail` (and Arabic such as
`حدّث البيانات`, `مزامنة`, `زامن البريد`) start a round from the chat: `zevbot/dc/syncdesk.py`, the same
`autosync.locked_round` (same lock, hard timeouts, `STOP_BOT`) with a force flag, in a background thread. Only
owner / admin roles and `approvals.owners` may; another role that clearly asks gets one "Admins only" card; a mention
inside a sentence ("the sync failed yesterday?", "lip sync") is never an ask. A round already running gets one "Sync
already running" card.
- Mail rule: `sync mail` always includes the mail fetch; plain `sync` / `refresh the data` fetches mail only when it
  is older than 30 min (`dc_sync.ondemand_mail_age_minutes`); `sync the logs` never does.
- Usage guard (`claude -p` spends the owner's subscription): at most one forced fetch per 15 min
  (`dc_sync.ondemand_mail_gap_minutes`), globally (an automatic attempt counts) and per admin; inside the gap MASTER LOGS
  still run and the Mail row says when the next fetch is allowed. State: `state/dc_sync_ondemand.json`.
- Messages: a "Syncing" card only if the run takes over 3 s, then ONE result card (MASTER LOGS, Mail, Last sync in UAE
  time). Failures are a friendly card, no traces or paths. `"dc_sync": {"on_demand": false}` switches it off.
- Log: `logs/dc_sync.log` gets the usual counts line plus `trigger: on_demand` and the masked sender.
