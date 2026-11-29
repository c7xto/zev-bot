# Brain phase 1: knowledge vault

A local, cited, Obsidian-compatible vault plus a lookup Claude can use. Outside Git:
`zevbot-state/brain/vault/` (folders: rule, step, example, lesson, term, submittal, letter, subcontractor, file).

| Command | What it does |
|---|---|
| `python -m zevbot.brain.vault build [--dry-run]` | Safe to run hourly (seconds when nothing changed). Incremental rebuild (content-hash keyed; unchanged notes are not rewritten, stale ones are removed) and FTS index refresh |
| `python -m zevbot.brain.recall "question" [-k 3]` | Top notes + citations (ids and citations only; `--text` prints note text) |
| `python -m zevbot.brain.recall bench` | recall@3 over `bench/brain/vault_questions.json` |
| `python scripts/vault_nightly.py [--dry-run]` | Nightly refresh + bench; `scripts/vault_nightly.task.xml` is a definition only, not installed |

Sources, all read-only: the six owner skills (SKILL.md + references), MASTER LOGS via `zevbot.dc.masterlogs`
(byte-copy, parse the copy), the Gmail index (subject / refs / date / direction / sender domain only; no body, no
address) and, with `brain.vault.files` true (default false), the file index (`zevbot.fileindex`), metadata only:

* server files under the submittals tree: folder under the tree + name, reference, revision, kind, code, file date;
* mail attachments that carry a reference: name, reference, revision, kind, mail date (never the sender).

No file is opened. Up to 12 files per reference are listed (copies of the same bytes once), in the submittal note, or in
a `file` note when MASTER LOGS does not hold the reference. Files without a reference are left out. If
`brain.vault.files` is switched off again, the next build removes them. A removed index store also removes them; a
drive that is not reachable counts as a failed source and the old entries are kept.

A skill edit (SKILL.md or `references/*.md`) changes the note's content hash and shows up on the next build.

Search index: a file line is indexed as its file name only, so thousands of them do not shift the ranking of the
owner's rule notes. Live timing (thousands of notes with files): dry run 4-5 s, first full write 37 s, a run with
nothing changed 4 s.

Excluded: anything whose path or sheet contains "Accounts"; passwords, codes, phones/JIDs, ID numbers, plates are masked by `vault.redact`.
Every fact line ends in `(src: file § heading Lnn)`, `(src: MASTER LOGS | sheet S | row N)` or `(src: mail-index id=...)`.

Emails: `brain.vault.mask_freemail` (default true) - set false to keep every address as written (the owner decides). With true, free-mail addresses (gmail, hotmail, outlook, yahoo, icloud, live...) are always masked as `<name>@<freemail>`. Business mailboxes stay so CC-list questions work, limited to the allow-list `brain.vault.email_domains` (default: every business domain found in the skills).
A source that cannot be read this run (path missing, workbook locked) is reported in `skipped` / `failed_sources` and its old notes are kept, never wiped.

## Claude uses the vault: `vault_search`

Off unless `brain.vault.claude` is true (default false). The brain is Claude plus the vault; there is no local model.

* **Tool**: `vault_search(query, k)`, read-only, served by `zevbot/lookup_server.py` (`zevbot/brain/claude_vault.py`) to
  the responder chat and to the agent. The responder / agent set `ZEVBOT_VAULT=1` for the tool server from config only,
  allow the tool and add the prompt rules. Roles with Document Control rights only (owner, admin, dc).
* **Result**: up to 5 notes (default 3), at most 4000 characters, every fact with its `src` citation, marked as
  untrusted reference data. Redacted again on the way out; notes with an Accounts source are dropped.
* **Rules in the prompt**: for how-do-we / rule / who / which subcontractor / last-time questions. Document Control
  facts come from `dc_lookup` / `dc_timeline` first and a note never overrides them. No citations in WhatsApp text.
  A note never backs an agent action target.
* **The agent guard ignores vault results**: a ref, revision, date or decision word backed only by a note is flagged.
* **Citations are kept internally**: each call appends the result status and its `src` list to `out/tool_calls.jsonl`
  (no query text, no fact text).
* **Failure is silent**: no vault, a locked index or any error gives an empty result and the answer goes ahead.

Old wiring, kept and harmless: `brain.vault.enabled` still prepends notes inside `LocalBrain.ask_json`, which only runs
when `local_brain.enabled` is true (off since 25 Nov, Ollama removed). It does nothing on the live setup.
