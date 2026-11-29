# Zev Bot: the message catalogue

The texts the bot shows can be changed per profile, without touching code. Code: `zevbot/messages.py`.

## Where the texts are

* `zevbot/messages_default.json`: the built-in texts. Every key the code uses is here.
* `profiles/<name>/messages.json` (optional): a profile's own wording. It sits beside `profile.json`, so it is also
  found in the private profile folder. A profile without it behaves exactly as the defaults.

An override holds only the keys and languages it changes:

```json
{
  "closeout.closed": {"en": "Item *{ref}* is closed.", "ar": "تم إغلاق البند *{ref}*."},
  "noise.words.noise": {"en": ["sound"]}
}
```

* A text is a template with `{named}` fields. Use only the fields the default text of that key uses; you may leave one
  out. Number formats such as `{value:g}` work.
* A `*.words.*` entry is a list of words the user may type. The lists of both languages are accepted together.
  Texts that quote a command (for example `noise.reply.date`) must be reworded with it.
* Lookup for a language: profile, then built-in; then the same for English. An entry with English only is answered in
  English.
* A `*.rx.*` entry is a list of regex patterns (case does not matter). One that does not compile is refused.
* Keys starting with `_` are ignored (comments).
* The file is read once per process: restart the bot after a change.

## When something is wrong

Unknown key, missing field, bad template or pattern, unreadable file:

* the unit tests set `ZEVBOT_STRICT_MESSAGES=1`: `MessageError` is raised;
* the running bot logs a warning (key and field names only) and uses the built-in text.

## In code

```python
from zevbot.messages import msg, words
msg("closeout.closed", lang, ref=item["ref"])
words("noise.words.day")
```

Add a new key with its English default (and Arabic, where the bot answers in Arabic) first.

## What is in the catalogue

HSE noise (`noise.*`), SOR / NCR closeouts (`closeout.*`) and the gate pass flow (`gatepass.*`).
`tests/test_golden_texts.py` holds these texts word for word (the gate pass card calls it replays were recorded from
the scenarios of `tests/qa/gatepass_qa.py`). The closeout deadlines in the "added" reply are built from the profile's `closeouts.sor_hours` and
`closeouts.ncr_hours`, the same numbers the rules use: a SOR in working days when the hours are whole days
(`closeout.span.days.*`), otherwise in hours (`closeout.span.hours.*`; one / two / few / many are the Arabic plural
forms). The closeout command verbs (add / close / list open) are still patterns in `zevbot/closeouts/commands.py`.

Gate pass: cards and footers quote commands (/gp, EDIT, YES); reword them together with `gatepass.words.start`. The
router's own gate pass patterns (zevbot/router.py) are not in the catalogue. Card-expiry warning lines stay in code,
because the approvals engine reads them.

Not yet: the other desks.
