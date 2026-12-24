# Phase 2: submittal tracking (design)

Status: slice 1 (pending with the consultant, discrepancy notes) is merged. Slice 2 (sections 8 and 9) wires the
WhatsApp questions and builds the morning digest. The digest is OFF until the owner sets `digest.enabled`.

Phase 1 answers "what is the status of X". Phase 2 answers "what needs my attention": what has been with the
consultant too long, what came back, which revisions exist, and where the mail and MASTER LOGS disagree.
Everything is read-only against MASTER LOGS. The bot never edits, repairs or re-saves the workbook. Codex is the
only writer of the master (demo-logging skill, 5b), and Claude and the bot only report.

## 1. Sources (unchanged, reused)

| Source | Read by | Role |
|---|---|---|
| MASTER LOGS (`paths.master_logs`) | `zevbot/dc/xlsx.py` + `masterlogs.py` (byte-copy, parse the copy, delete the copy) | Register of record: refs, revisions, sent / return dates, status |
| Gmail index (`paths.gmail_index`) | `zevbot/dc/gmail.py` (read-only, `mode=ro`) | Evidence of events: submission, return, withdrawal mails with the indexed rev and code |

Reused as they are, with no new parser:
- **References:** `refs.py`'s one family rule. A typed key resolves with `resolve_logged`. A mail filed under
  another spelling (66 / 066 / 0066) joins a logged item only through `mail_belongs`, through
  `DCService._email_events`. A key that only a mail mentions is never an answer.
- **Dates:** `cutoff.effective_log_date` turns every mail timestamp into the date the log would show: Dubai
  time, 16:00 on weekdays, 10:00 on Saturday; the consultant's Sunday mail counts as Monday. At exactly 16:00 or 10:00, and for our own
  Sunday mail, both days are accepted (`cutoff.candidates`). A 1–2 day gap from the raw mail date is
  normal and is not an error.
- **Revisions logged twice:** `service._prefer_row` decides which row stands. The owner's withdrawn rule applies:
  the row logged later wins between a withdrawn row and a reissue.
- **Status:** `codes.status_code` / `plain_status`. B = Approved as noted. Raw codes are never shown.
- **Freshness:** `GmailIndex.info()`. If the index is stale (more than 48 h) or missing, answers use MASTER LOGS
  only, give no discrepancies, and say so in one line.

## 2. Data model (derived in memory, nothing persisted in the slice)

```
Submittal      key (TYPE-DISC-NUMBER, from refs.py), full ref, type, discipline, title, sheet
 └─ Revision   rev_num, rev text, the standing log row (sheet,row), sent date (+ source: "submitted" or
               "consultant_received" = KES hard-copy stamp on MT/MS/SD/TEC sheets), log status code
     ├─ Return      date (log) and/or return mail (effective date, mail time, indexed code or none)
     ├─ Withdrawal  log status W and/or withdrawal mail
     └─ MailEvent   submission / return / withdrawal mail: message id, Dubai time, effective date,
                    rev_known (rev given per reference, or the mail names one reference only)
Status         derived per revision:
                 with_consultant  sent, no return date, code UR or empty
                 returned         return date or decided code (A/B/C/D/R/FI ...)
                 withdrawn        code W
                 on_hold          HOLD
                 unknown          no sent date, or a status the code table does not know
Discrepancy    a NOTE {kind, key, rev, log side, mail side, mail id, severity}. It is never an edit and is
               never written into MASTER LOGS.
DigestSnapshot (digest only; NOT built in the slice) the last digest that was sent, so "nothing changed" can be
               decided without guessing:
                 sent_at (Dubai), the MASTER LOGS stamp (mtime + size), the mail sync time,
                 pending set {key, rev_num, sent},
                 returns seen {key, rev_num, effective date},
                 open notes {kind, key, rev_num, message_id}
```

Digest snapshot store (built, section 9):
- **Location:** `dc_digest.json` in the pilot's state folder (`.sessions/`, gitignored), or `paths.dc_digest`. It holds
  company refs, so it is never committed. One JSON file, written atomically (temp file + replace). The snapshot only
  advances after the outbox took the digest, never before.
- **Next digest:**
  - it is computed fresh and compared by set: new pending items over 14 days, items no longer pending, new
    returns, new notes and closed notes;
  - all empty: no message (the owner rule is one message per event, so nothing is not an event);
  - else one message with the changes first, then the standing counts.
- **Missing or unreadable snapshot:** the digest is sent in full (fail open to "tell the owner") and the snapshot
  is rebuilt. Mail data is stale: the digest says so, and the snapshot keeps its mail part unchanged, so no
  return is "new" twice.
- **Guards:** the digest's own send and the snapshot are the only writes in Phase 2, and both stay outside MASTER
  LOGS and the Gmail index.

The "ball in court" for the latest revision:
- with the consultant (`with_consultant`);
- with us (returned C or D, so a resubmission is due);
- closed (A, B, R, FI);
- withdrawn;
- unknown.

## 3. What the bot can answer (WhatsApp, admin only, one message per event)

| Ask | Answer | Slice? |
|---|---|---|
| "what's pending with the consultant over 14 days" / "pending > 30 days" | Count + oldest first (max 8): ref, rev, short title, days, since date. Items that a return mail says came back are left out and counted in one line. | **yes** |
| "any discrepancies" / "is the log up to date" | Count per kind + up to 8 notes, worst first | **yes** |
| "what came back today / yesterday / this week", "what was rejected this week", "what was approved last week" | Verdict first, then the returns of that period (log, plus return mails the log does not hold yet, marked). A return with no decision is never counted as rejected or approved. | **yes (slice 2)** |
| "Rev history of X" | Already covered by `dc_timeline` (Phase 1) | done |
| "what do we need to resubmit" | Latest rev returned C or D with no newer revision | next |
| Daily digest to the owner (one message, at `digest.time`) | What changed since the last digest (section 9); nothing changed = no message. It goes through the outbox, so the daily cap and DRY_RUN apply. | **yes (slice 2)** |

Display rules are the same as Phase 1: single asterisks, no tables, at most 900 characters, plain status words,
and a Mail row (`checked up to 12 Nov 21:20`, or that the mail data is old or missing).

## 4. Discrepancy detection (notes only)

Per logged key of the submittal types (SD, MAT, PRQ, MS, TEC, SAM, RFI), per revision, only for mails with a
known revision:

| Kind | When | Severity |
|---|---|---|
| `return_not_logged` | A return mail for Rev N; the log has Rev N with no return date and status UR or empty; the mail's effective date is on or after the log's sent date, and before today | high |
| `status_mismatch` | A return mail with an indexed code for Rev N, the same event (within 7 days of the log's return date), and the log code differs | high |
| `rev_not_logged` | A return mail whose revision is given per reference (the consultant's return table) names Rev N, where N is higher than every logged rev of the key | high |
| `rev_named_in_mail` | The same, but the revision comes from the mail as a whole (a subject line), or from a submission mail. The owner's record shows subjects can carry a labelling slip (a technical submittal sent as "_03" was formally Rev 02), so this is only "check the cover". | low |
| `withdrawal_not_logged` | A withdrawal mail for Rev N; the log has Rev N, not W, and no return date; and no reissue after it (owner rule "if it is withdrawn, replace that with the latest": Rev N issued again later in the log or by a submission mail, or a newer revision issued on or after the withdrawal, means no note and the item stays pending) | high |
| `return_date_differs` | Same event (7 days or less), and the effective return dates differ | low |
| `sent_date_differs` | The same, only on sheets with a real "Submitted" column. KES Received Date is the hard-copy stamp, so a difference there is expected and is never flagged. | low |

Guards (accuracy over coverage):
- A mail with no revision, or a multi-reference mail with only a mail-level revision, is never tied to a
  revision. It is counted as "not compared".
- A mail more than 7 days from the log date is a different event, so it gives no date or status note.
- A return mail dated before that revision's logged submission is inconsistent and is skipped (counted).
- Twins (031 and 0031 both logged) never share a mail (`mail_belongs`).
- Today's mails are not flagged: the log is updated the same day. `grace_days` = 1, configurable.
- Mail text is never shown, and instruction-like mails are dropped by the index reader.
- With stale or missing mail there are no notes at all.

Wording, e.g.: "MASTER LOGS has no return for MAT-LAN-0101 Rev 02. Email shows KESTREL returned it on 12 Nov
2026 (decision not in the mail index)." Only 46 of about 1,200 indexed return mails carry a code (counted
13 Nov 2026), so most notes honestly say "decision not in the mail index". The bot never guesses a code.

## 5. Read-only boundary

- MASTER LOGS is read through a temp byte-copy only, as in Phase 1. No lock is taken and nothing is written.
- The Gmail index is opened `mode=ro`. The slice writes nothing: no discrepancy store writes, and no changes
  to the index.
- The only local write is the existing parsed-row cache in `.sessions/` (gitignored).
- There is no "fix it" command. A write request gets the Phase 1 refusal. Fixing the log stays with Codex /
  the owner, who receive the notes as a report.

## 6. Risks

| Risk | Mitigation |
|---|---|
| A wrong revision from mail (a subject slip, a mail-level rev on a multi-ref mail, or a missing rev read as 0) gives a false "not logged" | Only a per-reference revision can claim a missing revision; subject revisions are "check" notes; unknown-rev mails are never compared. A subject slip that names the open revision can still give a wrong `return_not_logged`; the guard is that the mail must be dated after that revision's submission. Phase 1 `_merge` still reads a missing rev as 0 (follow-up). |
| The hard-copy date (KES Received) vs the email soft-copy date looks like a mismatch | `sent_date_differs` only runs on "Submitted" columns |
| Age counted from a different event | Age = today minus the logged sent date of the standing row for the latest rev; the source is named in the item |
| A wrong pending status when the log status is free text | Only code UR or empty counts as pending. Unknown text is counted as "not clear", never listed as pending. |
| Mail is newer than the log (returned today) | It is left out of "pending" with a one-line count, and becomes a note after the grace day |
| Speed: the discrepancy scan takes 3–5 s for about 1,000 keys (one SQLite query per key and spelling); pending takes under 1 s | Fine for a digest or a one-off ask. A bulk mail read is the next optimisation. |
| Private data in Git | Fixtures are synthetic (`ZZ-TEST`). Real bench cases hold rules, not references. Reports hold counts only. |
| The digest spams the owner | One message per day, through the outbox cap; skipped when nothing changed against the stored snapshot (section 2), written only after a send was accepted |
| Withdrawn rows reused (owner rule) | `_prefer_row` (the row logged later wins), as in Phase 1 |
| "came back" read from a message about a truck or a worker | The "came back" family counts only after what / which / anything, or next to a submittal word; a yes/no question is never taken; bench cases `sa-040..042` |
| A list question taken from the lookup that already answers it ("which submittals are under review?") | The new rule needs a consultant word, an overdue / not-returned phrase, or a return / rejection / approval word with a period. Everything else keeps its old rule (`dc_pattern`, `dc_more`), tested in `TestRouterRule` |
| The digest goes out twice after a restart, or never after the PC was off | Section 9: one state file + the outbox's persisted idempotency key; late send up to `max_late_hours` |
| The digest eats the daily cap the replies need | `min_cap_headroom` (5): it waits while fewer sends are left |
| A log quirk guessed into a fact | Quirks are listed as quirks ("holds two different items"), never resolved; a title overlap under 25% of the shorter title is needed |

## 7. First slice (this branch)

Real data on 13 Nov 2026 (counts only):
- 997 tracked submittals; 88 open with the consultant, 21 of them over 14 days, 7 over 30 days.
- 1 item is left out because the mail shows it returned.
- 1 high note (`return_not_logged`). Low notes: 4 subject-only revisions, 52 return-date and 23 submission-date
  differences.
- 235 mail events had no revision usable for that reference, so they were not compared.
- Bench: 7/7, 0 hallucinations, 0 missed.

Code:
- `zevbot/dc/submittals.py`: `SubmittalTracker(svc)`.
  - `.pending(role, min_days, limit=20)` gives `{tool: dc_pending, status, display, items, mail_ahead, count,
    counts, email_data}`.
  - `.discrepancies(role, severity="high", limit=50)` gives `{tool: dc_discrepancies, status, display, notes,
    count, counts}`. The high display ends with one "Also to check" line that counts the low kinds.
  - Both use the admin gate and the fixed unavailable text.
- `zevbot/dc/gmail.py`: events also carry `rev_known`, `rev_source` ("ref" / "mail" / None) and `n_refs`. These
  are additive; existing callers are unchanged.
- `scripts/submittals_check.py`: local check. It prints counts by default and `--show` prints the displays
  (company data, keep local).
- Tests: `tests/zevbot/test_submittals.py` on synthetic fixtures. `tests/bench/test_submittals_bench.py` checks
  that the bench scorer catches made-up notes and dropped items.
- Real bench: `bench/cases/submittals/synthetic.jsonl` + `python -m bench.submittals`. Every listed item and every note
  is checked against the raw log rows and the raw mail table, read independently of the tracker. Hallucinations
  must be 0.

Slice 1 is merged (see git history). Slice 2 follows.

## 8. Slice 2: the questions on WhatsApp

Code: `zevbot/dc/submittal_ask.py` (parse + render, English and Arabic), `SubmittalTracker.returns()`, the router rule
`submittal_list` (`zevbot/router.py`), and `Pilot._answer_submittals` (`zevbot/pilot.py`).

- **Routing.** `Router.rule()` returns `DC_LOOKUP` with rule `submittal_list` and the parsed question
  (`extra["ask"]`) for a role with DC rights (owner, admin, dc). The pilot answers it **from code, with no model
  call**: one reply, in the language of the question (Arabic letters = Arabic), refs, codes and dates in Latin. When
  the data cannot be read, or for any other question, the message goes the old way (the model with `dc_lookup`).
  "status of X" and every question with a reference stay on `dc_lookup`.
- **What is never taken (Fable review of f69aa81).** The rule is skipped when the message has gate pass words, a plate
  or a gate pass short form, while a gate pass request is open, and while the router's "gate pass or submittal?"
  question waits (the pilot checks both before it asks the router's code rules; it never calls `route()`, which would
  ask the classification model a second time for an unmatched message). The question must name no topic:
  after the cue words (what / which / any, the period, pending / returned / rejected / approved, consultant, submittal
  words) are removed nothing may be left, so "was the MS ever approved by the consultant", "driver returned yesterday
  with the scaffolding", "I am with the consultant now" and "المورد رجع اليوم" keep their old route. A return,
  rejection or approval question also needs a list shape (what / which / any first) or a submittal / consultant word:
  "approved today" or "موافق اليوم" alone is not a question. Checked against every bench text for owner, admin, dc,
  site and viewer, with and without an open request: only the intended list questions moved, all from the router's
  question, the general `question` / `dc_pattern` rules or CHAT for a role without gate pass rights.
- **Questions understood** (English and Arabic, spelling variants and Arabic-Indic digits folded):

  | Kind | Examples | Answer |
  |---|---|---|
  | pending | "what's pending with the consultant", "... over 14 days", "overdue submittals", "المعلقة عند الاستشاري أكثر من اسبوعين" | `pending()`: oldest first |
  | returned | "what came back today / yesterday / this week / last week / in the last 7 days", "شو اللي رجع اليوم" | `returns(kind="returned")` |
  | rejected | "what was rejected this week", "ايش اللي انرفض هذا الاسبوع" | code D only |
  | approved | "what was approved last week" | codes A and B |

  A week starts on Monday (Dubai). "Rejected" never includes "revise & resubmit" (C): when nothing was rejected the
  verdict says what did come back ("No rejected submittals this week. 4 came back: 3 approved as noted, 1 revise &
  resubmit.").
- **Style (as `zevbot.dc.answers`).** The verdict is the first line (count + period), then at most 8 lines, then
  "Send LIST for all N." when there are more, then the Mail row ("checked up to 13 Nov 06:00", or the stale /
  missing sentence). At most 900 characters.
- **LIST.** A bare LIST / القائمة right after such an answer (15 minutes, same sender) answers the same question in
  full: as many lines as fit one message (`max_reply_chars`), then "Narrow it: pending over 30 days." Any other
  message from that sender ends the context, so a LIST after a normal lookup still goes to the lookup. The memory is a
  small file (`dc_submittal_ask.json`, keyed by the keyed sender hash, never a number).
- **Unknown stays unknown.** A mail return with no indexed decision is listed as "decision not recorded yet" and is
  not counted as rejected or approved (the answer says how many it left out); a return whose revision comes from a
  subject line, or from a multi-reference mail, is not listed.

## 9. Slice 2: the morning digest

Code: `zevbot/dc/digest.py` (`DigestJob`, `diff`, `compose`, `DigestStore`), `SubmittalTracker.snapshot()` and
`log_quirks()`, started from `Pilot.tick()` (the scheduler step that also runs the approvals timers, every 5 minutes
and once at start).

- **Snapshot.** For every tracked submittal's latest revision: state (pending / returned / withdrawn / hold /
  unknown), status code, dates; plus the overdue keys, the high mail-vs-log notes and the log quirks. The same
  classification as `pending()`.
- **Diff since the last digest.** New submittal or new revision; returned (pending -> returned, with the status);
  other status changes; reissued (withdrawn -> pending / returned, or withdrawn -> a new revision; owner rule "the
  latest replaces the withdrawn");
  newly over `overdue_days`; new notes; new log quirks. Nothing changed = no message, the snapshot still advances.
- **Log quirks, reported not guessed.** `two_items`: one reference number whose rows carry clearly different titles
  (the owner's #17: a reference holding two different items); `duplicate_rev`: one revision logged on more than one
  row. They are named once, when they first appear.
- **The message.** One, to the owner only (`owner_jid`; there is no setting for another recipient), at most 900
  characters: the sections
  that have something (back from the consultant, new, reissued, status changed, newly overdue, email ahead of the log,
  log quirks; three refs each, then "+N more"), then "Still with KESTREL: N (M over 14 days)", "Send LIST for the full
  detail." and the mail age. The first digest only has the standing line. No PDF is attached: the detail is one LIST
  away (up to `max_reply_chars`), so the scheduled file class (`files.scheduled`) is not needed.
- **Delivery.** Through the normal Outbox: every gate, pacing, rate limit, and the daily cap (it counts as a send, and
  it waits while fewer than `min_cap_headroom` sends are left). Idempotency key `notice:digest:<date>`; a `notice:` key
  never triggers the "my last reply may not have arrived" line.
- **PC off.** The first tick after the PC (or the bot) is back sends the day's digest late, once, up to
  `max_late_hours` after `digest.time`; after that the day is closed as missed and the snapshot is not advanced, so the
  next digest covers both days. A send that failed after the transport was tried (connection refused, an HTTP
  error) closes the day without advancing the snapshot, so its changes come in the next digest. **Never twice:** the state file records the day as done; a restart between queueing
  and closing finds the outbox row (persisted) and closes the day without sending; a duplicate key is refused by the
  outbox. A send that was stopped before the transport (bridge still reconnecting, daily cap) is retried under a new
  key every `retry_s`, up to `max_tries`; a send that reached the transport, or may have, is never repeated.
  An item left queued or held in a process that then stopped never reached the transport, so it is retried too.
- **Stale mail.** On a morning with stale mail data the notes are carried over from the last snapshot, so a
  fresh morning after it does not announce every old note again.
- **Config** (`config.example.json`, block `digest`): `enabled` (false), `time` ("07:30", Dubai),
  `overdue_days` (14), `max_late_hours` (12), `language` (en | ar), `min_cap_headroom` (5); `paths.dc_digest` moves
  the state file. Nothing is sent while `SEND_ENABLED` is false / `DRY_RUN` is true: the digest lands in
  `out/dry_run.jsonl` like every reply.
- **Limits.** The digest compares two snapshots, so it only sees changes MASTER LOGS and the mail index show; a log
  repaired by Codex (a removed row) is not reported. A new log quirk is reported once, and a changed one again.

Tests: `tests/zevbot/test_submittal_ask.py`, `tests/zevbot/test_digest.py`, `tests/bench/test_submittal_asks_bench.py`.
Bench: `bench/cases/submittal_asks.jsonl` (router, intent only) and `bench/cases/submittals/synthetic.jsonl`
(`python -m bench.submittals`): every question's items against an independent restatement of the rules from the raw
rows and mails, every reference in a reply must be a logged one, the digest's standing numbers must equal the truth,
and a second tick or a restart must not send again.
