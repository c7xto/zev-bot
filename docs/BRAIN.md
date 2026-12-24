# Bot brain (counts-only growth page)

A local page that shows what the bot knows, what it can do, what it has learned and how healthy it is, and how that
grows. Everything stays on the owner's PC: the files live in `../zevbot-state/brain/` (outside Git) and the page
makes no external request.

| File | What |
|---|---|
| `brain.json` | the latest snapshot (overwritten) |
| `history.jsonl` | one counts-only line per snapshot (growth) |
| `bench_history.jsonl` | one counts-only line per `python -m bench.run` that writes reports (reports get deleted, this stays) |
| `nightly_history.jsonl` | one counts-only line per night from `scripts/brain_nightly.py` (last 400 kept) |
| `tests.json` | the last recorded test run (`python -m zevbot.brain.snapshot --record-tests N --failed M`) |
| `brain.html` | the page, one file, no scripts, readable on a phone |

## Run

```bash
python -m zevbot.brain.snapshot          # snapshot + history line + page
python scripts/brain_page.py            # page only, from the files already there
```

`python -m zevbot.dc.sync` runs the snapshot at its very end (guarded, never blocks the sync). The control panel links
the page as "Bot brain" (`/brain`, same login, 127.0.0.1 only).

## Sections

- **Knowledge**: references, revisions, MASTER LOGS rows, mails indexed, newest mail date, last MASTER LOGS and mail
  sync (gmail index, read-only), gate passes issued and approvals done (approvals store, read-only).
- **Skills**: each capability with a status (live / off / building) and its latest bench accuracy, plus a sparkline from
  history. Status: `building` until its files exist, `off` when its config switch is off, else `live`. Accuracy comes
  from the newest `bench_history.jsonl` line (DC English / Arabic / bare number groups, gate pass F1, approval F1) and
  the newest `bench/reports/submittals-*.json`; with no history it falls back to the newest committed report.
- **Lessons learned**: count of lines and lessons in `bench/live/LESSONS.md` and the five newest as id (`L<n>`) and one
  fixed category (Gate pass, Arabic, ...). The lesson text is never copied.
- **Correction bank**: `brain.json` holds `bank_lessons`, counts by feature and status only ([BRAIN_LESSONS.md](BRAIN_LESSONS.md)).
- **Health**: tests defined (count of `def test_*`) and last recorded run, hallucination rate, intent accuracy, DC
  correctness, gate pass F1.
- **Growth**: deltas against the previous history line, and a timeline.

## Redaction rule

Counts and labels only. No subject, name, phone number, address or message text. Every string is checked before it is
written (`zevbot.brain.snapshot.scrub`): an `@` (or the full-width form), a run of 9 or more digits (after removing zero-width characters and separators, and reading full-width and Arabic digits),
or a run of 4 words of a known mail subject (read from the index, used only to compare) is replaced by `[removed]`. `tests/zevbot/test_brain.py` fails if a
snapshot field holds any of them.

## Robustness

The index is opened once, read-only, with a 0.5 s lock timeout; the snapshot at the end of `zevbot.dc.sync` runs in a
daemon thread and is abandoned after 12 s. Bad lines in `history.jsonl` / `bench_history.jsonl` are skipped. A history line
is written only when a count or a skill changed (last 2000 lines kept). Held-out and `--cases` bench lines are kept but
not used for health. Nothing is written when the state folder does not exist.

## Nightly check (`scripts/brain_nightly.py`, task `ZevBot-Nightly`)

Offline, no Claude calls, below-normal priority. Each step runs in its own child process with a time box (vault 15 min,
recall 3, router 15, lessons 2, file index 5, snapshot 3; the task limit is 60 min), logged to `logs/brain_nightly.log`:

1. incremental vault build; 2. vault recall@3 bench; 3. offline benches: router/intent (`bench.run` offline, also adds a
`nightly`-tagged line to `bench_history.jsonl`), lessons capture bench, file index bench (synthetic tree in a temp folder);
4. brain snapshot; 5. one counts-only line in `nightly_history.jsonl`, then the page is redrawn.

It skips cleanly (exit 0, one log line) on battery, or while a `unittest`/`pytest` run or a release/start/stop script is
running (`--force` overrides). `--dry-run` runs the read-only steps against the live state and writes nothing.

**Regression check.** Tonight is compared with the median of the previous 7 nights (one line per day). A drop of more than
`brain.nightly.drop` (default 0.03, absolute) in recall@3, route accuracy or lessons precision, or any hallucinated claim
above 0 (the offline bench, which needs no history), is a regression. A step that failed or timed out has no value and is
shown on the page as amber, never as a regression.
A slow slide drags the 7-night median down with it, so a metric is also flagged on the night it gets more than twice
`drop` under the usual best of the last 30 nights (median of the three best); it is not repeated while any of the last 7 nights was already that low.

**Notice.** Only when `brain.nightly.notify` is true (default false): ONE owner card per night through the watchdog's
outbox path (same gates, pacing and daily cap; the last cap slot is left to the pilot): `**Brain check: drop found**` and
up to 3 lines of rates. Otherwise the regression is only shown on the page. The task runs at 01:30, so the card arrives
at night: leave notify off, or move the trigger, if the owner does not want that.

**Page.** The "Nightly check" section of `brain.html`: last run, drop banner, the five latest rates, 14 night dots
(green ran, red drop found, amber step unfinished) and a trend line per metric. No script, no external request.

**Install** (owner approval first; run from the main checkout): `powershell -ExecutionPolicy Bypass -File scripts\install_brain_nightly.ps1`
(asks YES; `-DryRun` prints only; `-Uninstall` removes it). It supersedes `scripts/vault_nightly.py` and its unused task XML.
