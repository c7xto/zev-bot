# Claude-first agent (step 1: shadow mode, step 2: action tools with gates)

Today the bot is code-first: dozens of fixed handlers (`zevbot/pilot.py`) run in order before Claude sees a message. The
target is the reverse: **Claude understands and decides, the code supplies safe tools.** Step 1 only observes.

## What runs

For every accepted **text** message from an `owner` / `admin` role, **after** the normal path has answered it, a background
thread runs one agent turn (`zevbot/agent.py`): `claude -p` (sonnet, owner's subscription, the responder's isolation and
auth checks, never retried) with the MCP server `zevbot/lookup_server.py` in *agent mode* (`ZEVBOT_AGENT=1`, trusted env
only). It gets: the message, the quoted card, the bot's last cards to that chat, the open numbered picks (topic picks, file
picks), the role, the chat memory and the last turns. It answers with one **Decision**: intent, the tool calls it made
(the stream is the ground truth), the refs / revs / kinds it targets and a reply draft.

Nothing is sent, nothing is queued in the outbox, the normal path is neither delayed nor changed, and every failure is
swallowed (`Pilot.run_job` takes a snapshot of the job's text first, because the job store blanks it when the job finishes).
One turn at a time (a busy turn skips), `agent.max_per_hour` (default 15) and `agent.min_gap_s` bound the usage, and a claude_error / exit_nonzero / timeout pauses the agent for `agent.backoff_min` (30) minutes. The kill switch stops it too, and handlers outside the agent's scope (halted, drop, silent, sign, codes, noise ...) are never observed. In agent mode the DC service is isolated (`agent_tools.isolate`): topic memory and MORE pages in memory, no brain store, no discrepancy log; only the shared workbook parse cache is kept. The project words in the prompt come from `agent.project_facts`. A paid-auth sign
latches `PAID_LATCH` exactly like the responder.

## Tools (zevbot/agent_tools.py)

| tool | kind | what |
|---|---|---|
| `dc_lookup`, `dc_timeline` | read | the existing Document Control tools |
| `submittal_search(text, type, disc, code, status, recent)` | read | MASTER LOGS + Gmail index; soft words only rank, filters decide; newest activity first |
| `list_from_card(quoted)` | read | the items of the card the user replied to, enriched, `recent_first` / `oldest_first` |
| `file_availability(ref, rev, kind)` | read | cached copies per revision (never sends, never fetches) |
| `vault_search(query, k)` | read | notes from the knowledge vault, only when `brain.vault.claude` is on (docs/BRAIN_VAULT.md) |
| `send_file`, `page_count`, `watch`, `gatepass_request` | action | **would call**: recorded, nothing runs (step 2) |

Agent mode lists these for DC roles only and hides `company_lookup` and the real gate pass tools. The live responder never
sees them (they are not in `zevbot/roles.py`, and the server lists them only with `ZEVBOT_AGENT=1`).

## Guard

Facts in a reply may only come from tool results (`check_reply`, the idea of `zevbot/dc/guard.py` applied to the model's own
draft): a reference, revision, date, page count or decision word that no tool result or user block backs, and a planned
action worded as done, are recorded as `ref_unbacked`, `rev_unbacked`, `date_unbacked`, `pages_unbacked`,
`decision_unbacked`, `claimed_done`.

## Files (all outside Git, in `../zevbot-state/agent/`)

* `shadow.jsonl`: **metadata only**: message-id hash, the handler that answered today (the pilot's own outcome tag), the
  agent's intent, tool names, ref keys, kind, agree / disagree / na, guard rules, latency. No message text, no reply text,
  no number, no name.
* `private/replies.jsonl`: the message, the quoted card, the agent's draft and today's reply for local review, **7-day
  TTL** (pruned on every write and by `review`). Never read by the panel, never in Git.

`shadow.jsonl` rotates past `agent.log_max_bytes` (5 MB) to `shadow.jsonl.1`; the private cache is pruned at start and on every write.

The folder is only written from a real checkout (a git worktree writes nothing) or when `agent.dir` names one.

## Use

```
"agent": {"shadow": true}                    # config.local.json; default false
python -m zevbot.agent report [--days N]      # counts and categories only
python -m zevbot.agent review [--limit N]     # local terminal: the private cache of recent disagreements
python -m bench.agent_bench                  # validate the 24 synthetic cases against the fixture (no model)
python -m bench.agent_bench --live           # run them on the subscription (one call per case, spaced)
python -m unittest tests.zevbot.test_agent tests.zevbot.test_agent_shadow
```

Agreement: the handler's tag maps to the agent families that count as the same decision (`HANDLER_FAMILIES`); handlers
outside the agent's scope (sign, codes, noise, voice) are `na`. A `file_request` whose reply said "not found" while the agent
found targets is a disagreement.

## Step 2: action tools with gates (zevbot/agent_actions.py)

`agent.actions`: `off` (default) | `shadow` | `live`.

| mode | what happens |
|---|---|
| `off` | step 1 exactly as above: the action tools are recorded as `would_call` while `agent.shadow` is on |
| `shadow` (needs `agent.shadow: true`) | as above, and every plan also goes through the gates; the verdict and `action_match` (did the plan match what the fixed rules did) go in `shadow.jsonl`. Nothing is executed |
| `live` | for the senders in `agent.actions_roles` (default `owner`, `admin`) the agent reads the message BEFORE the file / page / mail handlers; its plan is executed behind the gates. Whatever it does not act on, and every gate that says no, falls through to the fixed rules unchanged |

The agent's tool server (a child of `claude -p`) cannot send anything: an action tool validates its reference and returns
`would_call`. The stream of tool calls is the plan; the pilot executes it after the turn **through the fixed rules' own code**:

| tool | executes | gates beyond the common ones |
|---|---|---|
| `send_file` | `Pilot._serve_transmittal` (index-first lookup, cache, on-demand fetch, house caption, outbox) | owner / admin only (a listed `dc` gets the fixed refusal card, once per 10 min); the revision must be in MASTER LOGS; the cache must be on |
| `page_count` | the same path with a `PageAsk` (counted locally, one card, never a file) | as `send_file` |
| `watch` | `FileWatcher._register` (watch store, one card) | as `send_file`; the watcher must be on |
| `gatepass_request` | **nothing**: a hand-off. The message continues into the existing gate pass flow (draft first, `YES N` to the CM). The agent never drafts, sends or approves a pass | any plan that contains it is a hand-off |

Common gates (a message that fails one is simply the fixed rules' message; nothing is dropped):

* **role**: in `agent.actions_roles` and with Document Control rights; the file privilege is the fixed rules' own (`FR.is_privileged`), so an admin is never denied.
* **owned words**: an open gate pass request / ask / pending approval, media, a bare yes, text with gate pass words or that the fixed router sends to the gate pass / approvals flow, and plain chat (greeting, thanks, meta question): the agent is not asked, and a plan for text with gate pass words is never executed (hand-off). A `YES` with a digit (`YES 3`) is an approval's and never answers a Send card; a swipe-reply YES to our own card is taken by the agent even while a gate pass or approval waits (never forwarded to those flows).
* **no on-demand fan-out**: an agent send never starts the on-demand lookup (`on_demand=False`): a copy that is not cached is one "not available yet" card (the background fetch is queued as before), so the files counted for the confirmation are the only files that can go out.
* **exact first**: a strict complete command (`cover page of MAT-LAN-0016`) stays with the fixed rules, instantly (`agent.actions_exact_first`, default true).
* **pace** (shared with the shadow turns): one turn at a time, `agent.max_per_hour` (15), `agent.min_gap_s`, the back-off after a Claude error, the kill switch (checked before the turn and again before executing).
* **sender cap**: `agent.actions_per_sender_hour` (12) agent actions per sender.
* **targets**: every item in MASTER LOGS, the revision too, backed by a tool result or the user's own words; at most 3 items.
* **one message per event**: one PDF with its caption, or one card. The agent's own reply is never sent beside an action. More than one item, or one item that is more than one file, first gets one `Send these N? Reply YES` card (`Send these 2 files?` for one item); only a YES that answers THAT card (swipe-reply, or the bot's last message under five minutes old) sends, once; it expires after `agent.actions_confirm_s` (600). The YES never runs the agent.
* **outbox**: every message and file goes through the outbox (kill switch, rate limits, per-recipient limit, pacing, caps), so it is ban-safe like every other reply.

A live turn waits for Claude (p50 about 15 s in the shadow data), bounded by `agent.actions_timeout_s` (30). A turn that ends without an action costs that wait before the fixed rules answer: keep `actions_roles` small and `actions_exact_first` on. Cheap deterministic checks skip the agent entirely (no wait): gate pass words, an approval attempt, a greeting / thanks / meta question, a strict complete command, a bare yes.

With `actions: off` two small things still differ from step 1: shadow rows carry `mode: "off"`, and an action call whose `ref` does not parse returns `bad_ref` (nothing planned) instead of `would_call`.

`shadow.jsonl` rows gain `mode`, `gate`, `executed`, `outcome`, `plan` (tool, kind, files), `plan_verdict` / `plan_reason`, `action_match` (`match`, `family_match`, `refs_differ`, `family_differ`, `agent_no_action`, `agent_extra`, `both_none`, `executed`, `na`) and `t_agent_s` / `t_act_s`. Still metadata only. `python -m zevbot.agent report` counts them; `action_match` is the evidence for the step-3 cutover.

```
"agent": {"shadow": true, "actions": "shadow"}                       # first: plans through the gates, nothing runs
"agent": {"shadow": true, "actions": "live", "actions_roles": ["admin"]}   # then: live for the admin(s) only
python -m bench.agent_bench --live --actions-prompt --ids act_one_item_only,act_bare_yes_no_action
python -m unittest tests.zevbot.test_agent_actions tests.qa.test_agent_live
```
