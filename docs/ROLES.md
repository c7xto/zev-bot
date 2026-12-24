# Roles, permissions and per-person profiles

Status (9 Nov 2026): built and tested offline only (stubbed `claude`, synthetic ids). Not run live.

## Where a role comes from
- Only from trusted config: `roles` (jid -> role) and `default_role`. `zevbot/roles.role_for(jid, cfg)`
  is the one resolver. A message, a tool argument or an env variable in the parent shell can never
  set or change a role.
- An unknown role name, a wrong case (`Owner`), a missing entry or a non-string value resolves to
  `default_role`, and that falls back to `viewer`. `default_role` can never be `owner` or `admin`.
- Any number of senders may hold `owner` (two owners are expected). Every owner-level ability
  (teaching rules, future memory admin and config view) applies to every `owner` and `admin` sender;
  nothing assumes a single owner.

## Permission table (code: `zevbot/roles.py`, read-only at runtime)

| Role | MCP tools | Model chat | Receives files | May teach rules |
|---|---|---|---|---|
| `owner` | all 8 | yes | yes | yes |
| `admin` (alias of owner, kept for old config) | all 8 | yes | yes | yes |
| `dc` (document controller) | company_lookup, dc_lookup, dc_timeline | yes | yes | no (suggestions) |
| `site` (storekeeper) | company_lookup, gatepass_prepare, gatepass_status, access_pass_prepare | yes | yes | no |
| `hse` (HSE reports owner) | company_lookup, report_build | yes | yes | no |
| `hse_officer` | company_lookup, closeout_build | yes | yes | no |
| `director` | company_lookup | yes | yes | no |
| `approver` (external CM, RE) | none | **never** | yes (approval-engine PDFs only) | no |
| `group_readonly` (capture group) | none | **never** | no | no |
| `viewer` (default) | none | never (no tools) | no | no |

- The 8 tool names: `company_lookup`, `dc_lookup`, `dc_timeline`, `gatepass_prepare`, `gatepass_status`,
  `access_pass_prepare` (implemented) and the reserved `report_build`, `closeout_build`
  (other helpers implement them in `zevbot/lookup_server.py`). Any other name is never allowed.
- `may_chat_with_model(role)` is the flag AND at least one tool. `allowed_tools(role)` feeds both
  the responder's `--allowedTools` (`responder.tools_for_role`) and the lookup server's tool list.
  The server lists only tools it implements and the role may use; reserved names stay "unknown
  tool" until implemented.
- DC rights (`owner`, `admin`, `dc`): the server calls the DC service with its internal role name
  `admin`, so the service's own gate still works. A `dc` sender therefore gets the same DC answers as
  an owner, including the update-mode mismatch line. Everyone else gets the unchanged fixed refusal.
- A role without permission calling `company_lookup` gets the fixed text
  "Sorry, this lookup is not available for your role."

## Responder
- Refuses before any auth check or Claude call when the role may not chat with the model:
  `Answer("role_no_model", None)`. `responder.is_silent(status)` is true for it: the caller must send
  nothing, not even the "could not answer" note (see "Not done" below).
- Timeout: `claude_timeout_s` (default 90 s), overridden per role by `profiles.role_timeout_s`,
  capped at 600 s. PAID_LATCH, auth gate, prompt on stdin and env stripping are unchanged.
- Prompt = base rules + role guidance (inside the single `<trusted>` block) + `<profile>` +
  `<preferences>` (taught rules) + the last 6 turns + the message. Tag-like text in any of these is
  neutralised, so data can never open or close a block. Company and DC guidance appear only for
  roles that have those tools. Style: short, casual WhatsApp, no AI tone, same language as the
  message, first-name greeting only when it fits.
- Reply guard, by code, after the model: banned phrases (case-insensitive) and the
  "quantity not stated / not mentioned / no quantity given / unknown quantity" family (English and
  Arabic) are removed. A sentence that starts with that phrase is dropped whole. Lines not touched
  stay exactly as written. Then masking and capping run as before. A reply left empty is `empty_reply`.

## Profiles and rules (`zevbot/profiles.py`)
- Storage folder `profiles.paths.profiles` (fallback `paths.profiles`). It must be outside the repo:
  a path inside it is refused and the file layer is disabled (no reads, no writes). The same rule
  applies to `profiles.paths.banned`.
- One folder per sender, named by the keyed-hash sender key (HMAC of the verified JID with
  `.sessions/.idkey`, the same value as `ZEVBOT_SENDER_KEY`), never the number:
  - `profile.json`: `{"format_notes": "...", "prompt_file": "prompt.txt"}` (written by an owner);
  - `prompt.txt`: an owner's notes on serving this person (must stay inside the sender's folder);
  - `rules.json`: `{"rules": [{"date": "YYYY-MM-DD", "phrase": "..."}]}` (at most 50, 300 chars each).
- `_pending_suggestions.json` in the profiles folder: corrections from people who may not teach.
  It is for owner review only and never goes into a prompt.
- First name and language come from config `people`.
- A profile is read only for its own sender key. A key that is not 32 lowercase hex characters is
  refused, so path traversal is not possible.
- Teaching: a message that reads like "from now on ...", "going forward", "always/never ..." or the
  common Arabic forms calls `learn_rule(sender_key, text, role=role)`:
  - `owner` / `admin`: `rule_recorded` in that sender's own rules file;
  - any other role: `suggestion_recorded`, not a rule;
  - any rule mentioning roles, admin/owner, tools, recipients, sending to or forwarding, groups,
    approvals, signing, stamps, deletion, scheduling, config, gates, `SEND_ENABLED`, `DRY_RUN` or
    `STOP_BOT`: `rejected_protected` for everyone (those belong to config and code).
- Banned phrases: plain text file, one phrase per line, `#` for comments.

## Hooks (`zevbot/hooks.py`)
`intercept(event, role, cfg) -> dict | None`, `register_interceptor(fn)` (also a decorator),
`unregister_interceptor`, `clear_interceptors`, `event_from_decision(decision)`.
- `event`: `{sender_jid, message_id, text, ts_epoch, media_type}`.
- Return value: None means not handled. Otherwise
  `{"handled": True, "status": str, "replies": [{"to": jid, "text": str}]}`. A reply without `to`
  goes to the verified sender.
- The first interceptor that returns a dict wins. An exception or a non-dict result fails closed:
  `interceptor_error`, no replies, never passed to the model.
- Every reply is a request that the pilot must still pass through the outbox gates. The default
  registry is empty.

Intended pilot order (in `zevbot/pilot.py`, owned by another helper):
1. `role = roles.role_for(d.sender_jid, cfg)`.
2. `res = hooks.intercept(hooks.event_from_decision(d), role, cfg)`.
3. If `res` is a dict, queue its replies through the outbox.
4. Else, if `roles.may_chat_with_model(role)`, call `responder.answer`.
5. Else stay silent and log the role.
6. Never send the unavailable note when `responder.is_silent(ans.status)`.

## Config keys (placeholders in `config.example.json`)
- `roles`: `{"<jid>": "<role>"}`. A group jid may map to `group_readonly`.
- `people`: `{"<jid>": {"first_name": "...", "language": "..."}}`.
- `profiles`: `{"paths": {"profiles": "../zevbot-state/profiles", "banned": "../zevbot-state/banned_phrases.txt"}, "role_timeout_s": {"site": 120}}`.

## Not done / follow-ups for other owners
- Done on `integration`: ingest and the pilot both use `may_chat_with_model`; an allowlisted sender
  whose role may not chat (viewer, approver) goes to the interceptor only and is otherwise silent.
- The DC service's refusal text still says "admins only".
- File sending and per-recipient file rules (`may_receive_files`) are the media helper's work.
- Owner tooling to review or accept pending suggestions, or to edit or remove rules, is not built.
