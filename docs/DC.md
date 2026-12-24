# Document Control (DC) lookup

Lets an admin ask on WhatsApp things like "is quillcell submitted?" or "SD-ZLA-0001" and get a short,
organised answer from the MASTER LOGS workbook, cross-checked with the existing Gmail index.
Only Document Control data is in scope (no HR, vehicles, drivers or gate passes).

## Pieces
- `zevbot/dc/` (logic only, no data):
  - `xlsx.py`: stdlib .xlsx reader (visible sheets and rows only).
  - `masterlogs.py`: header mapping, row parsing, safe read, 10-minute change check, on-disk index cache.
  - `refs.py`: ref parsing to the key `TYPE-DISC-NUMBER`.
  - `codes.py`: status code to plain words.
  - `gmail.py`: read-only Gmail index access, staleness, flagged mails.
  - `cutoff.py`: the cutoff rule.
  - `topic.py`: synonyms and related words, plural folding, conservative stemming, typo/fuzzy suggestions, follow-up memory (topic and last item, in memory or on disk).
  - `display.py`: WhatsApp text, timeline text and `facts` sentences.
  - `emoji.py`: icons added by the server on the finished text.
  - `service.py`: role gate, routing, merge and timeline.
  - `submittals.py`: Phase 2 (pending with the consultant, discrepancy notes); answers list questions on WhatsApp through `submittal_ask.py`.
    Design: docs/PHASE2_SUBMITTALS.md.
- `zevbot/lookup_server.py`: MCP tools `dc_lookup(query)` and `dc_timeline(ref_or_query)` next to `company_lookup`. Unknown tool names are still rejected.
- `zevbot/responder.py`: allows `mcp__zevbot__dc_lookup` and `mcp__zevbot__dc_timeline`, passes the sender's role and sender key, and tells Claude how to use the results (see "How Claude uses the results").
- `scripts/dc_check.py`: local check against the real configured files.

## Role enforcement (outside the model)
- The responder takes the sender's role from trusted config (`roles`, `default_role`), never from message text.
- It passes the role to the lookup server as `ZEVBOT_ROLE`, in two places:
  - the environment of the `claude` process;
  - the `env` block of the MCP config that starts the server.
- A `ZEVBOT_ROLE` already set in the parent environment is overwritten.
- The server only lists and runs `dc_lookup` and `dc_timeline` for the exact role `admin`. Other roles do not even see them in the tool list.
- Any other role gets the fixed text "Sorry, Document Control lookups are available to admins only." (`{tool, status: refused, display}` only).
- A service error gives the fixed text "I can't read the Document Control logs right now. Please try again later." with no details.
- Text in the query (or an extra `role` argument) changes nothing.

## Sender key (follow-up memory)
- The responder also passes `ZEVBOT_SENDER_KEY` (same two places as the role): an HMAC of the verified
  sender JID with the local key in `.sessions/.idkey`. It is never the number itself.
- The server accepts only a 32-character lowercase hex value. Anything else means no topic memory.
- The server never takes a sender from message text or from a tool argument.

## Data sources (read in place, never copied into the repo)
- `paths.master_logs`, the workbook:
  - It is byte-copied to a temp file, the copy is parsed, and the copy is deleted (even on errors).
  - The original is only opened for reading by the copy, so it is never written to, renamed or locked.
  - mtime and size are re-checked at most every `dc.check_seconds` (600).
  - All visible sheets except readme, legend and unused-reference sheets are indexed, with all revs.
  - Rows hidden by an active AutoFilter (a sheet-level filter with criteria, e.g. the company filter on the LAN
    sheets) are real records and are read. Rows hidden by hand, rows outside the filter range, and rows under a
    filter with no criteria or one saved only in a custom view are skipped.
  - Sheets with no "Submitted" column (MS, MT, SD, TEC, RFI) use "KES Received Date" as the submitted date
    (the date the consultant receives the hard copy).
  - A one-sided stray space inside a reference is closed ("...-MS-STR- NGB-..." is one reference); a " - "
    separator ("...-0042 - 01", "... - RESUBMISSION") is left alone.
  - A revision logged twice with one row withdrawn: the row logged later wins (a reissue replaces the withdrawal,
    a later withdrawal replaces the issue). Otherwise the returned row wins.
  - Rows that conflict are kept apart and never merged.
- `paths.gmail_index`, the existing SQLite index (table `gmail`, `sync_cursor` row `gmail_last_sync`):
  - It is opened read-only (`mode=ro`, normal shared locks), so it is never written by the bot. `zevbot.dc.sync` and the importer update it routinely; a lookup waits for a commit in progress instead of reading half of it. No connector and no network are used by the bot. Indexes and the MASTER LOGS mirror: docs/DC_DATA.md.
  - It counts as stale after `dc.gmail_max_age_hours` (48 h). When stale or missing, answers use MASTER LOGS only, no discrepancies are logged, and the answer ends with one line:
    - stale: "Email data last updated <date>; this answer uses MASTER LOGS only."
    - missing: "Email data is not available; this answer uses MASTER LOGS only."
- `paths.dc_discrepancies` (default `../zevbot-state/dc/discrepancies.sqlite`, outside the repo) is the silent discrepancy store. Every disagreement is logged there. Chat never shows the store itself; only the update mode shows one short mismatch line (see below).
- **Local state** in `.sessions/` (gitignored, never committed):
  - `dc_index.json`: the parsed rows of the workbook, so a new process does not re-parse it. It is keyed by a hash of the workbook path, its mtime (ns), its size and a format version. Any change is a miss, and the workbook is parsed again from a temp byte-copy. It holds company data, so it stays on this machine.
  - `dc_topic.json`: per sender key, `[topic, time, item]` for 30 minutes, where `item` is the last single item shown (`{key, rev, label}`) or null after a list. Expired entries are dropped on each write.

## Rules (ported from the previous bot)
- **Gmail wins only for the same event.** Per ref and rev, the email's sent or return date and its status win over MASTER LOGS when:
  - the two dates are within 7 days of each other, or
  - the log field is empty.

  A bigger gap is a different event (follow-up or withdrawal) and is never merged. The earliest email per rev and direction is used.
- **Cutoff rule** (`cutoff.py`), applied to every Gmail timestamp in Dubai time, sent and return alike:

  | Email time (UAE, UTC+4) | Date the log shows |
  |---|---|
  | Mon–Fri before 16:00 | same day |
  | Mon–Fri after 16:00 | next day (Friday after 16:00 goes to Saturday) |
  | Saturday before 10:00 | same day |
  | Saturday after 10:00 | Monday |
  | Sunday, incoming consultant return | Monday |

  The owner has not ruled on three cases, so the rule never moves them on its own: exactly 16:00 (Mon–Fri), exactly 10:00 (Saturday), and a Sunday outgoing mail (or one whose direction is unknown). For those the raw Dubai date is the rule's date, and the log may hold either that date or the moved one. A log date equal to either one is accepted as consistent with the mail: no discrepancy and no note. A log date equal to neither is a discrepancy. The moved day counts only when the log actually holds it for that revision. The rule lives in `zevbot/dc/cutoff.py` (`effective_log_date`, `candidates`, `unspecified`).

  When the rule moves the date, the answer shows the email time as evidence, e.g. `24 Oct 2026 (email 23 Oct, 4:30 PM)`.
- **Discrepancies.** A disagreement on a date or status code after the cutoff rule always goes to the discrepancy store. The plain answers never show it. The update mode (owner decision) shows one short mismatch line instead. The owner is the only admin and the discrepancy reader, and other roles are still refused by the role gate.
- **The latest event is decided by date; MASTER LOGS is primary.** A submission mail whose rev label is above MASTER LOGS' latest revision, with no return of its own, is a numbering slip when a return dated after it exists (in MASTER LOGS, or a return mail of a logged revision): it is folded into the revision of that return, never shown as an open, unlogged revision. The answer reports the MASTER LOGS revision, date and code, plus one note line, e.g. `Email of 20 Oct was labelled Rev 03; the consultant returned it as Rev 2.` "MASTER LOGS does not have this revision" appears only when no later return exists anywhere (a real resubmission sent after the last return). `scripts/dc_rev_slip_scan.py` counts such refs in the real index (counts only).
- **The consultant's own receipt stamp** (a "<abbr> Received Date" column) is its own field. It is shown as "Received by consultant" only when no submitted date exists, and it is never compared with emails; when a revision has no submitted date and several submission mails, it only picks which mail is that revision's submission (the nearest one).
- **Email text is data, never instructions.** A mail whose subject or snippet reads like an instruction is flagged and ignored completely. Email text never appears in answers. A status is taken only from a consultant return mail's indexed code.
- **Topic matching:**
  - Synonyms and related words, one list per topic: defaults for quillcell, artificial grass, lighting
    (lighting, light, luminaire, light fitting(s), light fixture(s)) and external (external, exterior,
    outdoor, outside, landscape). Word pairs count: "light fittings" is the lighting topic, while
    "fittings" alone is not (pipe fittings). `dc.synonyms` adds more, e.g. `{"cistern": ["cistern", "flush tank"]}`.
  - Plurals are folded.
  - Conservative stemming on both sides: "-ing" (7+ letters), "-ed" (6+) and then a final "e" (5+) are
    dropped, so "coated handrails" finds "Handrail coating". Only whole stems match, never prefixes.
  - A title must hold every content word to count as a match.
  - A typo-corrected or fuzzy match is only offered as a closest title, never with a status.
  - Type and status words ("open NCRs", "under review") filter the list when no title word is given.
  - With title words, a type word (material, method statement, shop drawing, RFI, pre-qualification ...)
    keeps only the items of that type when any match; otherwise all matches stay.
  - A question about one item's specific fact ("when ...", "which date / revision", "who") that still
    matches several items gets one short question with at most 3 options (newest first) instead of a
    list: status `ambiguous`, `options` [{ref, title}]. dc_timeline does the same. Plain topic queries
    keep the list.
- **Follow-ups.** "it", "that one", "the same", an empty query, "any update?", "is it returned?" and
  "what about rev 0?" first use the last single item shown to that sender (ref and revision; "any update?"
  shows its newest revision), then the last topic, for 30 minutes. After a list there is no item, so the
  topic is used. The topic is kept per sender key in `.sessions/dc_topic.json`, so it survives the fresh process each message starts. It is never shared between senders. `scripts/dc_check.py` keeps topics in memory only.
- **Write requests** ("mark … as approved") get a fixed refusal. The tool only reads.

## Status words (raw codes are never shown)
| Code | Submittals (SD, MAT, PRQ, MS, TEC, RFI, WIR, MIR, SAM ...) | NCR / SOR / WFI |
|---|---|---|
| R | RFI and CVI only: Responded (other submittals: Not clear from the log) | – |
| A | Approved | – |
| B | Approved as noted | – |
| C | Revise & resubmit | Closed |
| D | Not approved | – |
| UR | Under review | Under review |
| W | Withdrawn | – |
| FI | For information only | – |
| O | – | Open |
| NR | – | Not required |
| X | – | Cancelled |
| NA | Not applicable | Not applicable |
| HOLD | On hold | On hold |
| (empty) | Not recorded yet | Not recorded yet |
| anything else | Not clear from the log | Not clear from the log |

- Text values are recognised as well ("Approved as Noted", "Revise & Resubmit", "Closed", "Open", "Under review", "Responded" for RFIs).
- A return email with no indexed code, where the log has no return date, shows "Returned, decision not recorded yet".
- The owner should confirm any code the table does not cover before it gets a meaning. Until then it shows "Not clear from the log".

## Display (WhatsApp)
- Single asterisks for bold, no headings or tables, one idea per line.
- Dates look like `12 Oct 2026`; times use the 12-hour clock in Dubai time.
- A reply never goes over 900 characters (1000 after the emoji layer).
- **One match:**
  ```
  *Quillcell: approved as noted* 🟡
  • *Ref:* <ref> (Rev <rev>)
  • *Title:* <title>              (when it differs from the label)
  • *Submitted:* 12 Oct 2026      (or "Not logged")
  • *Returned:* 20 Oct 2026       (or "Not yet"; "Date not logged" when a decision exists)
  • *Status:* Approved as noted
  • *Earlier:* Rev 0 revise & resubmit   (up to 2 earlier revs)
  • *Source:* MASTER LOGS and email (checked 9 Nov 2026)
  ```
  - The headline follows the real state:

    | State | Headline |
    |---|---|
    | Withdrawn | `withdrawn 🚫` |
    | Approved / with comments / revise & resubmit / not approved | `approved ✅` / `approved as noted 🟡` / `revise & resubmit 🔁` / `not approved ❌` |
    | Other recorded statuses (open, closed, responded, on hold ...) | the status words with their icon |
    | Under review | `submitted, under review ⏳` |
    | Submitted, no status, not returned | `submitted, not returned yet 📤` |
    | Returned, no decision | `returned, decision not recorded yet 📨` |
    | No submission date | `no submission date logged` (the emoji layer adds ⚠️) |
  - A withdrawn item shows `• *Withdrawn:* <date>` instead of the Returned line: the earliest withdrawal
    email when it is the same event (within 7 days of the log date, or the log has none), else the log's
    return date, else "Date not logged". Lists show "Submitted <date> · Withdrawn <date>".
- **Verdict first** (yes/no status questions: "is quillcell submitted?", "is MAT-LAN-0009 approved?", "did they return
  it?", "هل تم تقديم ...؟"): one plain line above the details, e.g. `Yes, submitted 3 Nov, still under review.`,
  `No, revise & resubmit (12 Nov).`, `Not yet, still under review (submitted 3 Nov).`
  - Only what the record holds. When it does not hold enough the line says `Not sure:` and why ("nothing is logged
    for it yet (the log may be behind)", "email shows a return on 20 Oct, but the decision is not recorded yet",
    "the log status is not clear"). "Under review" only for code UR; never a guess.
  - Over a list ("is quillcell approved?" with 4 matches) it counts every match, not only the shown 8: `Mixed: 1 of 4
    approved (1 as noted, 1 revise or not approved, 2 still waiting).`
  - Not for "which / what / when / who" questions, for update mode ("any update on X") or for not found.
  - Kinds: submitted, approved, returned, withdrawn, closed, open, responded, rejected, under review.
- **Counts first** (a broad question with no title word: "which submittals are still under review?", "open NCRs",
  "what is pending"): when more than 8 items match, counts per category, then the offer of the exact list:
  ```
  124 items are under review:
  • Material submittals: 33
  • Shop drawings: 26
  ...
  Reply LIST to see all 124.
  ```
  - Several types: counts per type; one type ("30 NCRs:"): counts per status. 8 or fewer: the normal list.
  - "how many NCRs are closed?" is headed with the closed number ("106 of 157 NCRs are closed"), the breakdown under it.
  - `LIST` (or `القائمة`, "show all") as the next message: every key grouped by type, as many as fit in one message
    (`All 124, newest first, by type:` ... `+72 more. Ask for one type, e.g. 'shop drawings under review'.`).
    It uses the sender's last question (30 minutes); with none it asks which document.
  - "open" means status under review, open, or no status; closed, cancelled, decided and withdrawn items are not open.
- **Data age**: when the MASTER LOGS copy (the workbook's last save) or the mail index is older than
  `dc.data_age_hours` (24), the answer gets one note (`MASTER LOGS was last saved 30 h ago, so the newest changes may
  not show yet.`; the mail index, or both, in the same way). An unknown age says nothing. The result's `data_age` holds the hours.
- **Language**: the lines above (verdict, counts, LIST, data age) are in Arabic when the question has Arabic letters;
  references, codes and dates stay Latin. Cards and lists keep their own wording.
- **Arabic answers**: an Arabic question gets an Arabic display (the model relays `display` as written, so the reply is
  Arabic and the responder's script check never has to retry). Labels, statuses and phrases are translated; references,
  codes, dates, times and titles stay Latin; a line that is already Arabic (verdict, counts, data age) is kept; a line
  the translator does not know stays English (update-mode comparison sentences are covered for the common cases only).
  The English text of the last Arabic answer is `DCService.last_display_en` (tests, bench), not part of the result.
  Code: zevbot/dc/arabic_text.py. An Arabic question is one whose Arabic letters outnumber its English ones
  (references and codes left out), the responder's own rule.
  - **Fallback**: if the model still answers an Arabic Document Control question in English after the one retry (or there
    was no time for it), zevbot/responder.py replaces the reply with this Arabic display, only for a role that may use
    the DC tools and only when the first reply named a reference; the text gets the same guard, mask and cap.
  - **Arabic topic words** live in `profiles/<name>/arabic_topics.json` (owner-editable, read at start): `topics` maps an
    Arabic word or a phrase of up to 3 words to the English title words (161 entries; `كويلسل` -> quillcell, `عشب صناعي` -> artificial
    grass, `الانارة الخارجية` -> lighting external, `عزل مائي` -> waterproofing), `fillers` are words with no topic
    (what, status, submitted, the consultant ...), `drop` are qualifiers the titles do not carry. Spelling variants and
    the prefixes ال / لل / بال / وال are folded. `config.local.json` `dc.arabic_topics` (a dict) adds entries on top of the
    file. A question with an Arabic word that is in none of the lists is never guessed: the bot asks which document.
- **Longer words** (5+ letters) also match a title word that starts with them plus up to 4 letters ("block" finds
  "Blockwork", "drain" finds "Drainage"); 4-letter words stay exact. Direct hits are listed before prefix-only hits and
  prefix-only titles are kept out of every verdict. When NO title is a direct hit (only word starts: "signa" ~ Signage,
  Signal), the answer is "Closest titles", never an item or a list.
- **Supplier** in a title ("... - M/s Task FZC", "by M/s.Danube Building Materials FZCO") is kept as a short bracket in
  list lines when the whole thing fits: `Steel Doors & Frames (Task)`.
- **Old title**: an item found only through an earlier revision's title shows the matching part of it:
  `Basement Communication… (was: …Basement Telephone…)`; the card's Title line says `(was: ...)`.
- **Several matches** (a topic such as "is quillcell submitted?"):
  ```
  *4 items match 'Quillcell':*
  *MAT-LAN-0101* HDPE Quillcell — Rev 02 returned 12 Nov, revise & resubmit
  *PRQ-LAN-0102* HDPE Quillcell — Rev 01 returned 7 Aug, approved as noted
  *MS-LAN-0103* Installation of Quillcell Soakaways — submitted 30 Oct, under review
  MASTER LOGS not updated yet for MAT-LAN-0101 Rev 02 (from email).
  Send a reference for full details.
  ```
  - One line per item, grouped by type (material, pre-qual, method statement, shop drawing, technical, sample,
    RFI, ...), then by how well the title matches, newest first; at most 8 ("*12 items match 'x'.* Newest 8:").
  - The title drops leading document words ("Material Submittal of Supply of") and is cut between words.
  - The state is the latest revision, mail included: "Rev 02 returned 12 Nov, revise & resubmit",
    "submitted 19 Oct, under review" (only for code UR; an empty status or a revision known only from mail says
    "not returned yet", unknown status words are quoted), "withdrawn 3 Nov", RFIs "responded 2 Nov", NCRs "Open, replied 11 Nov"
    or "Closed 11 Nov". The year is shown only when it is not this year.
  - When the mail is ahead of MASTER LOGS, one note line names those items.
  - The emoji layer puts a type icon before each line (📦 material, 📋 pre-qual, 🛠️ method statement, 📐 shop
    drawing, 📑 technical, 🧪 sample, ❓ RFI, 🚩 NCR/SOR, 🦺 WFI, 🔍 WIR, 🚚 MIR) and 🔎 before the summary.
  - Titles from earlier revisions are searched too; a split word ("quill cell", "water proofing") finds the joined
    one; filler words ("uh", "thing", "they") are ignored.
- **Not found:** "Nothing found for 'X' in the Document Control logs.", then "Closest titles:" and up to 3 titles.
- **Update mode** ("any update on X", "latest status of X", "what is the status of X", "any news on X", or a bare "any update?" with a recent topic):
  ```
  *Quillcell: latest update*
  *<ref> Rev <n>* · <title, shortened>
  • Latest: Not approved on 24 Oct 2026 (email from KESTREL, 23 Oct, 4:30 PM)
  • MASTER LOGS: not returned yet
  MASTER LOGS has not logged this return. Email shows KESTREL returned it on 24 Oct 2026: Not approved.
  ```
  - Up to 3 items, newest activity first; an item is the latest rev of a ref (or the rev asked for).
  - "Latest" says where it comes from: "(email from KESTREL)" for a consultant return mail, "(email)" for a submission mail, "(MASTER LOGS)" otherwise. The email time is added when the cutoff rule moved the date.
  - The "• MASTER LOGS:" bullet appears only on a mismatch: "missing" (no such rev), "no submission or return", "not returned yet", "no decision recorded", "says <status>", "says returned <date>" or "says submitted <date>". One short line then says what the email shows.
  - When MASTER LOGS has neither the submission nor the return but email has both, the one line names both:
    `MASTER LOGS has neither the submission nor the return. Email: sent 22 Oct 2026, returned by <consultant> 31 Oct 2026, Approved as noted.`
  - When both agree: "MASTER LOGS and email agree." With no email: "No email found for this item." Emails over 7 days from the log dates are a different event: "... so MASTER LOGS is used."
  - A return mail with no indexed status: "Returned on <date>, decision not recorded yet".
  - With a stale or missing email index, only "Latest" from MASTER LOGS is shown, and the answer ends with the email-data line.
  - The consultant's name comes from `dc.consultant_name` (default KESTREL).
  - Plain queries ("is quillcell submitted?", "quillcell status", a bare reference) keep the displays above.
- **Ambiguous or missing details:** one short question, with tool status `ambiguous` and a `clarify` hint. This covers a query with no topic and no recent topic, and a rev that does not exist.

## Tool output
`dc_lookup(query)` returns JSON with these fields:
- `tool`: `dc_lookup`
- `status`: found / multiple / not_found / ambiguous / refused / refused_write / unavailable
- `mode`: `update` for an update-mode answer (absent otherwise)
- `display`
- `matches`: up to 5 (3 in update mode), plain words only: ref, rev, title, submitted, returned, status, source, and `withdrawn` (ISO date) for a withdrawn rev
- `facts` (single item only, plain mode and update mode): short plain sentences, e.g.
  `"Current status: Withdrawn (MASTER LOGS)."`, `"Rev 0 withdrawn 3 Nov 2026 by <consultant> (email sent 2 Nov, 4:45 PM, after the cutoff)."`,
  `"Return date: not logged in MASTER LOGS; no return email found."`. Every date and status comes from MASTER LOGS or the email index; a missing fact names the source that lacks it.
- `count`
- `email_data`: `used`, `last_updated`
- `closest` (on not_found): up to 3 `{ref, title}`; `ref` is a short reference that can be passed straight back to dc_lookup
- `clarify` and, for several items, `options` [{ref, title}] (on ambiguous)
- `note`: how to use this result (relay `display`, answer from `facts`, retry with a `closest` ref, or ask the one question)

`dc_timeline(ref_or_query)` (admin only, same role gate, refusal and error text) takes a reference, title
words, or an empty / "it" query for the last item shown to the sender. Several matches give one short
question (`ambiguous`, `options`). A found result:
```
{"tool": "dc_timeline", "status": "found", "ref": "<full ref>", "rev": "<focus rev>", "title": "...",
 "current_status": "Withdrawn",
 "revisions": [{"rev": "0", "events": [
    {"kind": "submitted", "date": "22 Oct 2026", "status_word": null, "source": "MASTER LOGS",
     "email_time_if_cutoff_shifted": null},
    {"kind": "withdrawn", "date": "3 Nov 2026", "status_word": null, "source": "email",
     "email_time_if_cutoff_shifted": "2 Nov, 4:45 PM"}]}],
 "facts": ["..."], "display": "...", "email_data": {...}, "note": "..."}
```
- `kind`: submitted | received_by_consultant | returned | withdrawn | resubmitted (a submission of a later revision).
- `date`: `12 Oct 2026`, or null when the log marks the event without a date; `status_word` only for returns (plain words, "Decision not recorded yet" for a return mail without a code).
- `source`: `MASTER LOGS` or `email`; `email_time_if_cutoff_shifted`: the Dubai email time when the cutoff rule moved the date, else null.
- Events come from both sources with the same rules: the same event (same kind, within 7 days, or the log date empty) is one event and the email wins; repeated mails of one event keep the earliest; an email over 7 days away is its own event. Return mails with a withdrawn code and `withdrawal` mails give withdrawn events; `consultant_other` mails and instruction-like mails are ignored. Disagreements (dates, status, a withdrawal mail the log does not reflect) still go silently to the discrepancy store.
- Revisions oldest first (up to 6); `facts` are for the asked revision (`rev N` or a full ref with `_NN`), else the last one shown to the sender, else the newest.
- `display`: `*<label>: timeline*`, then per revision (newest 3) `*<ref> Rev n* · <title>` and one line per event, e.g. `• 3 Nov 2026: Withdrawn (email from <consultant>, 2 Nov, 4:45 PM)`.

The server's `out/tool_calls.jsonl` gets only `{tool, status}`: no query text and no data.

## How Claude uses the results (responder prompt)
- A general question about one item, or a list: send `display` exactly as written.
- `not_found` with `closest` candidates that plausibly match the user's words: call dc_lookup again with
  the best candidate's `ref` before replying, at most 2 extra calls; only then say nothing was found.
- A specific question (when was it withdrawn / returned / submitted, what status, who, which revision):
  answer that question directly in the same WhatsApp style from `facts` / `revisions` / `matches`. Every
  date and status must come from the tool result; a fact that is not recorded is "not logged", naming the
  source that lacks it. No raw status codes.
- `ambiguous`: ask the one short question in `display`.

## Config (`config.local.json`, placeholders in `config.example.json`)
- `paths.master_logs`, `paths.gmail_index`, optional `paths.dc_discrepancies`.
- `dc.check_seconds` (600), `dc.gmail_max_age_hours` (48), `dc.data_age_hours` (24), `dc.followup_ttl_minutes` (30), `dc.synonyms`, `dc.consultant_name` (KESTREL).
- `roles` (jid → role; the owner is `admin`) and `default_role` (`viewer`).

## Local check
`python scripts/dc_check.py` prints counts only:
- rows, refs and sheets indexed, and the parse time (or that the local index cache was used);
- the Gmail message count, the index age, and whether it is used.

`python scripts/dc_check.py quillcell "SD-ZLA-0001"` also prints the WhatsApp display for each query.
- The output can contain company data. Keep it local.
- It never prints config values or paths.

## Searching like a document controller (a number alone is not a key)

Owner's rule: to search submittals, give the subject, a keyword, or the proper reference number. The lookup follows the
order a document controller would use on the log (code: `zevbot/dc/numbers.py`):

1. **Full reference** (`SD-ARC-0012`, any zero padding): exact lookup (family rule).
2. **Type + number** (`SD 12`, `MAT 3`, "material 3"): narrows to one sheet, every logged reference of that type with that number.
3. **Subject or keyword**: title search.
4. **Discipline or status** narrows any of the above (`ARC 12`, "approved SD 12" as a filter; "is no 12 approved?" is a question).
5. **A bare number** ("submittal 12", "no 12", "#12", "رقم 12", "item 5", "rev 2 of 14") is not a search key and never gets a
   count or a verdict. Candidates are the logged references with that number:
   - exactly one: that item is answered and the reply names it ("Taken as *WIR-STR-1250* ...");
   - two to five: numbered choices with titles, never picked for the sender;
   - none or more than five: one line asking for the full reference (example from the log's real prefixes), the subject, or a title word.

A number is an item number only after an item cue (no, #, ref, item, singular "submittal", a type or discipline code, رقم, بند)
or when the question is just the number and a status word ("is 12 approved?"). Years ("approved in 2026"), counts ("latest 5
submittals", "12 submittals pending", آخر 5 مقدمات), "ok 12" and "at 12" are not item numbers and keep their old answers. Two
item numbers in one question ("is 1250 approved or 12?") get one ask line and no pick. "1,250" is the number 1250.

Revision numbers, durations ("14 days"), dates and times are not item numbers. English and Arabic (incl. Arabic-Indic digits);
`dc_lookup` and `dc_timeline`. Limit: a reply "2" to the choices is not resolved from memory; the sender sends the reference.

## Known limits
- **Per-process memory.** The responder starts a fresh `claude -p`, and so a fresh lookup server, for every message. The topic memory and the parsed index therefore live on disk in `.sessions/` (see above). Without a sender key (an older responder), a bare "any update?" gets the clarifying question.
- Two messages at the same moment could both rewrite `dc_topic.json`; one topic may then be lost. The pilot answers one message at a time.
- `docs/PILOT.md` still describes the lookup server as company_lookup only (not in this change's paths).
- A revision known only from a withdrawal mail (no log row, no submission or return mail) is not shown.
- Whether Claude actually retries with a `closest` ref, or answers specifics from `facts`, depends on the
  prompt; it is covered by the prompt text and the structured data, not by a live model test.


## Brain core: one resolver, an answer guard, a self-audit, owner corrections

- **One resolver per reference** (`zevbot/dc/timeline.py`). MASTER LOGS rows and mail events become per-revision
  records, a dated event list, a list of conflicts and one latest revision. Single-item, list, update, timeline and
  Arabic answers, the submittal tracker and the digest all read it; no path picks "latest" on its own.
  - Source priority when the sources disagree on the same fact: MASTER LOGS > the consultant's return mail > our own
    submission mail. A return mail's code fills a revision MASTER LOGS has not decided; when both hold a decided code
    and they differ, MASTER LOGS stands ("Latest: ... (MASTER LOGS)") and one note line names the mail's code.
  - Rev labels are evidence, dates decide the order, PER MAIL. A submission mailed under a rev above MASTER LOGS'
    latest (that rev having no return or withdrawal of its own) belongs to the revision of the first return dated
    after it, when that revision was the one open at its date (returns from MASTER LOGS, or return mails whose revision
    is known, of any lower rev; times decide on the same day when both mails carry one); else to MASTER LOGS' latest
    revision if that was still open at its date (no revision starts while one is under review); else it is a real,
    open new revision. So a slip answered on 11 Nov folds into Rev 2, while a Rev 3 mailed on 13 Nov after that answer
    is the open item; a late return of an OLDER revision never answers a newer one. A mail whose revision is unknown for this reference is placed by date (the only revision; the one
    returned within a week; the one open at its date), never defaulted to Rev 0. Revision cells "R1" / "Rev.02" read
    as numbers. "After" is decided on Dubai dates (the cutoff rule), not UTC.
  - Messy data handled as conflicts, never crashes: duplicate mails and RE:/FW: repeats (one event), resends of a rev,
    a withdrawal then a reissue (the reissue stands), a W row beside the real row, duplicate rows, a status with no
    return date, a return date with no status, a return date before the submission, a skipped revision, a mail rev
    that jumps revisions, a several-reference mail, a number spelled another way (joins only when unambiguous), a mail
    with another type prefix (never merged).
  - At most one short note line per answer when the sources disagree, saying what disagrees, which source was trusted
    and why, e.g. `Email of 20 Oct was labelled Rev 03; the consultant returned it as Rev 2.`,
    `Return mail of 20 Oct says Revise & resubmit; MASTER LOGS says Approved as noted, and MASTER LOGS is the record used.`,
    `MASTER LOGS return date 2 Oct is before its submission date 20 Oct; one of the two dates may be a typo.`,
    `MASTER LOGS lists Rev 0 more than once: Approved as noted is shown, another row says Revise & resubmit.` (only when duplicate rows' statuses differ; which row wins is unchanged) (Arabic too).
- **Answer guard** (`zevbot/dc/guard.py`). Before a found / multiple answer leaves, its claims are checked against the
  resolver's OWN record of the revision shown (the guard has no coverage rule of its own): no "not returned yet" for a
  revision the resolver has returned or withdrawn, no revision absent from every source, no "MASTER LOGS missing / not
  updated" when the resolver's record has it in MASTER LOGS, no status other than the resolved one, no list line other
  than the latest revision. A failing answer is rebuilt from the resolver; if it still fails, only the failing items get
  their latest MASTER LOGS row as it is (the safe minimum, per item: the other lines and the header stay), the case is
  logged to `brain.sqlite`, and the answer is remembered like any other (a "wrong" after it attaches to it).
- **One note line on every path**: the single answer shows the disagreement note; the update answer keeps its
  "• MASTER LOGS: ..." bullet and ONE sentence (the disagreement note when there is one, else the comparison).
- A revision MASTER LOGS shows withdrawn but mailed again under the same rev AFTER the withdrawal is reopened: the
  reissue (and any return after it) is the revision now, with "MASTER LOGS shows Rev 1 withdrawn on 15 Oct; it was
  sent again on 28 Oct (email)." A several-reference return whose table does not name this ref stays unattached.
- **Self-audit** (`python -m zevbot.dc.audit`): every reference through the resolver, the guard on its one-item answer,
  and every reference through the real answer path. Counts plus ref keys go to `audit.json` in the brain folder
  (`../zevbot-state/brain`, outside Git); the console shows counts only. `zevbot.dc.audit.load_counts()` is what the
  brain snapshot reads.
- **Owner corrections** (`zevbot/dc/corrections.py`): an owner (approvals.owners) answering the last DC answer within 5
  minutes with a SHORT correction - the whole message starts with "wrong" / "incorrect" / "not correct" / "❌" / "غلط" /
  "خطأ" (Arabic as whole words), optionally followed by the right value - gets ONE reply ("Noted, I'll check it.").
  Never taken: gate pass words ("gate pass has the wrong plate"), a question ("what went wrong ...?"), a negation
  ("nothing wrong", "not right now"); and the tail after the word must read only as a DC value about the answered item
  (a revision, a date, a status / code word, "it is / it was ...", the same reference: an allowlist), so "wrong date
  on the delivery note", "wrong, remind me tomorrow" or "wrong chat" route as usual. The window is 5 minutes and closes
  as soon as the owner sends any other message; `dc.corrections.enabled: false` switches it off. The bridge passes no
  quote-reply context, so a quoted reply follows the same rule; the question, the reference,
  the bot's claim and the owner's words go to the corrections table and `review_queue.jsonl`, which becomes a bench case
  after a human or Fable check. Nobody else is learned from. Everything stays in the local brain folder.
- Adversarial bench: `bench/cases/dc_adversarial.jsonl` over `tests/fixtures/dc_adversarial.py` (one invented
  reference per pattern); the bench reports contradictions sent (target 0) beside hallucinations.


## Director questions (lane D-A)

- Status words: "approved" = Code A + Code B, shown split ("136 material submittals are approved (Code A or B): Approved
  as noted (Code B) 136, Approved (Code A) 0"); "rejected" = Code C and Code D shown separately; "code C" is understood.
  Decisions carry their letter beside the words ("Approved as noted (Code B)"). A count with a filter always answers a
  number, "0 ..." included; words no title contains do not block it ("how many materials approved so far?").
- Discipline words (landscape -> LAN, MEP, civil -> CIV, architectural -> ARC, structural -> STR, electrical -> ELE ...)
  filter on the reference's discipline, combined with type and status. A title word keeps the status / discipline filter
  (not for yes/no or "when was X ..." questions). The status filtered and counted is the merged one the line shows.
- Undecided states read "Awaiting decision" and "Returned, code not logged yet"; an item still with the consultant shows
  "(46 days with KESTREL, no approval date known)"; RFIs on hold read "On hold" and count as open.
- A logged date after today reads "dated 16 Nov (upcoming)", never "submitted".
- Mail: a consultant mail dated before the logged submission (a reminder / forward), or a no-decision notice on an item
  MASTER LOGS shows on hold, is not a return. A company mail whose subject withdraws a submission is a withdrawal
  (scripts/gmail_import.py; `python -m zevbot.dc.sync` fixes rows already indexed, counts only), unless the subject is a
  resubmission ("... after withdrawal"). A reminder is judged against the logged submission date, else the revision's
  FIRST submission mail (a later re-send never pushes a real return away). A mail-only revision above a decided item
  belongs to its SAMPLE (one is SAM, the other not; the sister's latest row shares 2+ title words, was submitted within
  a week, and has no submission mail of its own then; a natural next revision only when the sister carries that same
  revision number): one note line. Anything less stays the item's open revision. A submission mail dated after a
  revision's logged return (no logged submission date) is a later event, not its submission. The guard rejects a returned-before-submitted claim unless it is MASTER LOGS'
  own noted typo.
- Out of scope: "I only hold the document register for Harbour View 3105 (submittals, RFIs, inspections); I don't have
  cost, programme or manpower data." (Arabic: zevbot.dc.arabic.OUT_OF_SCOPE_AR, lane D-C.) Strong words (cost, price,
  budget, AED, invoice, manpower, headcount, Mamsha) are out of scope unless the question finds register titles; weak
  words (payment, programme, completion, handover, workers, labour) also need no register noun in the question
  ("payment certificate", "programme submittal", "completion certificate" stay register questions). Another project
  only when named in capitals ("on the Riverside project"). Arabic words on whole words ("عمال", never inside
  "أعمال"). Closest titles only when one shares a word start with the question.
- "under review", "pending" and "not yet approved" are Code UR, as the line shows (main's rule; lane D-B's "pending with
  the consultant" list counts differently: one shared definition is due after v1.0). "awaiting (a decision)" also counts
  a submission with no status yet ("Awaiting decision"), including a log-decided item reopened by a later submission mail. A count
  drops only words NO title holds ("which chiller shop drawings under review" keeps "chiller"); a discipline word that
  narrows to nothing is retried as a title word ("structural steel ... under review"); a discipline word's synonym
  tokens ("landscape" -> external works) are part of the filter, never a title word. Out of scope needs the whole
  question to find no register title ("workers on site" is out of scope although an NCR title says "workers").
- Topic lists: one summary line on top ("6 submittals: 6 Code C (revise & resubmit)."), submittals first, inspection
  requests only as a count at the end; yes/no verdicts count submittals only.
- A short reference without a type ("LAN-0009") gives the one logged item, or the matching items across types.
- Review 2: a return mail that carries a decision is never dropped on mail-only ordering; a submission mail dated after a
  revision's return is a later event. The sample rule also needs the decided log revision to be the highest revision
  below the mail in any source, and the sample logged within 2 days of the mail. Withdrawal subjects: one anchored rule
  (zevbot.dc.sync.is_withdrawal_subject). Any verdict on an unreturned item dated after today reads "Not yet: it is dated
  ... (upcoming)." A discipline word filters only beside a type / status word, or when the full words find no title.
  "submittals" = SD, MAT, MS, TEC, PRQ, SAM and RFI (never inspection requests or NCRs); "not yet approved" = Code UR.

## Topic lists (professional design)

(Examples below are invented.)

- One heading with the one icon: `🔎 *Grout inspection requests — 12 items*` (what was searched, how many matched,
  and the type when one was asked for and EVERY listed item is that type), then the split by type when more than one
  ("2 material submittals, 10 inspection requests (counted, not listed)"), the one status summary line, and how many
  name the topic only as a place.
- One block per item, a blank line between blocks: `*WIR-GEN-0042*` / the FULL title in clean capitalisation (words
  the register writes in normal case anywhere, plus common short words, are words; short capitals it never writes
  otherwise are codes and stay: UB, HDPE, MEP; units, sizes and mixed case stay as written: 50mm, 20 mm, 600x600,
  2nd, uPVC, kN/m2, pH, e.g.) / one status line (revision, date, plain words, Code letter). Titles are never cut:
  fewer items are shown instead, within one message (MAX_CHARS, less room kept for the data-age note).
- No icon on the rows (`emoji.decorate` leaves a designed list alone).
- Relevance: a title that names the searched word (whole word, plural or -ing) only after "above / on / on top of /
  upon / over / onto / under / below / beneath" ("sealer above grout") is listed after the ones about the topic,
  never dropped; "Inspection Request on grout" is about grout.
- Footer: "Showing 1–5 of 12. Reply MORE to see more (7 left)." ("of the 12 listed" when inspection requests are
  only counted) or "Send a reference for full details." MORE / المزيد pages through the same list for 30 minutes; the
  page is kept in `.sessions/dc_more.json` (the lookup server starts anew for each message), with the language and
  the yes/no form of the question. The result's `matches` are the items shown, in the order shown.
- The data-age note appears only when MASTER LOGS and / or the mail index is over 24 h old, ONE line for both: "Note:
  MASTER LOGS was last saved 40 h ago and email was last checked 30 h ago, so the newest changes may not show yet."
  The routine "Mail checked up to ..." line is no longer shown anywhere (a mail index past its 48 h limit still gets
  "Email data last updated ...; this answer uses MASTER LOGS only.").
- Titles: whole, with no trailing full stop, single spaces, no spaces inside brackets; otherwise the register's text.
- Arabic: the heading, split, footer and status lines are translated; references and titles stay as written.

