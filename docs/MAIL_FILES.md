# Email attachments on WhatsApp

An owner or admin asks for the attachment of any indexed email and the bot sends it (`zevbot/mailfiles.py`, the pilot's
`_answer_mail_files`). Off unless `mail_files.enabled` is exactly `true` (see `config.example.json`).

```
send the KESTREL letter attachment from 12 Nov        the BOQ excel the second admin emailed last week
attachments of the email about geotextile           send the attachment of RFI-STR-0012 reply
```

## Flow

1. **Find it in the LOCAL index first** (`paths.gmail_index`, table `gmail`): subject words, the sender (display name
   when the index has one, the domain, the `mail_files.senders` aliases such as `{"Sami": ["example.com"]}`), date
   words (12 Nov, 2026-11-12, 12/11, yesterday, last week, this month, 5 days ago, monday, Arabic equivalents), a
   submittal / RFI reference (the message's refs or its subject), the word "reply", a file type word (excel, pdf,
   word, dwg, image, zip) and attachment file name words learned from messages fetched before. The file index
   (`zevbot/fileindex.py`), when it exists, adds the attachment names of every mail it has listed. The mail index itself holds
   no attachment names and, today, no sender display names: say the sender by its domain word (KESTREL) or add an alias.
2. **One clear match** (the only one, "latest", or the only one that shows every extra word with a clear lead) is
   fetched and sent. **Several** are a numbered house-style pick, one per line: bold subject, sender, date, the
   attachment names when known. **None** is a "not found" card: what was searched, the index date, one hint. Dates
   that only fit after widening by three days are never sent unasked: they come as a pick.
3. **Fetch only that message**: when the file index holds a checked local copy of every attachment, those are sent with no
   Gmail call. Otherwise a `claude -p` child with ONLY `get_thread` and `download_gmail_attachment`, pinned to
   `mail_files.model` / `transmittals.model` (haiku), API-key variables stripped, a paid API refused, the exact message
   id (no search). Gated like the cover sheet fetch: `transmittals.gmail_fetch` must be true (the 07:00-19:00 window
   belongs to the background sync, not to on-demand fetches). A styled progress card, at most one "still looking" card
   (after 60 s), then the result. `mail_files.timeout_s` (default 90) bounds the child.
4. **Allowed**: pdf xlsx xlsm xls docx doc dwg jpg jpeg png zip, within the outbox request class's size limit, bytes
   that look like their extension. Anything else is skipped and named in one card.
5. **Cache**: `<mail_files.dir>/<message id>/f01.<ext>` plus `index.sqlite` (names, sizes, sha256), keyed by message id
   + attachment name, outside Git. A repeat request is instant, with no progress card. A message with no usable
   attachment is remembered for six hours; entries older than 60 days are pruned.
6. **Send**: copy into the sender's outbox folder, class `request`, origin `files` (the F9 path): pacing and the daily
   cap apply; several attachments go out in order, each with a caption card (file name, subject, sender, date).
   `mail_files.max_files` (default 6) caps one request; asking again for the same message continues with the rest
   (the count served is remembered per chat, message and file type for 24 hours). A fetch that did not bring every
   listed attachment is `partial`: served, named as unreadable, and fetched again next time.

Never sent, stored or logged: the mail body or snippet. Logs hold counts and class names only.

## Routing (the pilot runs the handlers in this order)

1. A pending numbered reply: the NEWEST live list owns a bare number (topic list, "not found" options, F9 file list,
   email list); a swipe-reply answers the list it quotes. Every new list ends the others' plain-number window.
2. **Transmittal / cover sheet** (`_answer_transmittals`) runs first and keeps its priority. `MF.parse` also refuses
   what it would take: a cover / transmittal / commented / fresh / full submittal word together with a submittal
   reference, or such a word with no mail word at all.
3. **Email attachment** (`_answer_mail_files`): needs a mail cue (the word *attachment*, or *email / mailed / gmail*
   together with a file word) and no question, no "send ... to <somebody>", no mail administration (delete, draft,
   reply to ...). A reference alone ("attachment of RFI-STR-0012") is ours.
4. **F9 server file request** (`_answer_file_requests`): everything without a mail cue ("send me the planting plan
   file", "send the MASTER LOGS").
5. Anything else: the chat model, as before.

Roles: owner and admin only; any other role gets one refusal card for a clear request.

## First live run (not done yet)

Only the fake fetcher and a faked `claude -p` stream have been run. Before relying on it: set `mail_files.enabled`
and `transmittals.gmail_fetch`, ask for one known email with one PDF and one with an Excel file, and check that the
child returns the blobs for non-PDF types (the connector's blob file name and extension are assumed to follow the
attachment's own), that nothing is left under `<projects>/*/*/tool-results`, and `claude auth status` is the
subscription login.
