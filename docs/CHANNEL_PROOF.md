# Channel proof (synthetic only, nothing sent to WhatsApp)

Date: 9 Nov 2026. Claude Code 2.1.319, Windows 11, Python 3.14.

## What the official docs say
Sources: code.claude.com/docs/en/channels and /channels-reference (read 9 Nov 2026).

- A channel is an MCP stdio server that Claude Code spawns. It must declare
  `capabilities.experimental["claude/channel"] = {}` and push events with the JSON-RPC
  notification `notifications/claude/channel`, params `{content: string, meta: {k: string}}`.
  Meta keys must be identifiers (letters, digits, underscore); other keys are silently dropped.
  Events arrive in Claude's context as `<channel source="<server>" k="v">content</channel>`.
- Two-way channels add `capabilities.tools = {}` and a normal MCP reply tool. The server
  `instructions` string tells Claude how to reply.
- Claude Code does not acknowledge notifications. If the session did not register the server as a
  channel (or org policy blocks it), events are dropped silently.
- Permission relay (`claude/channel/permission`) is optional; it lets channel senders approve tool
  use. Not declared here.
- Sender gating is the server's job: check the sender id (not the room) against an allowlist before
  emitting. An ungated channel is a prompt-injection path.
- Auth: needs Anthropic auth via claude.ai login or a Console API key; not Bedrock/Vertex/Foundry.
  Pro/Max/Ultra users without an organisation skip the org checks (`channelsEnabled`,
  `allowedChannelPlugins` only apply to Team/Enterprise/managed Console orgs).
- Research preview: `--channels` accepts only allowlisted plugins (claude-plugins-official). A
  custom server needs `--dangerously-load-development-channels server:<name>` (or
  `plugin:<name>@<marketplace>`). Neither flag appears in `claude --help`.
- The development flag shows a full-screen warning dialog ("I am using this for local development"
  / "Exit") that a person must answer. It only works in an interactive session: with `-p` or the
  Agent SDK the flag is ignored and the channel does not register.
- A server negotiating MCP protocol revision 2026-07-28 is not registered as a channel on the v2
  client; this server answers 2025-06-18.

## Real flags of the installed client used for isolation
From `claude --help` (2.1.319): `--mcp-config`, `--strict-mcp-config`, `--tools ""`,
`--allowedTools`, `--permission-mode dontAsk`, `--restricted`, `--disable-slash-commands`,
`--no-session-persistence` (print only), `--debug-file`.

## What was built
- `channel/server.py`: stdlib-only MCP stdio server named `zevbot`. Declares `claude/channel` +
  tools. Inbound: `POST http://127.0.0.1:<port>/inbound` with JSON `{sender_id, text}` and header
  `X-Channel-Token` (random per run, only the runner knows it). Wrong token: 401. Sender not in
  `channel/channel_config.json` `allowed_senders` (synthetic `+000-FAKE-000x` ids): dropped, 403,
  logged to `out/events.jsonl`, nothing reaches Claude. Accepted events carry
  `meta = {chat_id, sender_id, message_id}`; text capped at 2000 chars.
- Tools (exactly two): `company_lookup(company, topic)` reads only
  `fixtures/synthetic/company_facts.md` and returns `found` / `partial` (fact found, requested
  detail missing) / `not_found`, with evidence lines and `source` like
  `fixtures/synthetic/company_facts.md#L3`. `reply(chat_id, text)` accepts only chat ids the
  channel issued and appends to `out/replies.jsonl` with `sent_to_whatsapp: false`. Every tool
  call is logged to `out/tool_calls.jsonl`.
- `channel/run_demo.py`: removes `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
  `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK/VERTEX/FOUNDRY` from the child environment only,
  records `claude auth status` fields (loggedIn, authMethod, apiProvider, subscriptionType), refuses
  to run unless `authMethod=claude.ai` and `apiProvider=firstParty`, writes a per-run
  `out/mcp-config.json` (deleted after the run), and then:
  - live (default): opens interactive Claude Code in its own console window with the dev flag,
    waits for the server to connect, posts one non-allowlisted message (expect 403) and the
    question, waits for the reply in `out/replies.jsonl`, stops Claude, writes
    `out/demo_summary_live.json`.
  - `--smoke`: same isolation in `-p` mode with the question as the prompt. Proves auth + tool
    path only, not channel delivery.

## Runs
### Smoke (print mode), 9 Nov 2026: PASSED (tool path only)
Command: `python channel/run_demo.py --smoke` (39.4 s for the claude call, 40.5 s total).
- Child env: `ANTHROPIC_BASE_URL` was set in the parent shell and was removed for the child.
- Auth fields: loggedIn=true, authMethod=claude.ai, apiProvider=firstParty, subscriptionType=max.
  Stream init: `apiKeySource: "none"`, model claude-sonnet-5-5.
- Isolation seen in the init event: tools = only `mcp__zevbot__company_lookup`,
  `mcp__zevbot__reply`; mcp_servers = only `zevbot` (connected); slash_commands = none; plugins =
  only four Claude Code built-ins (agents-md, telemetry, privacy, plugin-authoring), none of the
  user's installed plugins; permissionMode dontAsk.
- Run 1 asked about the trade licence. Claude called `company_lookup(company="Example Builders",
  topic="trade licence expiry")` once and answered: licence LIC-000000 found (source
  `fixtures/synthetic/company_facts.md#L3`), no expiry date in the file, status partial, no guess.
- Run 2 (current demo question, insurance policy): one `company_lookup` call, status found,
  "valid until 1 January 2030", source `fixtures/synthetic/company_facts.md#L5`, 10.6 s. Claude made
  no `reply` tool call because the smoke run has no chat_id, so it answered in text.
- The result reported `total_cost_usd` 0.018: that is Claude Code's notional estimate; billing was
  indicated to be the subscription (apiKeySource none, no API key in the environment).
- Debug log confirms the dev flag did nothing in `-p`: `nonInteractive=true`, no channel
  registration line.

### Live channel run: NOT RUN (blocked on a person)
The dev-channel warning dialog needs a person to choose "I am using this for local development"
in the Claude window, and the dev flag is ignored outside interactive mode. Per the brief this was
not worked around (no key-press injection, no SDK). To run it:

    python channel/run_demo.py

Then, in the console window that opens, choose "I am using this for local development" (and
trust the folder if Claude asks). The runner does the rest and prints the summary.

## Fixture note (decided)
The demo question now asks about the insurance policy, whose date is stated in the fixture. The
trade licence is kept without a date on purpose: tests/channel/test_channel.py:150 covers the
"partial / missing detail" path. `fixtures/synthetic/company_facts.md` has the trade licence number but NO expiry date. The expiry
(2027-01-15) is only in `fixtures/synthetic/expiry_register.csv`, which this tool is not allowed
to read. So the correct answer to the demo question is "licence LIC-000000, expiry not stated in
the source", which is what Claude gave. To get a date in the reply, either add the expiry to
company_facts.md or widen the tool to read expiry_register.csv.

## Not proven yet
- Channel event delivery into a live session and the reply tool being called by Claude.
- Whether a workspace-trust dialog also appears for this folder in interactive mode.
- Whether `--restricted` keeps the user's global CLAUDE.md memory out of context (not checked).
  The four built-in plugins stayed loaded with these flags.
- One full-suite run showed 1 transient test error that did not recur in 5 reruns (cause unknown).
