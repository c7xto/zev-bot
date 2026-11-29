# Gmail index import

`scripts/gmail_import.py` indexes a whole mailbox (no subject or ref filter) into the SQLite file that
`zevbot/dc/gmail.py` reads. Metadata only: no bodies, no attachments.

## Input

A folder of `page_NN.json` files, each a JSON list of
`{id, thread_id, date, subject, from, to[], cc[], labels[], snippet}`. `date` is ISO-8601 or RFC-2822.
Optional `--statuses FILE`: `{"<message_id>": {"<REF-KEY>": {"rev": "NN", "status": "C"}}}` (codes only;
the only source of status values).

## Usage

```
python scripts/gmail_import.py PAGES_DIR [--statuses FILE] [--out FILE]
    [--consultant-domain D ...] [--company-domain D ...] [--config config.local.json]
```

- `--out` defaults to `../zevbot-state/gmail_index.sqlite` (outside Git). Never point it into the old project.
- Consultant and company domains drive `direction`. Pass them with the options, or they are read from the
  `gmail` key (`consultant_domains`, `company_domains`) of `--config` (default `config.local.json`).
  With no domains every mail is `other`.
- Re-running upserts by `message_id` (idempotent). A status already stored is kept when a later run has none.
- Without domains in options or config, the domains an existing index already uses are taken from it (so a
  re-import keeps the same directions).
- After the upsert it runs `zevbot.dc.indexdb.migrate` (indexes, `gmail_refs`, `gmail_fts`; see docs/DC_DATA.md).
- Prints one JSON line of counts only: `indexed`, `skipped`, `bad_date`, `drafts`, `no_id`, `duplicates`,
  `bad_files`, `with_refs`, `flagged`, `newest_date`, `total_in_index`. Never subjects, senders or snippets.

## What is stored (table `gmail`, same schema as the old importer)

`message_id, thread_id, date` (ISO with offset), `subject` (<=300), `from_addr` (display name only),
`from_domain, to_domain` (first `To` domain), `refs` (JSON list of keys), `rev`, `status` (JSON of codes),
`direction`, `snippet` (<=160), `imported_at`. Also created: `docs`, `sources`, `discrepancies`,
`sync_cursor` (`gmail_last_sync`, `gmail_newest_date`) and `docs_fts` when FTS5 exists.

Rules: refs and revs come from the subject via `zevbot.dc.refs.parse_refs`; mail without a ref is stored with
`refs = []`; drafts, records without id and records with a missing or unparsable date are skipped and counted;
duplicate ids keep the first. Direction as the old importer: consultant sender = `withdrawal` /
`return` (submittal-type ref) / `consultant_other`; company to consultant, not a RE/FW reply = `submission`;
otherwise `other`. Mail whose subject or snippet reads like an instruction is counted as `flagged`; the
reader ignores it.

## Difference from the old importer

`from_addr` holds the sender display name only (the old tool stored the full From header with the address).
The reader does not use it. Input is a list of records with `labels`/`thread_id` (old: connector `messages`
with `labelIds`/`threadId`; both spellings and a `{"messages": [...]}` wrapper are accepted). Dates are
normalised to ISO with offset. Old importer skipped mail without a ref; this one indexes everything.
