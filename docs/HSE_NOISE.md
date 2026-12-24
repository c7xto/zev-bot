# HSE noise report (Phase 5 F3)

Port of the previous system's day / night noise monitoring report. Code: `zevbot/hse/noise.py` (slots, numbering, the .docx),
`zevbot/hse/noise_ocr.py` (reading a meter photo), `zevbot/hse/noise_desk.py` (the WhatsApp side), wired in
`zevbot/pilot.py` (`_run_noise`).

## Who and how

- Owner, admin and hse roles, in a **direct chat** only. No group capture, nothing scheduled, nothing sent on its own.
- Meter photos they send are read once with local OCR (rapidocr, no network) and kept in
  `<dir>/noise_photos.json` (path, burned-in time, reading). A meter photo is one with a dB reading AND the
  meter maker's name or a burned-in time; anything else (a delivery note, a price tag, a truck photo) goes the
  normal way. Meter photos get no reply and never reach the model or the gate pass flow.
- `noise day [date]` / `noise night [date]` builds that report from the sender's own meter photos and answers with
  **one** message: the report file, with a caption naming the report, its number, every empty slot and any photo not
  used (no slot for that hour, a second photo for an hour, no readable time, timed outside the report).
- The command is `noise day` / `noise night` alone or followed by a date; "noise day and night is too loud" is chat.
- Dates: `16/11`, `16/11/2026`, `16 Nov`, `yesterday`. A date without a year is the latest one not after today. No
  date: day = today; night = last night before noon, tonight after noon.

## Rules (from the legacy bot)

- A photo's time is **only** the time burned into it (OCR; misreads like `0ctober` / `N0vember` handled; the
  weekday on the photo must match its date; a date line is joined only with the time line right after it). Never the
  message time or the file time: unlike the legacy bot, there is no fallback, so a photo with no readable time is never placed.
- Day 06:00-18:00: slots 06, 07, 08, 09, 10, 11, 12, 14, 15, 16 and the 17:00 cell. Night 18:00-06:00: slots 18, 19,
  20, 21, 22, 23, 00, 02, 03, 04 (10 slots, **no 01-02**) and the 05:00 cell. One photo per hour (the earliest).
  A photo is never moved to another hour.
- The full photo, stretched to the slot (`photo_mode=match`). An empty slot stays empty (a plain blank, never the
  template's sample photo) and is listed.
- No report for a Sunday night. A Sunday has no report number, so no Sunday day report either.
- At least 3 meter photos (legacy: fewer means no work that day).
- Numbering continues from the last real report: `hse.noise.next_number` `{"day": n, "night": n}` is the number of
  the first report built, whatever its date (set it for the report you build first; the legacy bot anchored a number to a
  date, this port numbers from the first build); after that one number per Mon-Sat day from the last numbered date (the legacy bot verified this on
  200+ real reports). The same date keeps its number. A date before the last numbered one is refused. **No default**:
  without `next_number` the report is refused, never numbered by guess. Numbers live in `<dir>/noise_numbers.json`
  and are recorded only once the file exists. A damaged `noise_numbers.json` is never read as empty: the report is
  refused and the file left as it is (a damaged photo index leaves photos to the normal path).
- "Has the noise level exceeded the permissible limit?" is never fixed text. Each placed reading (the dB number read
  off the meter) is checked against its slot's limit: the form's SOP table gives Day 7 a.m. - 8 p.m. and Night
  8 p.m. - 7 a.m., with the numbers in config `hse.noise.limit_day_db` / `limit_night_db` (copy them from the form's
  table; both are needed). Any reading over its limit: **Yes**, and the caption names those slots with reading and
  limit. Every reading of the report's window read (placed or not: a second photo for an hour and a photo in an
  hour with no slot count too) and none over: **No**, with the number of readings and the highest in the caption. Otherwise (a reading not read, or a limit not configured):
  the answer is left **blank** and the caption says "Exceeded? not filled: confirm before signing". Never No by
  default. A form without that line is refused.
- Nobody signs. The templates carry scans of old signed signature blocks: every picture in the signature table is
  removed and dropped from the file; names stay as printed; the dates become the report's date.
- Only the slot photos and the "Allowable Noise Level" picture stay in the body: the day form also carries a scanned
  signed block floating outside the signature table, removed with every other picture.
- The template's slots are found from its own labels ("6 PM to 7 PM" above a picture cell). A form whose slots differ
  from the list above is refused, never filled by guess.

## Files and rendering

- Templates are client forms: `<dir>/templates/noise_day_base.docx` and `noise_night_base.docx`, with
  `dir` = `hse.noise.dir` (default `../zevbot-state/hse`). Never in Git.
- The report is a .docx (python-docx), written into the recipient's out folder (`paths.out_dir/<key>/hse-noise/`)
  and sent through the outbox's `reply` class (origin `engine`). A PDF is made only when LibreOffice is already
  installed (`soffice` on PATH); there is no Word COM and nothing is installed.
- File names: `Noise Monitoring Report <n> - <date>.docx`, night `Noise Monitoring Report-Night <n> - <date>.docx`
  (a night is filed under its morning). Override with `hse.noise.file_day` / `file_night` (`{n}`, `{date}`).

## Config

```json
"hse": {"noise": {"enabled": true, "dir": "../zevbot-state/hse", "next_number": {"day": 201, "night": 151},
                  "limit_day_db": <day limit from the form's table>, "limit_night_db": <night limit from the form's table>}}
```

Off unless `enabled` is true, media is enabled and both templates exist.

## Tests and bench

`tests/zevbot/test_hse_noise.py` (synthetic templates and photos only), `bench/cases/hse_noise.jsonl` (the command
parser, scored in the bench report under "HSE noise commands").
