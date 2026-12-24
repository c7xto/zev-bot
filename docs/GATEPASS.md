# Gate pass engine (Material Exit Pass, Gate Access Pass)

Day-one job taken over from the previous system: a requester sends truck photos (and quantities); code reads the plate,
finds the driver in the registry and builds the 2-page Material Exit Pass PDF with the driver's cards.

**The engine only produces UNSIGNED DRAFTS.** It never sends anything, never approves anything and
never stamps, loads or touches a signature or stamp image. Sending the draft to the approvers and
stamping signatures belongs to the separate approvals helper.

## The gate pass MODE (owner, 19 Nov)
A gate pass starts ONLY when the user sends **/gp** (any case, spaces around it are fine; "gate pass", "gatepass",
"gate-pass" and "تصريح خروج" on their own do too). The old **/gatepass** (renamed 20 Nov; also /gate_pass, /gate-pass)
starts nothing and is never a gate pass answer: it gets ONE "ℹ️ Gate pass command changed / Send /gp to start a gate
pass." card and an open mode stays as it was.
* The bot answers ONE card: "🚚 Gate Pass Mode", rows "1. Photos" (the truck, the vehicle card (mulkiya) and the driver ID)
  and "2. Material" (what is leaving and the quantity), footer "Send the photos and the material to begin."
* Outside the mode, photos (and "gate pass for wood" texts) never start a gate pass: they go the usual way (the model).
* Inside the mode the evidence logic below runs. "Preparing your gate pass" is sent only when a draft is really being built
  (just before the PDF).
* **One /gp gives ONE pass.** The mode ends as soon as the draft is built and handed to approvals; another pass needs
  /gp again. Approvals (YES / NO / numbers, CM and RE replies), GP- numbering, signatures and the PDF are unchanged.
  EDIT reopens the mode for that pass until it is rebuilt.
* A message in the mode that is clearly not an answer (a question, a long free text where a name or a plate is asked, a
  login-code request, a DC question) is PARKED: the mode and the half-done request stay, the message is routed normally,
  and the next answer resumes the pass.
* /cancel ends the mode (silently available, not advertised). 30 minutes without a message end it: silent, or ONE short
  friendly line ("Gate pass paused", send /gp to continue) when a draft was half done. There is no unprompted
  "request closed" line any more.
* **"Confirm the plate" card** (one non-close-up photo of a new vehicle): the exact plate shown is stored (`confirm_plate`).
  A TYPED bare yes / no (no number) is the card's answer, intercepted BEFORE the approvals engine (`Pilot._plate_confirm_desk`,
  like the plate pick): yes keeps the plate as read-and-confirmed (card flag "Please check: plate read from one photo,
  confirmed by sender"); no = wrong plate (that number is never offered again) and never cancels anything. With an older pass
  also waiting: a swipe-reply to the card answers the card, a swipe-reply to the pass goes to approvals, an unquoted yes gets
  one "Which one do you mean?" card (an unquoted no is the plate's no). The proposal is used once and cleared by a new photo,
  a re-read, a typed plate, "wrong plate" and the end of the mode. Voice never confirms.
* A quoted YES / NO goes to approvals ONLY when the quoted message is a PASS message ("📄 Pass: ..."). A quote of the
  which-card, of an older confirm card (the quoted text must contain the plate stored now) or of any other flow card repeats the
  which-card. A named registered driver and a clear photo of ANOTHER driver's registered plate: "Plates do not match" (Register: the
  driver's plate / Truck photos: the plate read); a weaker read leaves "Please check: a plate on the photos belongs to another
  driver". After a NO on the confirm card a named driver's register plate is flagged "Please check: plate from the register".
* At "Vehicle type needed" only a known vehicle type or a short noun phrase is taken ("flatbed", "Mitsubishi Canter"); "call me
  later" is parked. A "?" parks a message only when it has no digits ("3 compressors?" is an answer). A photo or text sent just
  BEFORE /gp is not part of the pass (events are compared with the time the /gp message was sent).
* A registered driver plus ONE clear photo of a plate that is not one of his: "Confirm the plate", the register plate is not
  put on the pass. A re-read that waives the second-source rule flags the card "Please check: plate read from one photo".

## Smart read: draft first, ask once (config `gatepass.smart_read.enabled`, default OFF)

Design: the redesign (one smart read, draft first, ask once). Branch 1 (`smartread.py`, `llm.images`) is the reader;
this is branch 2, the flow. **When the key is off, every section below this one is unchanged** (the old evidence logic, the
asks, "Preparing", the 30 s material grace): that is the fallback config and the old tests run on it. Branch 3 is the
corrections and lessons below.

**One read.** After /gp, the album and the typed or spoken text are read ONCE (`SmartReader.read`: Claude on the
subscription, 12 photos at 1024 px; the local reader behind it when Claude gives nothing). The answer is ONE strict `Draft`:
plate (emirate, code, number), vehicle, driver, material and why, `uncertain` codes, card expiries.

**Nothing comes before the first draft.** No "Material needed", "Plate needed", "Vehicle type needed", plate pick, plate
confirm or driver question. The only ask left is "Truck photos needed" when there are no photos at all. The reader's Draft
goes to `GatepassService.prepare(args, key, attachments, draft=...)` (`_material_smart`): the registry (`by_plate` /
`by_name`) is a HINT (it fills the driver when none is named, it adds approver-only `Review:` notes when the register holds
another plate or driver), never a gate; the OCR is a second opinion whose disagreements are `uncertain` codes. The
photo plan, the ledger number, `_issue`, the sha guard, expiry (registry policy `expired_policy` still applies), the CM / RE
Arabic text and the stamping are unchanged.

**Material (owner, 25 Nov), in this order, never asked:** (1) typed text, voice or a list photo; (2) a load visible in the
photos, named and flagged; (3) otherwise the vehicle itself, `<type> (<make model>): 1`, flagged. A typed caption material
is the person's word: no check line.

**ONE draft card, with the PDF as its caption** (house style, `flow.draft_card`; the pilot sends it instead of the approvals
engine's own caption, `Pilot._handoff_card`, same registration):

    📄 *Pass GP-1105 ready*
    🚚 *Plate:* DUBAI-C-54321
    🚛 *Vehicle:* Excavator (Hyundai R220LC-7)
    📦 *Item:* Excavator (Hyundai R220LC-7): 1
    ⚠️ *Please check:* Item: the vehicle itself — correct it if something else is leaving
    _Reply YES 1105 to send it to the CM, or correct it (e.g. 'plate is Dubai C 12345', 'material is 2 compressors')._

* At most 2 "Please check" lines, mapped from the Draft's `uncertain` codes to fixed text (`service.check_keys`, words in
  `messages_default.json`, `gatepass.check.*`): `material_from_vehicle` = "Item: the vehicle itself — correct it if something else is leaving",
  `material_guessed_from_photo` = "Material read from the photos — please check", plate / driver / vehicle / expiry /
  unclear photo codes likewise; nobody on the pass = "Driver not found — reply e.g. 'driver is Ali Khan'". What the person
  typed settles its own check; a missing field is the question, not a check.
* Read by the local reader only (Claude gave nothing): an extra row "Read offline, check it carefully".
* A field that is truly unknown (no plate number anywhere; no vehicle and no material) stays blank on the PDF and the card
  carries ONE `❓ Question` line ("What is the plate number?", "What is leaving?", or both in one line). State
  `DRAFTED_ASKING`; all known = `DRAFTED`. The PDF and the number N exist either way.
* "Working on it" goes out ONCE per request, and only when the read is still running after 8 s (`flow.WORKING_AFTER_S`).
* The plates-do-not-match / registered-to-another-driver / expired-card notes go to the CM / RE (`Review:`), not the requester.

**Corrections are OPS (`zevbot/gatepass/correct.py`, branch 3).** The /gp mode ends with the draft (one /gp, one pass); the
request row lives on as `DRAFTED` / `DRAFTED_ASKING` while the pass waits for YES (`flow.drafted_request`, pruned the moment the
pass is sent, refused or expired, or a new /gp starts). Free text and voice transcripts (they arrive as text) become ops:

| op | said as | does |
|---|---|---|
| `set_plate` | `plate is Dubai C 12345`, a bare valid plate | the typed plate wins over the read one |
| `set_material` | `material is 2 compressors`, a line edit (`remove 2`, `Waler beam 3.00 to 50`) | replaces the list |
| `add_item` | `add Sand 3 tons` | appends to the list |
| `set_driver` | `driver is Ali Khan`, a phone number | the typed driver wins |
| `set_vtype` | `vehicle is a flatbed`, `vehicle type: tipper truck` | the vehicle type; the item follows when the item was the vehicle itself |
| `swap_photos` | `swap the photos`, `use photo 2 as the main photo` | another photo goes on page 1 (`best_photo_id`) |
| `remove_photo` | `remove photo 3` | the 3rd photo sent no longer goes into the pass; the rest are read again (never the only photo) |
| `add_photo` | a photo sent after the draft | joins the pass; the whole set is read again (see the rule below) |

**add_photo rule.** A photo with a caption joins the waiting draft only when the caption is a correction or a gate pass wording.
A photo with NO caption joins it only when ALL hold: it is from the same sender; it arrives within 10 minutes of the draft card
(`d["drafted_at"]`, `flow.PHOTO_WINDOW_S`); and it either swipe-replies to that card (`flow.quotes_card`) or the local OCR finds a
plate, a vehicle card or another card of the pass on it (`service.photo_shows_vehicle`). Any other photo is routed normally. An
"add ..." sentence is an item only when it reads like one (a quantity with a unit, or a known item word; never "add me to the
group", "add the CM to the chat", "add 2 workers tomorrow").

**Which pass?** A sender may have several passes waiting; corrections only go to the newest draft. A correction that swipe-replies to
the card of another pass, or names another pass number (`flow.other_pass`), gets ONE "Which pass?" card and changes nothing.

`correct.parse` (strict deterministic rules, no model) runs first: an explicit connector, a valid value, nothing else. Document,
status and chat words and questions are never corrections and cost no model call. Only a text the rules do not take but that
names a field or answers the card's question costs ONE small Claude call (`correct.ask_claude`, the existing `JsonCall`, sonnet,
text only, strict JSON `{is_correction, ops: [{field, value}]}`): each value must pass the validator of its field AND be written
in the sender's message (`_tied`); otherwise, or with Claude down, the message goes the usual way (never a guess). Spoken text is
normalised first ("one two three four five" becomes digits, a lead-in and a closing "please" are dropped). Nobody is denied by
a role: an admin's order goes through the same ops, and an admin sign order is never held.

`Pilot._route_job` hands only corrections (`flow.correction_target`) and add-photo photos (`flow.photo_target`) to the flow. The
reply REBUILDS THE SAME NUMBER through the revise path (`revise_no`, same ledger number, `engine.create_pass(replaces=N)`), with
no new read except for `add_photo`. ONE event gives ONE message: the new PDF whose caption is the card `Updated: <what changed>`
(`draft_card(updated=...)`: pass number, plate, vehicle, items, driver, checks, the YES line). If the words change nothing the
reply is the one `Nothing changed` card and no PDF is built; when the rebuild itself reports an identical PDF the new value is NOT
kept either (the row stays as the pass was printed), so the row and the printed pass never disagree. When the rebuilt PDF is registered again the engine takes the new
sha (`create_pass` replaces `sha.draft` in place), so the YES that follows sends the corrected PDF and the sha guard can never see a
stale one; `service._issue` skips writing and registering a revision whose sha equals the registered one (the PDF builder stamps
a creation time, so in practice the flow's own before/after comparison decides). If the engine refuses the rebuild (the pass has
gone on) the reply is the one "cannot be edited" line. The EDIT button reopens the same row.

**Lessons (`correct.LessonLog`, config `gatepass.smart_read.lessons`, default on; `lessons_n`, default 3).** Every correction that
went through appends ONE line per changed field to `<brain dir>/gatepass_lessons.jsonl` (the brain dir is the one the config names:
`paths.brain_dir`, else next to `paths.gmail_index`; none configured = nothing is stored):
`{"v":1,"field":"plate|material|driver|vtype|photos","model":..., "corrected":..., "shas":[12-char photo shas],"engine":"claude|local","at":ISO UTC}`.
`model` is what the read said, `corrected` what the sender said. No name, phone or plate in clear, on either side: a plate keeps
the emirate, the code and the last two digits (`DUBAI C ***45`), also when it is written inside free text; any run of 7 or more
digits, whatever stands between them (`+971 50 123 4567`, `050-123-4567`), becomes `[number]`; a driver is never stored, not even
hashed (the line says only `driver read` / `driver changed`); links, quotes and control characters are dropped. The newest
`lessons_n` lessons of plate, material and vehicle type go into the Claude read prompt as a short block, and ONLY structured values
get in: a plate in the stored mask shape, for material only item words, numbers and units, for the vehicle only vehicle words;
whatever else a sender typed (a sentence, an instruction) never reaches the prompt (`correct._safe_hint`,
`smartread.make_reader(lessons=...)`). The brain snapshot (`zevbot.brain.snapshot`, `brain.json` and the page) counts them:
`gp_lessons: {count, by_field}`, counts only.

**YES needs a plate.** A requester's YES on a pass whose plate has no number is not sent to the CM: one line, "Plate number needed before sending — reply e.g. 'plate is Dubai C 12345'" (`approvals.link.LinkEngine._proceed`); the pass stays waiting (`DRAFTED_ASKING`). A blank driver is allowed, and an admin's sign order is never held. The config block is `gatepass.smart_read` in `config.example.json` (`enabled`, `engine`, `model`, `timeout_s`, `ocr_prepass`; no local model is used: the offline fallback is rapidocr only).

**Cold start.** In `Pilot.start()`, when smart read is enabled, `JsonCall.warm_up` runs in a background thread; the first real
read has the 150 s cold timeout, then 90 s (120 s for 6 or more photos). The local brain's cooldown (`local_brain.cooldown_s`)
never gates the Claude read: the read uses `JsonCall.images` only. The pilot's 30 s material grace hold is skipped.

**Tests.** `tests/zevbot/test_gp_draft_first.py` (service with a Draft, check keys, the card, the flow, corrections, pilot
wiring, every smart QA scenario), `tests/zevbot/test_gp_corrections.py` (every op, Claude only for what the rules cannot
parse, the same number rebuilt, re-registration and the sha, one message per event, add_photo, masked lessons and the few-shot
hint, chat not swallowed, admins never denied), `bench/gp_corrections.jsonl` (172 cases; git-ignored, add with `git add -f`);
QA `python -X utf8 -m tests.qa.gatepass_qa smart` (16 scenarios: `plant_mulkiya_no_text`,
the read fails -> offline draft, `plate is Dubai C n` rebuilds the same N, a loaded truck, a typed material, "Working on it"
once, ...); `python -X utf8 -m tests.qa.gatepass_qa` is the smart-read-OFF run (142 scenarios) and must stay 142/142.

## Pieces (`zevbot/gatepass/`)
| Module | What it does |
|---|---|
| `settings.py` | the `gatepass` config key merged with safe defaults |
| `registry.py` | loads and validates `drivers.json` + `history_passes.json`, in-memory index, card files per driver; read-only |
| `resolve.py` | driver by plate / name / alias / plate + name; plate normalisation; never guesses |
| `ocr.py` | `read_plates(image_path) -> [{text, confidence, box}]` on the local RapidOCR engine |
| `rules.py` | The legacy bot's carried-over rules as pure functions |
| `ledger.py` | pass numbers from a reserved range, locked, atomic |
| `builder.py` | the PDFs (PyMuPDF; no Word, no LibreOffice) |
| `service.py` | `prepare` (`draft=` the smart read), `access_prepare`, `status`: request -> draft + display |
| `smartread.py` | the smart read: ONE Draft from all the photos + the text (Claude, local fallback) |
| `correct.py` | corrections as ops (strict rules, then one Claude yes/no), masking, the lesson log and its few-shot hint |
| `tools.py` | MCP tool definitions and dispatch, with the registration point for the lookup server |

`scripts/gatepass_check.py` is the local real-data check (counts only).

## Flow of `gatepass_prepare`
1. Arguments are validated (types, sizes). Photo ids resolve only inside `<work_dir>/<requester key>/`
   (see Safety).
2. Pass type: `pass_type` words decide (`rules.detect_pass_type`); access words with nothing leaving go
   to the Gate Access Pass.
3. Each photo is read once by OCR (up to 16 per request): card photos are recognised (the legacy keyword rule, or an
   Emirates ID number; a photo with one card keyword is read again turned 90 / 270 degrees, for cards snapped
   sideways) and never used as a truck / load photo; plate-like text (3-6 digit number, confidence >= 0.55)
   becomes a plate candidate; a photo whose plate text spans >= 30% of the width is a plate close-up: read for
   the plate only, never put on the pass (unless it is the only photo). A card face missing from the registry is
   filled from the requester's card snap of that card (front, then back); stored cards are never replaced.
4. Photos are scored (sharpness, resolution, exposure, +15 when a plate is readable) and planned:
   identical photos (same sha256) once, best one on page 1, up to 3 more on page 2; the rest are left out
   silently (log warning only). `best_photo_id` overrides the page-1 choice. The sidecar records which photo
   went where (`photos`: page1, page2, cards, plate_closeups, unused).
   Album batching (pilot): each photo keeps the album open `media.gatepass_album_s` (3 s) longer, at most
   `media.gatepass_album_max_s` (20 s) after the first, so one WhatsApp album is one job. A photo with no caption
   keeps it open `media.gatepass_photo_wait_s` (9 s) after the last photo (photos sent one by one, material on a
   later one); a text closes it at once. After photos only, "What material?" is held `media.gatepass_material_grace_s`
   (30 s, 0 = at once; the pilot's tick sends it): a material text in that time makes ONE draft, no question first.
5. Driver: the plate as written (with the name if given); else the name, checked against the plates read
   from the photos (a photo plate of another driver adds a warning); else the OCR plates alone.
6. Missing input -> `needs_input` with one short line (at most 3 items). Unknown -> `not_found` with up to
   3 closest candidates. Two equally good answers -> `ambiguous` with one question.
7. Warnings: card expiry, registry flags (mapped to fixed text), low-resolution or missing card faces,
   photo notes. Expired driving licence or vehicle registration with `expired_policy: block` -> `blocked`.
8. A pass number is reserved, the PDF is rendered, checked (exactly 2 pages, no "quantity not stated"
   text) and written atomically with a JSON metadata file next to it.

Nothing is built and no number is used for `needs_input`, `ambiguous`, `not_found` or `blocked`.

## Rules carried over from the previous system (each one has a test)
| Rule | Where |
|---|---|
| "gate pass" / "material pass" / "exit pass" / anything leaving -> Material Exit Pass; access pass / site access / register with nothing leaving -> Gate Access Pass (2026-10-26) | `rules.detect_pass_type` |
| No quantity -> item name only, quantity left empty; never "1 No.", "1 truck load" (2026-10-02, 10-26) | `rules.format_item(s)` |
| The phrase family "quantity not stated / not mentioned / no quantity" never appears, in pass lines or replies; also checked on the final PDF text (2026-10-12) | `rules.clean_text`, `rules.contains_banned`, `service._pdf_has_banned` |
| Quantities exactly as typed, house style (`Ledger (1.70m): 680`, `5 Power floats`), sizes never rounded | `rules.normalise_line` |
| Plate shared by two drivers -> the one with the latest pass, no question (2026-10-01) | `resolve.by_plate` |
| Page 1: the best truck+load photo; the others on page 2 (2026-10-01, 10-09) | `rules.plan_photos` |
| Never create, edit, duplicate or re-date a photo; use the photos as sent (2026-10-05, 10-09) | files opened read-only; scaled copies exist only in memory |
| The same picture sent twice appears once | `rules.plan_photos` |
| A card photo is never the truck photo | `ocr.looks_like_card` |
| Expired licence or vehicle registration -> WARNING in the result and on the draft summary; `expired_policy: block` blocks the draft (Emirates ID and "expires within 30 days" only warn) | `rules.expiry_decision` |
| Requests for missing input: one short question per item, at most 3 ("📦 What material and quantity?") (2026-10-05, 11-10) | `rules.missing_line` |
| Every pass is checked to have exactly 2 pages before it is kept | `service._issue` |
| Registry file over 5 MB or unreadable is refused | `registry._read_json` |
| Atomic writes (temp file + replace), lock for the shared ledger (LESSONS 2026-10-01) | `ledger.atomic_write_bytes`, `ledger._Lock` |
| Date: today in Dubai, written in both date cells; reason `FINISH AGREEMENT` unless given | `service`, `builder` |

## Driver resolution
* Plate normalisation: case, spaces, dashes, emirate prefix (`DUBAI`/`DXB`, `SHARJAH`/`SHJ`, `AJMAN`,
  `ABU DHABI`/`AUH`, `RAK`, `FUJAIRAH`/`FUJ`, `UAQ`), code letters glued to the number (`Z90001`),
  Arabic digits, and the OCR slips O->0 and I->1 inside the number and the code.
* Exact = same number and no emirate or code conflict. One digit off, or a different emirate or code, is
  only ever a candidate.
* Same number on different plates (no emirate given) -> `ambiguous` ("Which emirate is the plate?").
* Shared plate with equal last-pass dates -> `ambiguous` (never a coin toss).
* An older plate of a driver (`plates_seen`) is found with a warning to confirm the truck.
* **The register is a hint, never a gate** (19 Nov, live job 213: a clearly read plate was "not found" because the truck was
  not in the register yet). `zevbot/gatepass/plateread.py` gathers the plate evidence of EVERY photo of the request: the
  numbers on the truck photos, the plate row of the registration card (code, emirate = place of issue, registration expiry
  in `15-JUN-30` form) and the name line of a driver ID.
  * A truck read counts only when it is **plate-shaped**: an emirate on the line or on the line right next to it (exact
    names, abbreviations, Arabic names and a short whitelist of real misreads such as AIMAN -> AJMAN; DUBAL, AJMAL, AMMAN
    are not emirates), or a code with a number of 4+ digits, or the close-up of a plate. Dates, times, phone numbers and
    every line of a text-heavy document photo (more than 8 lines) are never plates; a line holding a number never lends its
    emirate to another.
  * A plate is **clear** when it is plate-shaped at `gatepass.plate_clear_confidence` (0.75) and nothing contradicts it:
    one number among the strong reads, the card (when there is one) naming the same number, and no difference of emirate or
    code between the sources. A **bare number** (no emirate, no code) is clear only when the card confirms it; a card alone
    needs `card_plate_min_confidence` (0.85) and a valid registration. Missing emirate / code are filled only from a source
    that does not contradict another.
  * A line holding anything but the emirate, a code and the number (a P.O. box, "DUBAI TRADING 1234", ص.ب) is door lettering,
    never a plate; a neighbouring line lends its emirate only when it is nothing but the emirate. A vehicle the register does
    not hold, read from ONE photo that is not a close-up of the plate, needs a second agreeing source (a second photo, the
    mulkiya) or one question ("Confirm the plate": send the plate, or a second photo). A faint truck read that contradicts
    the card is a question, not dropped. When the register settles a faint read, or puts a named driver's register plate on
    the pass where the photos did not show a plate clearly, the card says "Please check: ...".
  * **Photos never vote.** Two different numbers, a truck number that differs from the card, any emirate or code
    difference (truck vs card, photo vs photo) and a register plate with the same number but another emirate or code are
    ONE question ("Plates do not match", both named, the card's or the register's plate first; answer a plate, or "card" /
    "register" / "truck"). A decent
    non-plate-shaped read that is not the card's number is a question too.
  * An unregistered clear plate needs its **emirate** (else the one question "Emirate needed"; an emirate alone, "Abu Dhabi",
    joins the plate that was read, and an emirate name is never a driver) and a driver: one question
    ("Driver needed" and the plate) unless the sender named one, or the driver's cards name the driver
    (`drivername.py`). **The driving licence decides** (owner, 21 Nov: "the one whose name is in the licence is the
    driver"): a licence name read is the driver, even when an Emirates ID of someone else (a helper) was sent too, with
    "Please check: driver taken from the licence". The Emirates ID name is used only when no licence name was read,
    with "Please check: driver taken from the ID card". Readings of one person are grouped: words in any order (the ID
    back / MRZ puts the surname first), transliteration (MOHAMMED / MUHAMMAD, AHMED / AHMAD), a missing middle name, one
    OCR slip; the cleanest is used (vision read of the licence front, the licence, the OCR line of the licence; then the
    ID front, its OCR line, the ID back). Two licences of different people (or, without a licence, two IDs) get
    "👤 Which driver?" with the names as numbered choices (a number or a typed name answers; another number gets
    "Pick from the list"), never a guess. Across photos two readings are one person only when every word matches in any
    order, with explicit transliteration variants (MOHAMMED / MUHAMMAD, AHMED / AHMAD, YOUSUF / YUSUF ...): MAHMOUD is
    not MOHAMMED, HASSAN not HUSSEIN, brothers sharing three names are two people. An OCR slip or a missing middle word is
    allowed only between readings of the same photo, never a missing first name; the vision read wins over its photo's
    own OCR line. On a registered plate the name must choose the driver: one of a shared plate's drivers (licence or
    ID); and, for a LICENCE only, a registered driver of another plate ("Please check: the licence shows a different
    driver from the register") or a new driver on that plate ("driver taken from the licence"). An ID card alone never
    overrides the register. The register's driver is matched only by an exact name / alias or the strict rule: a longer
    licence name that merely overlaps a registered one is a new driver, printed as the licence reads. The cards never
    settle the plate: two registered trucks in the photos, or one number on different plates (DUBAI 90003 / SHARJAH
    90003), get "🚚 Which plate?" with the plates as numbered choices first. An ID front and back on two photos may
    differ like one card (the back cuts long names short). A new vehicle
    or driver is normal: the sidecar warnings keep "New vehicle / New driver (not in the register)" and "Card faces not on
    file" for the log, never the requester's chat or the approvers' message (owner, GP-1101). A new vehicle takes its
    type from the card when readable, else one more question ("Vehicle type needed"). A typed plate is taken as typed
    (no look-alike list) but still needs its emirate.
  * A plate read from the photos is kept as READ (`read_plate`, source `ocr`), never as typed: the photos are read again at
    every build, so a mulkiya or a list sent later is still checked until a person types or confirms the plate.
* At "Driver needed" / "Which plate?" the text must be a name or a phone number. Words about the plate or the photos, a
  negation, a question or a sentence are asked again and never become the driver; "wrong plate" / "that is not the plate"
  goes back to the plate question and that number is never offered again. A registered full name is always taken. Without the smart read, one driver's plate with another driver's full
  name gets the "Confirm the driver" card (NO uses the typed name), and a newly typed name is answered again, never silent.
* "read the plate number" / "check the photos" / "the plate is in the photo" / "اقرأ رقم اللوحة" (only while the plate or the
  driver is asked; the phrase is removed, the rest of the text is kept; a material such as "steel plate on the truck" is not
  one) read the photos again instead of repeating the question: a faint plate-shaped read of 0.55+ counts then, and the draft
  card says "Please check: plate read with low confidence".
* Registry suggestions (`resolve.closest_plates`, up to 3, edit distance on the number <= 2) only when the read is
  genuinely unclear (a faint read, nothing clear): numbered choices, one per line ("Which plate?" card). Only the number
  (Arabic digits too) or the plate itself selects one; "ok", silence or a wrong number never picks and gets the same
  question; a driver name / phone still works. Offered ONCE per request: a plate typed after it is taken as typed (then
  "Driver needed"), with no second "Preparing". While the list is live a bare number goes to the flow, not to the approvals
  engine (`ok 1` / `no 1` still go to approvals). Plates only: never a driver, contact or id.
* Every message of the flow (and the "could not open your photo" line, `zevbot/media.py`) is a house-style card
  (`zevbot/housestyle.py`, built with `flow.T`): bold heading with one emoji, labelled rows, lists going down, an italic
  footer for the next step; English and Arabic. One event, one message (the "Preparing your gate pass" line may go first,
  then ONE result). `tests/qa/gatepass_qa.py` runs the scenario table through the real Pilot (strict style, one message per
  event, no approval side effects on every scenario).
* Plate from the vehicle registration card (mulkiya, I4): only when no truck photo shows a plate, no plate was typed and
  no driver was named. `ocr.plate_from_card` reads the plate value after a "plate" label, the emirate (exactly one named
  on the card) and the REGISTRATION expiry (the insurance expiry is ignored). Every line used must be read at
  `gatepass.card_plate_min_confidence` (0.85). Refused, and the plate is asked for as before: a low-confidence read, no
  readable expiry, an expiry in the past (an old card carries a previous plate), that is only an older plate of a driver (the registry disagrees), that is shared by two drivers or ambiguous without an
  emirate. Accepted: the registry plate is used and the draft caption (chat, never the pass PDF) gets one line
  "🚚 Plate taken from the vehicle card: DUBAI Z 90001", so the requester can EDIT it. It replaces the plate question:
  no extra message.
* Material from a delivery-note PDF (I9): `pdfpages.table_items` finds a ruled table whose header names a description
  column (item / description / material / particulars / البيان ...), optionally a qty and a unit column. Each row becomes
  "Timber 5 pcs"; a row whose quantity is empty, zero or not a number shows the item only (nothing is invented); total,
  serial-number-only and empty rows are skipped. The first 6 rows are stacked in the material field, then "+N more"
  (not numbered, not an item); the field shrinks its font to fit (checked down to 6.5 pt). A typed material wins; a PDF
  without a table keeps the old first-~120-characters text.
* Names: exact key / name / alias, then a unique partial match (with a warning); a fuzzy match is always
  a question ("Did you mean ...?").
* Plate + name: the name picks inside a shared plate; plate and name pointing to different drivers ->
  `ambiguous`; a typed plate not on record for the named driver is used as sent with a warning; a plate
  read by OCR never overrides the registry plate.

## Output
`gatepass_prepare` / `access_pass_prepare` return JSON:
`{tool, status: draft_ready|needs_input|ambiguous|not_found|blocked, pass_type, draft_id, missing[],
warnings[], evidence[], candidates[{name, plate, why}], question, summary{pass_no, pass_type, date, driver,
plate, vehicle_type, items, reason, cards, photos{page1, page2}, signed: false, warnings}, display, note}`.
The driver's contact number is printed on the pass (the legacy template has the cell) but never appears in a
tool result, the metadata file, a log or a display. `gatepass_status` returns
`{status: ok|empty|blocked, drafts[{draft_id, pass_type, date, driver, plate, warnings, signed, created}], display}`.

`display` follows the WhatsApp house style: single asterisks, one idea per line, no raw codes, ends with
"Unsigned draft. Nothing has been sent." when approvals are off (and for the Gate Access Pass). With
`approvals.enabled` a Material Exit draft ends with "Unsigned draft. Not sent to the CM/RE yet: the PDF and
how to send it for approval follow." (the pilot then sends the PDF and the YES/NO line; if the hand-off
fails the requester gets one correction that nothing went to the CM/RE).

Files: `<out_dir>/<requester key>/<draft id>.pdf` and `.json` (`draft_id`, `pass_type`, `date`, `driver`,
`plate`, `warnings`, `pages`, `signed: false`, `sha256` of the PDF, `created`). File names carry only
the pass number.

## Layout (Material Exit Pass, A4 landscape, 2 pages)
Reproduced from the legacy `build_pass.py` and the scanned samples:
* page frame, `MTC` + orange page-number box, and `PASS NO. <draft id>` in the footer of both pages;
* header: left brand (logo image or text), green `MATERIAL EXIT PASS`, right brand;
* `CONTRACTOR NAME` | `SCOPE OF WORKS`; `VEHICLE REGISTRATION` | `TYPE OF VEHICLE` | `DRIVER NAME` |
  `CONTACT NUMBER` with values; `MATERIAL DESCRIPTION`; `DESCRIPTION WITH QUANTITY (ATTACH PHOTO ALSO)` |
  `REASON`;
* item lines (numbered `1) 2)` when more than one; font 13/11/10/9/8/7 by line count as in the legacy bot, shrinking
  further only if needed) with the page-1 photo in the description cell, reason bold on the right;
* approval block: `STAMP (CONTRACTOR)` | `APPROVED BY GATE PASS` / `COORDINATOR(CONTRACTOR)` |
  `APPROVED BY CONSULTANT` | `APPROVED BY CLIENT`; rows `NAME:` (coordinator and consultant names from
  config), `SIGNATURE:` (EMPTY), date row (today in both date cells, as the legacy bot did);
* `TO BE FILLED BY SECURITY OUT POST`: `CHECKED BY (NAME)` | `SIGNATURE` | `DATE` | `TIME OUT`;
* page 2: a labelled 3x2 grid (fronts on top: driving licence, Emirates ID, vehicle licence; backs below). A card
  photo is told by its words (`ocr.card_faces`: driving licence vs Emirates ID vs mulkiya, front vs back; one photo of
  two cards gives both faces) and each face takes a photo of that face, a single-face photo before a two-card one. Every
  picture is placed ONCE (a file holding both faces of a card fills its column). A face never sent is a small grey
  "not provided" tile, never a raw placeholder. A third row holds up to 3 truck / load photos, centred.

The empty boxes the approvals helper fills are exported as `builder.SIGNATURE_BOXES` (stamp,
coordinator, consultant, client; PDF points, top-left origin) and found by the anchor texts in
`builder.ANCHORS`: `COORDINATOR(CONTRACTOR)`, `APPROVED BY CONSULTANT`, `SIGNATURE:`.

Gate Access Pass (port of `gate_access.py` / `fill_access_pass.py`): page 1 `ACCESS PASS REQUEST
APPLICATION - <draft id>` with the 12 columns (SI, NAME, DESIGNATION, CONTACT, EMIRATE, CODE, NUMBER,
TYPE, MAKE, MODEL, COLOUR, APPLIED FOR), 5 rows, `APPLIED BY` | `APPROVED BY CM` | `APPROVED BY
CONSULTANT` with `NAME:`, `SIGNATURE:` (empty) and `DATE:` (the same date in all three); page 2 the card
set (navy title, DL / EID / vehicle licence columns, front over back). All three cards are required; a
missing one is asked for.

Not reproduced, with the reason:
* the Excel `.xlsx` access application: the legacy bot filled a client template that is not available here, so the
  same content is rendered into the PDF;
* the plate crop next to the quantities: it was cut by hand per pass (a `box` in the manifest); the
  engine never edits a photo, so it is left out;
* card detection and cropping from new-driver photos (the legacy Option 1, `cardfind.py`): the engine uses
  the stored registry cards only; a driver not in the registry is `not_found`;
* make, model and colour on the access pass: not in the registry schema, left blank;
* The legacy vision ranking of photos (a Claude call): replaced by the code score plus the optional
  `best_photo_id`;
* the real client logos: not in Git; set `logo_left` / `logo_right` to files outside Git, otherwise the
  brand text is printed.

## Registry schema (real files outside Git, never read by tests)
`drivers.json` = `{driver_key: record}`; a record: `name` (required), `aliases` [str], `plate`,
`vehicle_type`, `contact` (personal), `family`, `passes` (int), `first_pass`, `last_pass` (dates),
`last_lines` [str], `plates_seen` [str or {plate, last_seen}], `flags` [str], `has_cards`,
`faces_stored` [str], `faces_missing` [str], `cards_lowres` (bool), `expiry` {doc: date}
(keys `dl`/`licence`, `vl`/`mulkiya`/`vehicle_registration`, `eid`/`emirates_id`; `DD/MM/YYYY` or
`YYYY-MM-DD`), `name_on_cards`, `vehicle_owner`. `history_passes.json` = `[{file, plate, vtype, driver,
contact, material, reason, coord, date, imgs (int), mtime}]` (optional; used for the latest-pass date).
Cards: `<cards_dir>/<driver key>/<face>.jpg|jpeg|png`, faces `dl_front dl_back eid_front eid_back
vl_front vl_back`. Schema errors name the file, the record position and the field, never a value.
Registry `flags` are never shown as written (they can name other people): `CARDS...`,
`PLATE_SHARED_WITH...` and `MULTIPLE_PLATES_SEEN...` map to fixed warnings.

## Config (`config.local.json`, placeholders in `config.example.json`)
| Key | Meaning |
|---|---|
| `gatepass.registry_dir` | folder with `drivers.json`, `history_passes.json` (outside Git) |
| `gatepass.cards_dir` | per-driver card folders (outside Git) |
| `gatepass.out_dir` | drafts, per requester key (outside Git) |
| `gatepass.work_dir` | job attachments, per requester key (outside Git) |
| `gatepass.ledger_path` | pass-number ledger JSON (outside Git) |
| `gatepass.number_start`, `gatepass.number_block` | zevbot's reserved range `[start, start + block)` |
| `gatepass.legacy_counter_last`, `gatepass.legacy_reserve` | when `number_start` is null: start = the previous last + 1 + reserve |
| `gatepass.number_prefix` | draft id prefix (default `GP-`) |
| `gatepass.expired_policy` | `warn` (default) or `block` |
| `gatepass.expiry_soon_days` | "expires soon" note window (30) |
| `gatepass.ocr_min_confidence` | OCR floor (0.55) |
| `gatepass.card_plate_min_confidence` | floor for a plate read from a vehicle registration card (0.85) |
| `gatepass.default_reason` | `FINISH AGREEMENT` |
| `gatepass.contractor_name`, `scope_of_works`, `coordinator_name`, `consultant_name`, `applied_by` | printed form values |
| `gatepass.brand_left_text`, `brand_right_text`, `logo_left`, `logo_right` | header |
| `gatepass.max_photo_mb`, `gatepass.status_limit` | limits |

## Pass numbering (parallel with the previous system)
zevbot issues numbers only inside its reserved range, recorded in the ledger with the requester key and
pass type, under a lock file, written atomically. The previous system keeps its own counter below the range. Set
`number_start` explicitly (recommended) to a value above anything the previous system can reach during the overlap, or
set `legacy_counter_last` and let `legacy_reserve` numbers stay free for it. Nothing is numbered when neither
is set (`blocked`), and a used-up range blocks with a clear message. The previous counter is not read
automatically.

## Safety
* No signature: the builder has no code path that opens an image other than the job's photos, the
  registry cards and the optional logos; tests check that the approval block holds no image and no text
  in the signature cells.
* Photo ids: names only (`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`, image extension, no `..`), resolved inside
  `<work_dir>/<requester key>/` with a real-path check (links leaving the folder are refused), and, when
  trusted code passes the job's attachment list (`ZEVBOT_ATTACHMENTS`), only ids on that list.
* Requester key: the 32-hex keyed hash set by the responder (`ZEVBOT_SENDER_KEY`); anything else is refused.
* Errors never carry paths or registry values; the tool layer turns any exception into a fixed
  "unavailable" text.
* Role gating is done outside (zevbot.roles); the lookup server lists the tools through the registration
  point at the top of `zevbot/gatepass/tools.py`.

## Local check (real data, this machine only)
```
python scripts/gatepass_check.py
```
Prints counts only: drivers, distinct plates, plates held by more than one driver, past passes, drivers
with all 6 card faces on disk / partial / none, expiry warnings by card type (expired, within 30 days,
unreadable), flags by kind, and whether numbering is configured. Never a name, plate, number, contact,
path or config value.

## Golden-sample comparison (later, against real past passes, locally)
Not done yet; it needs real passes, so it runs on this machine only and its output never enters the repo.
For each sample pass (a recent real PDF from the previous system with known inputs), build the same pass with the engine
and compare:
1. **Page count**: exactly 2 for both.
2. **Text placement** (PyMuPDF `page.get_text("words")`): every label and value of the form (headings,
   plate, vehicle type, driver, contact, item lines, reason, names, dates, the three anchors) is present
   and its box centre is within a tolerance (for example 6 pt after scaling both pages to 842 x 595) of the
   sample's position.
3. **Card slot positions**: `page.get_image_info()` on page 2 gives 6 card images whose boxes match the
   sample's slots (same 3x2 order, same size within tolerance) and no card is clipped.
4. **Page-1 photo**: one image inside the description cell, nothing in the approval block.
5. **Signature areas**: empty in the draft; after the approvals helper stamps, only there.
The scanned samples have no text layer, so text placement needs the legacy bot's own PDFs (Word export) or OCR of
the scans.

## Known limits
* A driver who is not in the registry gets a pass with the name as typed or read from the licence, and "New driver
  (not in the register)" is noted in the log only; the registry itself is not updated.
* The OCR smoke test needs the RapidOCR models installed; it is skipped otherwise.
* Fonts are the PDF base fonts (Helvetica); names outside Latin-1 would not render.
* Wired into `zevbot/lookup_server.py` (role-gated by `zevbot.roles`) and the pilot (photos staged per job,
  `ZEVBOT_ATTACHMENTS` set by the responder); see `docs/INTEGRATION.md`. No live run against the real registry.


## Document reader (owner, GP-1101: "read every document, every ID, understand it, then prepare")

`zevbot/gatepass/docread.py`. Before the Material Exit draft is decided, EVERY photo (not the known list photos) is read
by a vision model, in parallel (5 at a time): what it is (truck, mulkiya, Emirates ID, driving licence, both cards in one
photo, material list, other), every card face it shows, and the key fields (plate emirate / code / number, mulkiya owner
and expiry, name / number / expiry on the Emirates ID and the licence). Strict JSON schema, validated field by field
(a date that is no date, an ID number that is not 784-..., is emptied), one retry on an invalid answer; a failed read
is None and the OCR result stands. The read decides card vs truck photo and the card faces; OCR stays for the plate
decision and the crop.

Cross-checks (`crosscheck`): truck plate vs mulkiya plate, pass plate vs mulkiya, Emirates ID name vs licence name,
expired Emirates ID / licence / mulkiya. Mismatches are `Review:` warnings: shown to the CM / RE on their approval
request (🔎 lines), never to the requester. A card face that was sent but cannot be read is ONE friendly line on the
requester's draft card: "Please send a clearer photo of the driving licence (back)."

Config `gatepass.doc_read`: on by default with the subscription CLI (`engine` "claude", `model` "sonnet", `workers` 5);
`"engine": "local"` uses Ollama (qwen3.5:4b); `false` switches it off. No paid API. Benchmark on the 9 real GP-1101
photos (masked, 20 Nov): Sonnet 9/9 kinds, 9/9 faces, 14/14 fields, 3/3 names, 19 s wall (p50 8.9 s per photo);
Haiku the same accuracy, 19 s; local qwen3.5:4b 8/9 kinds, 5/9 faces (backs read as fronts), 10/14 fields, read issue
dates as expiry (a false "expired" note), 40 s. "Preparing" is said only when the build passes 3 s (a timer).
