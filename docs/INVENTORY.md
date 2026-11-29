# Old project inventory (old zevbot project, read-only reference)

Source: the old PROJECT_OVERVIEW.md (9 Nov 2026) plus file headers. Old test counts (350 tests, 69 go-live
checks) are NOT evidence for this repo; nothing from the old project has been re-run here.

## bot/
| module | purpose | decision | note |
|---|---|---|---|
| llm.py | API-based Claude link for memory | drop | No API key, no paid fallback |
| router.py | keyword intent classifier | adapt (demote) | Claude decides intent; tools remain |
| pipeline.py | reply() orchestration | adapt | Becomes the tool-call surface behind the channel |
| memory.py | encrypted per-person memory | adapt | Claude-driven extraction replaces rules; keep isolation and opt-out |
| outbox.py | single send path, gates, dedupe, rate limit | adapt | All replies must go through the controlled outbox |
| security.py | injection detection, PII masking | reuse | |
| reply_guard.py | deterministic final reply check | reuse | |
| phone.py | E.164 normalisation | reuse | |
| style.py | house reply style | adapt | Also instruct Claude; keep as post-check |
| answers.py, kb.py, knowledge.py | KB-backed answers and index | adapt | Expose as read-only tools |
| expiry.py | expiry alerts | adapt | Tool |
| registry.py | driver/vehicle lookup | adapt | Tool, admin only |
| submittals.py, logs_lookup.py, mail_lookup.py, topic.py, cutoff.py, xlsx_reader.py | MASTER LOGS / Gmail answers | adapt | Tools; unverified with real data |
| config.py, config.json | allowlist, roles, paths | adapt | See config.example.json |
| cache.py | small-talk shortcut, answer cache | drop | Claude handles small talk; revisit caching later |
| batching.py | 60 s album batching | adapt | |
| logger.py | masked JSONL request log | reuse | |
| cli.py | local test CLI | adapt | |
| generators/ | gate pass PDF | adapt | Needs private assets, kept out of repo |
| banned.json | banned phrases | reuse | |

## whatsapp_link/
| module | purpose | decision | note |
|---|---|---|---|
| outbox.py | simulated outbox | adapt | Merge with bot/outbox.py into one controlled outbox |
| bridge.py | REST send to old Go bridge | replace | Upstream whatsapp-mcp-server is the foundation |
| listen.py | polls bridge DB read-only | replace | Channel delivers messages |
| handler.py | per-event decisions | adapt | Gatekeeper logic reused |

## tools/
| module | purpose | decision | note |
|---|---|---|---|
| make_memory_key.py | master key for memory | reuse | |
| preflight.py | readiness checker | adapt | |
| probe_bridge.py | read-only bridge probe | replace | |
| brain_view.py | owner memory viewer | adapt | Low priority |
| gmail_import.py | Gmail index import | adapt | Low priority |
| seed_data.py | seeds data files | drop | Synthetic fixtures replace it |

## Verified vs unverified
Verified in this repo: scaffold, fixtures load, submodule pinned (by the tests here).
Unverified: every behaviour claim about old modules (taken from its docs and headers); old tests passing;
any WhatsApp send (the old bot never sent a real message); Gmail and MASTER LOGS with real data;
upstream foundation behaviour.
