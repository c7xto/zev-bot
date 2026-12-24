# HSE closeout tracker (Phase 5 F6a, legacy parity)

A tracker for SOR / NCR items, kept as a local JSON file outside Git (the pilot's state folder, `closeouts.json`; or
`closeouts.store_path`, which must be outside the repo). The closeout .docx builder is NOT part of this: it waits for the
templates.

## Commands (WhatsApp, English and Arabic)

Only `owner`, `admin` and `hse_officer` (the roles that hold the closeout tool, `zevbot/roles.py`). Any other sender's message goes on
as before. Deterministic: the model is never called.

| Say | Does |
|---|---|
| `add SOR <ref> <short text>` / `add NCR <ref> <text>` | opens an item and replies with its due time |
| `close <ref>` | closes it. A reference this tracker does not hold that does not start with SOR / NCR / HSE (`close MIR-0045`, `close GP-1014`, `close 1014`) is left to the normal route: it is a document-control or gate pass word |
| `list open` (also `list open items`, `show open closeouts`) | the open items, most overdue first, compact. "open NCRs" / "list open SORs" stay document-control questions |
| `أضف SOR <ref> <نص>` (`ملاحظة` = SOR, `عدم مطابقة` = NCR), `أغلق <ref>`, `قائمة المفتوحة` | the same in Arabic |

Only these verbs (no `new`, `log`, `closed`). A reference needs a digit, and an ADD's reference starts with a letter (`HSE-0012`, `N-7`; a `,` or `:` may follow it): `add SOR 3 workers without helmets`, `add SOR 1.5m trench` and `add sor 2pm meeting` are sentences, not references. A CLOSE is claimed by the router (and answered) only for SOR / NCR / HSE references or ones the tracker holds. Arabic digits are the same reference. A closed reference may be added again. The commands are parsed for the allowed roles only, in the pilot and in the router rule: a DC user's `close MIR-0045` stays a DC question.

## Due rules (Dubai time, `zevbot/dc/cutoff.py DUBAI`; `zevbot/closeouts/rules.py`)

- **SOR**: due 3 working days (72 working hours) after it was opened. Not closed by then, it becomes an **NCR** (the next read of the
  tracker turns it; its NCR clock starts when the SOR ran out).
- **NCR**: due 48 working hours after it was opened.
- **Sundays do not count**: the clock skips Sunday midnight to midnight; an item opened on a Sunday starts on Monday 00:00. A due time of
  exactly midnight reads as the end of the day before ("Tue 17 Nov 24:00").

## Reminders (off by default)

`closeouts.reminders_enabled` (default **false**) and `closeouts.reminder_jids` (default **empty**: nothing is ever sent; sending to a
new recipient needs the owner's written OK, and the recipient must also be in `allowed_recipients`).

- Every `reminder_every_days` (3) days at `reminder_time` (09:00 Dubai), open items only; a PC switched on more than `max_late_hours` (12) after 09:00 skips that run (closed ones are skipped; an item opened today
  waits for the next run). Nothing open: nothing sent.
- ONE compact message per recipient per run (header, the list cut at `max_items`, then "+N"), through the normal Outbox: pacing,
  rate limit and the daily cap apply, key `notice:closeout:<date>:<recipient hash>` so a restart never repeats a run. A run that was refused or
  blocked (the bridge is down) is not counted: it is retried an hour later under a new key (`:1`).
- The last run date is in the tracker's own file: a restart keeps the cadence.

```json
"closeouts": {"reminders_enabled": false, "reminder_jids": [], "reminder_time": "09:00", "reminder_every_days": 3,
              "language": "en", "max_items": 12}
```

## Files

`zevbot/closeouts/rules.py` (due maths), `tracker.py` (store + add / close / open_items, the SOR -> NCR turn), `commands.py` (parse,
texts, handler), `reminders.py` (the run). Hooks: `zevbot/pilot.py` (intake after the approval words and corrections; `tick`),
`zevbot/router.py` (rule `closeout_command` so the commands are never a DC question or a gate pass). Tests:
`tests/zevbot/test_closeouts.py`; bench cases `bench/cases/closeouts.jsonl`.
