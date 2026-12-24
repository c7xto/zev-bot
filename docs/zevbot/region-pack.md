# Region pack and gate pass form template

Two kinds of data that are not the owner's project but are not code either.

## Region pack: `regions/<code>/region.json`

Everything that depends on the country. `ae` (United Arab Emirates) is the only one shipped. The profile key `region`
names it; a profile without the key gets `ae`, so no existing profile needs a change. Code reads it through
`zevbot/region.py` (typed getters, `rx()` for patterns, loaded once per process).

| Section | Holds | Used by |
|---|---|---|
| `emirates.full` | the names a prompt offers and a read may return | docread, smartread |
| `emirates.aliases` | every spelling or abbreviation -> the name on the pass. ORDER matters (longest first, then file order) | resolve |
| `emirates.short_to_full`, `misreads`, `arabic`, `arabic_typed` | short names, OCR misreadings, Arabic spellings on cards and in typed messages | smartread, plateread, correct |
| `id_number.*` | the national ID number (search, whole value, machine-readable lines) | ocr, docread |
| `phone_rx` | phone numbers painted on a vehicle (never a plate) | plateread |
| `cards.*` | card keywords, card kinds (ORDER matters), face phrases, identity words | ocr, listread |
| `labels.*` | the field labels on a vehicle registration card | ocr, plateread |
| `words.*` | units, filler words (English, Arabic), plant (machine) words | material, smartread |
| `tables.*` | delivery-note column headings and total rows | pdfpages |
| `prompts.*` | the regional parts of the model prompts | docread, smartread, listread |

A prompt stays a template in its module; `<<name>>` is replaced by `prompts.name`. The emirate list inside the two
read prompts is built from `emirates.full`. Patterns are Python regular expressions; the flags (ignore case) stay in
the code.

`tests/zevbot/test_gatepass_region.py` compares every prompt, pattern and list with what was hard-coded before the move
(`tests/fixtures/region_ae_golden.json`). Change a prompt or pattern on purpose, then re-capture:
`python -m tests.zevbot.test_gatepass_region --capture`.

### Not in the pack yet

A second country needs these too. They were left because they are message wording, command grammar or code shape:

* card and message texts that name "Emirates ID", "mulkiya" or a Dubai example plate (`flow.py`, `correct.py`,
  `rules.py`, `docread.FACE_WORDS` and the review notes, `service.FACE_LABELS`): they move with the message catalogue;
* the model prompts in `flow.py` (`EXTRACT_PROMPT`, one example plate) and the command patterns that include "mulkiya";
* field names and kinds in the read schemas (`mulkiya`, `emirates_id`, `plate_emirate`): internal identifiers;
* the plate shape (`resolve.parse_plate`: 3 to 6 digits, a 1-2 letter code), card face names, date formats;
* the name transliteration variants (`drivername._VARIANT_GROUPS`) and the handwriting fixes (`listread.ALIAS`);
* the ID number pattern in `zevbot/brain/vault.py` (a privacy mask, outside the gate pass).

## Form template: `templates/gatepass_form.json`

The layout numbers of both gate pass forms: page size, colours, line widths, font sizes, column edges, row heights,
text offsets, the signature boxes and the card grid. PDF points, origin top left. The wording stays in the profile
(`gatepass.form`), including the column widths of the access pass table, which sit next to their headings.

A profile that needs another layout adds `"form_template": "templates/gatepass_form.json"` to its `profile.json` and
puts that file in its own folder (a whole copy of the shipped file, then edited). A profile without the key uses the
shipped file, so no existing profile needs a change. A template with a missing key or a shorter list stops the bot at
start-up.

Moving a signature box or an approval row moves where the approvals helper stamps (`builder.SIGNATURE_BOXES`); keep the
two forms' boxes and table columns consistent.

`tests/zevbot/test_gatepass_form_golden.py` renders synthetic passes and compares the page drawing operations with the
ones the builder produced before the move (`tests/fixtures/gatepass_form_golden.json`).

## Damaged settings switch off the gate pass only

An unknown `region` code, an unreadable or incomplete `region.json`, a pattern that does not compile, or a broken form
template does not stop the bot. The pack is checked once per process; a bad one is replaced by an inert pack so that
imports still work (`zevbot/region.py`, `fault()`). `zevbot/gatepass/health.py` then reports the problem and:

* the pilot builds no gate pass flow and logs one `ERROR gate pass is OFF` line naming the file or key;
* `/gp` (and its aliases, or EDIT of a waiting pass) from a role that may prepare passes gets one "Gate pass
  unavailable" card (English / Arabic, in `health.py` until the message catalogue takes it);
* the lookup tools answer "I can't prepare gate passes right now";
* with a broken form template, stamping a signature is refused (the boxes cannot be trusted).

Fix the file and restart the bot. `tests/zevbot/test_gatepass_broken.py` covers these cases.

