# Correction and lesson bank

Gate pass learns from its own corrections (`zevbot/gatepass/correct.py`). This bank does the same for the rest: document
control answers, file requests and cover sheets. It is local, masked and **off by default**:

```json
"brain": {"lessons": {"enabled": true}}
```

The bot reads the switch when it starts; the panel reads it live. A lesson only proposes: it sends nothing, approves
nothing and changes no answer. Claude can look lessons up with `lessons_search` (see "Use and review").

## Capture

`zevbot/brain/lessons.py`, called from `Pilot.intake` for a typed direct message of an **owner or admin** (not during gate
pass mode, not for catch-up messages). Capture is silent: no message, no suffix, and the message is handled as usual.

1. The card corrected is the one the message swipe-replies to, else the bot's last message in that chat when it is under
   5 minutes old. It must be a document control, file or cover sheet message. Gate pass messages are left out.
2. Rules decide `yes` / `maybe` / `no` (English and Arabic). `no`: any question, a request, thanks, an apology,
   "no problem", "wrong number", anything over 30 words. Rules match from the start of the message, so "the contractor
   used the wrong item" is not one.
3. `maybe` is asked once of Claude (`haiku`, the owner's subscription, `zevbot/llm.py`), only for a swipe-reply, on its
   own thread. Without a clear `true` nothing is stored. One call at a time and at most 3 per sender per 10 minutes;
   over that the message is skipped. A capture waits 0.5 s at most for the log's lock, else the lesson is dropped.

## What is stored

`<brain dir>/lessons.jsonl` (under the state folder, outside Git; at most 2000 lines), one line each:

| field | what |
|---|---|
| `feature` | `doc_control`, `file_request`, `cover_sheet` |
| `trigger` | the sender's message before the card, as a pattern (`status of <ref>`) |
| `said` | the first lines of the card |
| `correction` | the owner's or admin's words |
| `refs` | document references involved |
| `by` | the role only |
| `via` | `rules` or `claude` |
| `status` | `proposed`, `approved`, `rejected` (role `owner` starts approved, `admin` proposed) |
| `at`, `id` | UTC time, random id |

**Masking is an allow-list.** Only common document control and building words, references, revision and code marks and
small numbers are kept; everything else becomes `…`. So names, phones, plates, emails and most title words are never on
disk. A year-like number (2020-2049, also a plate) stays only next to a month or "date"; material words that are also
surnames (wood, stone, glass, steel, marble, block, wall, pool, fountain, grass) only after "the" / "a" / "an" or before
a unit. The cost: a correction that turns on an unusual word loses that word. Add words to `_EN_WORDS` / `_AR_WORDS`
when that matters.

## Use and review

- `lessons.for_prompt(feature, query, k, cfg=cfg)`: approved lessons that share a word or reference, as text marked
  untrusted. Not called yet.
- MCP tool `lessons_search` (`zevbot/lookup_server.py`): read-only, owner / admin, only with the switch on. The
  chat model may call it when `brain.persona.enabled` is on too; the agent may call it with the lessons switch alone.
- Panel page **Lessons**: newest first (300), filter by feature, approve / reject / delete (panel login). Each change is
  in the activity log without the lesson's text.
- Brain snapshot: `bank_lessons` = counts by feature and status only.

## Check

```
python -m bench.lessons_bench                 # exit 1 when any non-correction is captured
python -m bench.lessons_bench --write-cases   # also <private>/bench/cases/lessons/dialogues.jsonl
python -m unittest tests.zevbot.test_brain_lessons
```

The bench dialogues are synthetic and written with the rules, so its 100% is a regression guard, not a measure on real
chat. Review the `proposed` and `claude` lines after the switch is on.

## Not covered

- Voice notes (only typed text is looked at).
- A "Noted" suffix on the bot's reply: left out, so no reply changes.
- Wiring into prompts.
