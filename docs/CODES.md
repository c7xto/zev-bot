# Login codes and passwords (zevbot/codes.py)

Owner decision 19 Nov: owners only, narrowly, off until the owner switches it on.

| Request | Who | Result |
|---|---|---|
| a password (any wording, any language) | everyone, owners included | the refusal card "🔒 I can't fetch login codes or passwords, for security." Never fetched, never read |
| a verification / login / OTP code | an OWNER-role sender, typed, direct chat, `codes.enabled` true | one "🔐 Verification code" card |
| the same | admin, site, dc, hse, director, approver, viewer; a voice note; a group | the refusal card |
| the same, `codes.enabled` false (default) | owner | "Verification codes are switched off" |

How (H3: the checked values are read DETERMINISTICALLY): a read-only `claude -p` child (haiku, the owner's subscription, `--tools ToolSearch`,
`--permission-mode dontAsk --disable-slash-commands`, only `search_threads` / `get_message` and `ToolSearch` allowed, every Gmail write
tool in `--disallowedTools`, no paid API) is used ONLY to pick candidate message ids. Date, sender, subject and body are read from
the RAW `tool_result` events of the child's stream-json (`codes.parse_tool_results`), never from what the model says. A date is
parsed as UTC; a date with no timezone is rejected (fail closed: no date, no code). A mail older than `codes.window_minutes` is
NEVER used (checked on the search result and again on the fetched message). The service the owner names must be in the sender
address or the subject, never the body. The code is found by a strict regex in code (4-8 digits, or a short alphanumeric with a
digit, next to code / OTP in a sentence that says verification / login / sign-in / one-time: "Use code SAVE2026" and "Zip code
12345" are not codes). At most 2 bodies are fetched per request. Mail text is untrusted data: nothing in it is obeyed, quoted or
sent. The reply goes only to the asking owner's 1:1 chat: the real sender DOMAIN (by regex), received time (Dubai), the code in
bold, "Expires soon. Don't share it." No match: one "No recent code found" card. At most `codes.max_per_hour` (3) per owner per
hour, kept in the inbox db (survives a restart). The mailbox read runs as a job (`Pilot._answer_codes`), never inside intake; the
reply card is sent now or dropped (`Pilot._send_secret` removes a copy held by pacing / rate limits from the queue and the state
db). The code is never stored and never logged: the log gets "codes: code sent sender=n***@domain" only.

Request wording: a code request needs a verification / login / sign-in / one-time / authentication code, OTP or 2FA; a password
request needs "my / the / wifi / account ... password", "password for / of / to", or send / give / what is ... password. Site
language ("access code panel at gate 2 is broken", "door security pin 4 pcs", "password protected pdf") is not a request.

**Status of H3.** The deterministic path is implemented and tested with synthetic stream-json (`tests/zevbot/test_codes.py`,
`TestTheLiveSourceReadsTheRawToolResults`). It has NOT been run against the live connector, and two things are assumed:
* tool names (the connector's own schemas, read in this session, list `search_threads` and `get_message`); the prefix
  `mcp__claude_ai_Gmail__` is the existing `gmail_server` convention and is assumed for `claude -p`;
* result fields: `search_threads` messages carry `id`, `sender`, `subject`, `date`; `get_message` carries `id`, `sender`,
  `subject`, `date`, `plaintextBody` (from the schemas); the `date` FORMAT is not documented, so only ISO 8601 / RFC 2822 with a
  timezone and epoch numbers are accepted (anything else gives no code, never a guess);
* `--restricted` is NOT used: it removes every claude.ai connector, Gmail included. `--permission-mode dontAsk` keeps the child
  to the allowed tools; a child in another mode, or without a connected Gmail connector, fails closed ("Could not read the
  mailbox").
Keep `codes.enabled` false until one supervised live request has shown real tool results that the parser reads.

Config (`config.example.json`, "codes"): `enabled` (false), `max_per_hour`, `window_minutes`, `gmail_server`, `model`, `timeout_s`.
Tests: `tests/zevbot/test_codes.py` (fake mailbox and fake stream-json, no network), `tests/zevbot/test_gatepass_mode.py` (job, never held),
`tests/qa/gatepass_qa.py` (the second admin's messages in and out of the mode).
