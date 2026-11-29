# Cover sheets: the kinds and how to tell them apart

This is a study for the transmittal / cover-sheet feature (owner request, 16 Nov). I looked by eye at about 140 local
PDFs: 88 files across 10 submittals with several versions each (SD, MAT, MS and TEC; Codes A to D; Rev 0 to Rev 5),
plus 48 files from the filing folders. The hand labels and the renders stay outside Git. This page holds only the
cues: no names, numbers or mail text.

## The form

All four submittal types use the same Harbourdev / KESTREL form with the type in the black header box: SHOP DRAWING,
MATERIAL, METHOD OF STATEMENT or TECHNICAL SUBMITTAL. The parts that matter:

- **Header:** Ref No, Date and Rev. The Rev box is the form's own revision of the submittal.
- **Section A, Submittal Details:** the item table with its Rev column, then the contractor block ("For and on
  behalf of the Contractor": prepared by, designation, date and signature) and a box headed **"Received by the
  Engineer"**.
- **Section B, Engineer's Comments:** a free comment area, the **Approval Status** boxes (A Approved, B Approved as
  Noted, C Revise & Resubmit, D Rejected; TEC adds "For information"), then "For and on behalf of the Engineer"
  (reviewed by, date and signature) and **"Received by the Contractor"**.
- **Footer:** "ARA-PARK-…-Submittal Form Rev 00" and "Page 1 of 1", or "Page 1 of 2". When it says 1 of 2, the
  form runs over two pages and **Section B is on page 2**.
- A supplier's round stamp often sits under the form on material and method statement submittals. It is not a
  consultant mark.

## Owner decisions (16 Nov)

- **Fresh** covers both the clean, unsigned form and our signed form (company stamp and signature in Section A
  only). A request for "fresh" sends BOTH, each with its own caption. If only one exists, it sends that one.
- **Received-only copies do not exist.** Anything with the KESTREL stamp is COMMENTED (returned).
- **Final kinds:** fresh-clean, fresh-signed, commented, full submittal, plus "unsure", which is never served.
- **A plain "cover page of X"** sends the commented copy when the revision is returned, otherwise both fresh
  copies.

## Classifier accuracy against the hand labels (zevbot/coversheet.py)

On the 88-file study set, **no file was given a wrong kind.**

| Hand label | Files | Classified as the right kind | Unsure | Wrong kind |
|---|---|---|---|---|
| Commented | 37 | 32 | 5 | 0 |
| Fresh (clean + signed) | 46 | 36 (35 signed, 1 clean) | 10 | 0 |
| Cover not on page 1 | 5 | 1 (form found on page 2, commented) | 4 (no form in the first 8 pages) | 0 |

These are the final rules (VERSION 2):
- **KESTREL stamp.** The stamp word read by OCR, or a dense red spot in the "Received by" area that comes with
  Section B ink (comments or a coloured tick).
- **Our stamp.** Looked for only in the contractor signature cell.
- **Fresh-clean.** Only for born-digital forms, and only from the filed packages or the mirror.
- **Header check.** The form page's header Ref No and Rev (OCR, with the Rev box re-read at 240 dpi) must name the
  file's reference and revision. A scan whose header cannot be read is not cached.

The fresh split matched the eye in every case. Unsure files are never served. They are mostly:
- unsigned scans (no text layer and no stamp to tell fresh from a scanned blank);
- forms whose Section B could not be located;
- returned copies whose stamp shows no Section B ink.

## The kinds

### FRESH: our clean form, not yet seen by the consultant

There are two flavours on disk:

- **Clean and unsigned:** an untouched digital form. It has a full text layer, no stamp, no signature, empty
  Section B boxes and no ticks. This matches the owner's "no stamp, no signature".
- **Signed by us:** our blue round company stamp and a signature in the contractor block of Section A, sometimes
  with a handwritten date. Everything else is blank: "Received by the Engineer" is empty and Section B is empty and
  unticked. Most of these are scans with no text layer.

**Owner check:** the copy we actually submit is the signed-by-us flavour. Should it count as FRESH, or as a fifth
kind ("signed")?

### RECEIVED: dropped

The owner confirmed that received-only copies do not exist, and none were found on disk (0 of about 140 files).
A copy with the KESTREL stamp is COMMENTED.

### COMMENTED: the returned and reviewed form

These are present for every code (A to D), in both shapes below.

- **KESTREL RECEIVED stamp:** round, about 2.5 cm, in red or pink ink with a blue centre at times. It reads
  "RECEIVED" over a large date stamped across the middle (day, month, year), with "KESTREL" small inside and a ring
  of day numbers around the edge. It sits on or next to the "Received by the Engineer" box, at the right of the
  contractor block.
  - A second RECEIVED stamp in the same style often sits on the **"Received by the Contractor"** box at the
    bottom: our own receipt of the return.
- **Comments,** in one of two shapes:
  - Handwritten blue or black ink in the Section B comment area: one to ten lines, often "Refer to the attached
    comments / CRS / drawing".
  - Typed red text such as "Refer to attached Engineer's Comments Sheet", with a reviewer name and date in red and
    a large red boxed code letter (C / B) next to Approval Status.
- **The code:** one Approval Status box ticked or circled by hand (or the red letter box).
- **The engineer's signature:** a scrawl or a cross over "For and on behalf of the Engineer".
- **"Please see attached notes: no. of pages (N)"** is sometimes filled in.
- **Our signed-by-us marks** are still there.
- **Two-page forms:** the stamp is on page 1 and the comments, code and signature are on page 2.

### FULL SUBMITTAL: the whole package

This is the form plus everything attached: drawings, data sheets, test reports, compliance statements, sample tags,
document index sheets and replies to comments. Packages on disk run from 3 to more than 500 pages.

- **The cover is not always page 1.** Seen first: a sample tag, a "DOCUMENT INDEX SHEET", a "REPLY TO CONSULTANT
  COMMENTS" sheet, and a supplier compliance statement. The form must be found in the first pages, by its header
  text or, for a scan, by its layout.
- **The pages after the form** are drawings (landscape sheets with title blocks), brochures or data sheets. They
  are not form pages.
- **The cover inside a full package can be FRESH or COMMENTED.** The returned package carries the commented cover.
  So FULL is not a cover kind; it describes the PDF, and the cover kind comes from the form page inside it.

## What the classifier can use

| Cue | How |
|---|---|
| Form page and header | pymupdf text when there is a text layer (about 25% of files); otherwise OCR or the layout (black header box, ruled sections) |
| Two-page form | the "Page 1 of 2" footer text; Section B on page 2 |
| RECEIVED stamp | red/pink ink blob on the right of the contractor block (the "Received by the Engineer" box); OCR of "RECEIVED" and a date |
| Our company stamp | blue round blob in the contractor block (expected on fresh-signed copies, not a consultant mark) |
| Comments | ink (blue/black handwriting or red typed text) inside the Section B comment area, which is blank on fresh copies |
| Code | a tick or circle in an Approval Status box; or the red boxed letter |
| Full package | page count above the form's 1–2 pages; pages after the form are not form pages |
| Unsure | anything ambiguous: a scan the OCR cannot read, a stamp without Section B visible, an unknown layout |

Rule: a file is served as a specific kind only when its cues agree. Otherwise it is "unsure" and never served as
that kind.

## Coverage notes (counts only)

- Study set: 88 files from 10 submittals.
  - Hand labels: 46 fresh (both flavours), 37 commented, 5 with the cover not on page 1.
  - 50 files are full packages (more than 3 pages).
- Filing folders: 48 files, all of them fresh-signed, commented or other correspondence. No received-only copy.

## First live run of the Gmail step (supervised, before enabling it)

The mail step (`python -m zevbot.transmittals mailfetch`, run by the ZevBot-DCSync round only when
`transmittals.gmail_fetch` is true) has only been tested with a fake fetcher. Run it once by hand, watching:

1. **Preconditions.**
   - `claude auth status` shows a claude.ai subscription login; the step refuses anything else.
   - `STOP_BOT` is absent.
   - The live bot can keep running: this step only reads mail and writes the cache.
2. **A small queue.** Copy `<transmittals dir>/fetch_queue.jsonl` aside, then leave 2 or 3 known items in it:
   - one submission mail with a PDF attachment;
   - one link-only submission mail.
3. **Run it** with a temporary config that sets `"gmail_fetch": true, "mail_cap": 3`:
   `python -m zevbot.transmittals mailfetch --config <temp config> --server claude_ai_Gmail`
4. **Check:**
   - The printed counts (asked / attachments / cached / links / unsure / errors).
   - `python -m zevbot.transmittals coverage`.
   - The new rows in index.sqlite: source `mail`, rank 0, and only cover pages (1-2 pages each).
   - For the link-only item, a row in `links` whose URL is the single file-share link of our own sent mail, not a
     signature, quoted or image link.
   - Nothing was downloaded from the link; only Gmail tool calls appear in the run.
5. **Ask the bot** "cover page of <ref>" for one item and check the caption kind and status.
6. **Only then** set `transmittals.gmail_fetch: true` in config.local.json; the DCSync round then runs it inside
   the mail window and cadence. If anything looks wrong, leave it off and restore the saved queue file.

### What the mail step reads and deletes (after the first supervised run, 16 Nov)

- **Downloaded files.** The Gmail connector's download tool does not return the file. It saves a
  `mcp-<server>-blob-*.pdf` file in Claude Code's tool-results folder for the run's session and names it in its
  text result. Only that blob NAME, taken from the download tool's own result, is used. It is looked up locally in
  this run's session folder (the session id comes from the transcript's init event), or by that unique name under
  `~/.claude/projects`. No path is ever taken from mail text.
- **Accepting a blob.** It must be a real PDF within the size cap, and the attachment name the tool reports must
  name the exact ref + rev. The blob is deleted after reading, whether it was used or not. A result naming two blobs
  is refused.
- **After every run**, even after a timeout, every `mcp-<server>-*` file that the run's session wrote (blobs,
  oversize-result spills) is deleted.
- **Searches** use THREAD_VIEW_SUMMARY with pageSize 5, so a result is not cut off.
- **Commented copies** come from the consultant's RETURN mail for that exact ref + rev, searched only when MASTER
  LOGS shows the revision returned. A return attachment is kept only when:
  - a full-message result shows it came from an allowed consultant domain, with that exact attachment name; and
  - the classifier reads it as COMMENTED.

  Links are never taken from return mails. The allowed domains are `transmittals.consultant_domains`, or by default
  the sender domains of the index's own return mails (seen 20 or more times). Run `mailfetch --show-domains` to print the list in use, and set it explicitly before enabling. The
  sender is the one real address of the From header (a display name never counts), and a name that any other
  message also lists, or that was downloaded twice, is refused. Check that list during the
  supervised run.
- **Queue rules:**
  - nothing found: the item is kept and tried again after a day, and dropped after 5 empty tries;
  - a failed run (logged out, an error, a timeout): it waits a day at the back of the queue, and is dropped after 30
    failed runs; a crash after a successful fetch counts as a try.

### Debugging a run (`mailfetch --debug`)

The step reads its own `claude -p` transcript. The light check for this path:
- exit 0, and every line of the stream is one JSON event;
- every download / get-thread call has an answer;
- an error on a search (an oversize result spilled to a file) is tolerated;
- there is no pagination rule: a targeted fetch stops at the matching mail.
- the final result event must be `success` and at least one search / get-thread / download call must have come back
  without an error. A disconnected connector, or a run that only errored, is a failed run, not "nothing found".

The strict index-sync validator in `scripts/dc_gmail_fetch.py` refused every targeted run, which is why the second
supervised run cached nothing. The child also gets `MAX_MCP_OUTPUT_TOKENS=60000`, so a search is not spilled into a
file it cannot read.

`--debug` prints, per run, only these:
- the tool names called, their error flags and result lengths;
- any permission denials, and the final result subtype with its turn count;
- whether a session folder was found;
- per download result, the blob names, whether each blob was found and was a PDF, and the outcome of the name check
  (kept / blob not found / not a PDF / no attachment name / name is another ref or rev).

It never prints mail text, subjects or addresses.

### After supervised run 3 (16 Nov)

- **Blob gone by parse time** (found = false, no session folder).
  - The child's stream is now read line by line, and the blob a download result names is read into memory the
    moment that result arrives. A file the CLI removes on exit is still captured.
  - The child runs in a folder this step controls (`<temp>/zevbot-mailrun/run-*`), with TEMP / TMP inside it.
  - The path the result names is used only when, by string alone, it is a local drive path inside the projects root
    or that run folder; nothing else is touched.
  - `--debug` prints, per captured blob, the CLASS of the named folder (projects/<proj>/<session>/tool-results,
    run_dir, temp, other), whether it existed when read, and found / PDF. Never the path.
  - Everything is removed only after parsing, including the run folder.
- **Empty MAT searches:**
  - The first search no longer passes the summary view; spills are prevented by MAX_MCP_OUTPUT_TOKENS instead.
  - An empty result retries with the reference tail (`MAT-LAN-NGB-KES-0016`), then the subject form (`<full>_<rev>`).

### After supervised run 4: provenance first

- **The rule.** A PDF from OUR sent submission mail for exactly that ref + rev is a fresh copy by provenance:
  signed when the company's stamp shows, else clean. A PDF from the consultant's return mail for that ref + rev is the
  commented copy by provenance. The classifier is only a veto:
  - a sent copy showing KESTREL's stamp is refused;
  - a return copy that reads positively as fresh (no stamp, no comments) is refused.
- **The cover page** is the form page when it is found, else page 1 only when page 1 itself reads as a submittal
  form. A drawing sent beside the form is never the cover. A package longer than the form is kept whole as the full
  submittal (within the cap).
- **The index** records the source (`mail_sent` / `mail_return`) and the kind basis (`provenance` / `classifier`).
- **`--debug`** prints each search call's exact query and pageSize (they hold only the reference).
- **The prompt** asks for each query string exactly, adds a last search without `in:sent` (keeping only messages
  labelled SENT), takes the attachment ids from the full message, and calls no other tool.


### After run 5 (full reference, who sent it)

- **The full reference** is what every query uses: MASTER LOGS' `ref` for that revision, else for any revision of
  that reference, else built as `HVP-PLAZA-{TYPE}-{DISC}-NGB-KES-{NUM:04d}`. The short key (`MAT-LAN-0016`) is never
  searched: subjects carry the full reference.
- **"Ours"** comes from Gmail's own data: the message is labelled SENT, or its one From address is in
  `transmittals.our_senders` (addresses or domains; default the company domain). Never a display name.
- **Return copies** come only from messages that are not SENT, not from one of ours, and from a consultant domain.
- **Binding:** a download whose message id is known counts only when that id is one of those messages. Without an
  id, the file name must be listed by such a message only.
- **`--debug`** counts which rule decided each message (`rule_sent_label`, `rule_our_senders`,
  `rule_consultant_domain`, `rule_not_ours` / `rule_other_sender`) and why a subject failed (`subject_other_rev`,
  `subject_ref_missing`, ...). It shows counts only, never an address or a subject.

### After run 6 (titled names, replies)

- **Attachment names** like `<full ref>_<rev> <title>.pdf` or `<full ref>_<rev>.pdf` are read from the reference
  token that starts the name, with its own revision suffix. A title's other references or "Rev" words don't count.
  Unicode dashes and odd spaces are read as plain ones. `--debug` shows `name_ref` and `want_ref`
  (references only).
- **Subjects** are matched by the parsed reference, not a literal string. A subject failure says why: `ref_missing`,
  `no_rev`, `other_rev`, `reply`, `other_refs`.
- **The prompt** searches `in:sent "{full}_{rev:02d}"` first and skips RE: / FW: subjects.
- **Review hardening:**
  - Without the SENT label, a From address of ours counts only when a To or Cc address is at a consultant domain.
  - A subject must carry the full reference itself, not just the same type, discipline and number.
  - JSON is read only after a short prefix with no brackets, and must run to the end of the result.

### After runs 7–8 (the index names the message)

- **Lookup:** for a queue item, the Gmail index (`gmail` table) gives the submission messages for exactly that ref and
  revision, and the return messages. Up to 3 each, newest first; ids must be plain characters.
- **Child task:** "get_thread `{thread_id}` FULL_CONTENT; for message `{message_id}` ONLY, download each PDF
  attachment". Its only allowed tools are get_thread and download. No search.
- **Binding:** a download counts only when its message id is an indexed id, and the full message also proves it
  (SENT label or our sender for ours, consultant domain for returns). There is no name fallback.
- **No mail:** when the index's newest mail is past the log's send date and no submission row exists, the item
  leaves the queue and is counted as `no_mail` in `coverage`. The mark (`no_mail.jsonl`) carries the index date and
  is dropped once a newer import lands. A revision sent after the index's newest mail stays queued as an empty try
  (`not_indexed`).
- **Search** is used when the index has no `gmail` table, or cannot tell: a row of that reference with no revision,
  or one classed `other` / `consultant_other`. It is also used for the return phase when no return row is indexed.

### After run 9 (alias mailbox)

- **Indexed submissions:** a message without the SENT label (a shared or alias mailbox) is ours when its id is the
  indexed submission id and its From address (parsed out of the display name, lower case) is on one of our domains.
  The index row was itself written only for our domain to a consultant.
- **Returns:** still need a non-SENT message from a consultant domain, bound to the indexed return id when one exists.
- **`--debug`** names the rule (`rule_sent_label`, `rule_indexed_our_domain`, `rule_our_senders`) or why not, by class:
  `rule_not_ours_our_domain_unproven`, `rule_not_ours_other_domain`, `rule_not_ours_no_from`. No addresses.

### After run 10

- **Withdrawals:** a withdrawn revision (log status W) is never "returned", so there is no return phase for it. A mail
  whose subject says withdraw is never a return copy (`rule_withdrawal`).
- **Failures:** a failed return run alone no longer makes the whole fetch failed. A crash after a fetch is counted
  apart (`crashes`) from a failed run (`failed_runs`); both stay in `errors`.
- **`coverage`** adds `revs_cached_not_in_log`: revisions cached that the MASTER LOGS snapshot does not list yet.

### The cache works on demand

On a request for an owner / admin that the cache cannot answer, the bot looks right then and sends what it finds; the
background sync only pre-fills the cache.

1. A progress card at once (house style, below): "⏳ *Fetching commented cover sheet*", the Ref and Title rows and the
   italic "_Checking the office server and Gmail…_".
2. The server: `transmittals.server_roots` (config only, e.g. the project share's SUBMITTALS tree in UNC form) and
   `local_roots`. The share is slow, so the lookup goes straight to the reference's folder: the type's own top-level
   folder first (`TYPE_FOLDER_WORDS`: "05- Technical Submittal" for TEC, "07- Prequalification" for PRQ ...), inside any
   folder the subfolders that carry the discipline code first ("General" / "TEC-GEN" for GEN, "MEP"), and it ends there
   when the reference's folder is found; the rest of the share is walked only when it is not (bounded by the budget,
   `ref_dirs`, 40 s). Only the reference's own folder (or a folder with a PDF named for it) is read, never another
   reference's folder; the classifier, revision-agreement and source rules are the backfill's (`scan`), with its own
   60 s budget (a search that used all its time once left the scan 5 s: live, a TEC ref, 18 Nov).
3. Gmail, when `transmittals.gmail_fetch` is on: the exact indexed message for that ref and revision, one item, the
   haiku fetcher, about 45 s per phase. Nothing is fetched if the server already had the sheet.
4. Found: the sheet is cached and sent with the normal caption. Not found: ONE card, "🔎 *<Kind> not found*", with the
   Ref and Title, the log's own Status / Returned rows (code and return date), exactly where it looked ("Checked: The
   office server (05- Technical Submittal › General › TEC-GEN)", "Checked: Gmail (no indexed return mail ...)", or
   "The office server: not reachable"), and what IS cached for that reference as a numbered pick (fresh cover sheets,
   the commented copy, the full submittal, a comment sheet; this revision first, then the others). A bare number or a
   swipe-reply to the card serves the option (`OptionPicks`, 24 h in `tx_options.json`). No promise to send it later
   is made: nothing watches for a later sync. The item stays queued for the background fetch.
5. It runs in its own worker, so no other sender waits; at most the progress card and the result are sent. With no
   source configured the card says "Checked: my cache only".

### House style

Every message of the transmittal and file paths is built with `zevbot/housestyle.py` (`card`) in the DC status card's
shape: a bold heading line with one emoji, labelled rows with one icon each ("📄 *Ref:* ...", "📝 *Title:* ...",
"❔ *Status:* ...", "📬 *Returned:* ..."), numbered picks one per line ("1. *Fresh cover sheets* · Rev 0"), and an italic
next-step footer. `problems()` checks a finished text; the pilot logs and counts a message that is not in the style
(`style_problems`) and `tests/zevbot/test_tx_style_smart.py` walks every builder in both languages. Captions of sent
sheets are cards too (heading = the kind, then Ref, Part, Title, Status, Returned).

`scripts/tx_sweep.py` is the read-only sweep that checks every MASTER LOGS submittal reference resolves to the same
record through the list, the pick and the serve path (before / after counts).
