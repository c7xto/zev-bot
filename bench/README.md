# bench: benchmark, stress test and safe learning loop

`bench/reports/`, `bench/brain/`, `bench/live/LESSONS.md` and the real case sets (`dc_real`, `dc_synthetic`, `mailfiles`)
are private and not in Git. They live under the private folder (`../zevbot-private` by default), same layout; reports
are written there.

Nothing here sends a WhatsApp message, touches the real bridge or calls a paid API. Offline runs call no model at
all. `--live` uses `claude -p` on the owner's subscription through `zevbot.responder.Responder` (its login check
and paid-key latch stay on), capped and cached.

## Commands

```
python -m bench.run                  # offline: router + DC tools, writes bench/reports/<date>.md/.json
python -m bench.run --intent-only    # router only (fast)
python -m bench.run --no-real        # synthetic DC truth only (no MASTER LOGS on this machine / CI)
python -m bench.run --router main-old            # the pre-v2 main decisions (default: v2 = zevbot.router)
python -m bench.run --router pkg.mod:classify   # score another router (or env BENCH_ROUTER)
python -m bench.run --live [--live-max 25 --live-workers 2 --live-interval 5]
python -m bench.stress [--scale 1.0]  # writes bench/reports/stress-<date>.md/.json, exit 1 on a failed check
python -m bench.learn propose --legacy-messages <messages.jsonl> --router-log <router.jsonl> [--history-dir .sessions]
python -m bench.learn review | list | approve ID --intent X | reject ID | apply [--dry-run] | rollback | status
python -m unittest discover -s tests/bench -t .
python -m bench.submittals [--config ...]   # Phase 2 submittal tracking on the real data (cases/submittals/)
```

`bench.submittals` checks every pending item and every discrepancy note from `zevbot/dc/submittals.py` against
the log rows and a separate SQL read of the mail table (no tracker code), and counts misses and hallucinations.
Its cases live in `bench/cases/submittals/` (rules only, no references), outside the router case set.

## Router interface

`classify(text, attachments, context) -> {"intent", "confidence", "method"}` with intents
`GATEPASS | DC_LOOKUP | APPROVAL_COMMAND | CHAT` (details in `bench/router.py`). The default `v2` adapter runs
`zevbot.router` code rules only (owner role, no model call); a message its router would send to the cheap model
classifier is counted as CHAT with method `ask`, and the report also shows accuracy on rule-decided cases and the
code-vs-model route accuracy. `main-old` is the frozen pre-v2 main baseline. Each rule reports its `method`. A new router plugs in with
`--router module:attr` (a function or an object with `.classify`); its output is normalised.

## Eval set (`bench/cases/*.jsonl`)

224 cases: gate pass (50), approvals (30), chat incl. refuse / don't-know / injection (60), DC on synthetic
fixtures (22), DC on the real MASTER LOGS (62). English, Arabic, mixed, typos, voice-note style, one-word replies,
follow-ups that need context. Messages are paraphrased from the legacy bot's logs with names replaced by `[name]` and no
numbers. Real-data DC cases never hold a real reference: they name a slot (`{"type": "RFI", "status": "Responded",
"idx": 3}`) that is filled from MASTER LOGS at run time, and the expected facts are read from the log rows and
indexed return mails, not from the DC service. Schema: `bench/caseset.py`.

## Scores

Intent accuracy, macro F1, per class P/R/F1, confusion matrix, slices by language / tag / rule. DC correctness
(service status kind, reference shown, status words match the truth, topic / type filters; for topic lists `dc.list.topic`: every item whose title (any revision) holds the topic word is listed or counted, each line shows at least the logged revision, and its date matches the log unless a "MASTER LOGS not updated yet" note names it). Hallucination rate =
claims (references, status phrases tied to a reference) not supported by MASTER LOGS / Gmail index. Language match
and behaviour (answer / refuse / don't know / clarify) for live replies. Latency p50 / p95 (router, DC tool, live
model). Messages per inbound event through a real Pilot on the stub bridge (spam check).

## What may be committed

Offline reports: aggregates, case ids, committed case templates, names of failed checks. Never resolved real
text and never DC answer text. Live answers, the live cache and the learning review file live in the state folder
(next to `paths.work_dir`, outside the repo, else the gitignored `bench/.cache`).

## Learning loop (no autonomous self-modification)

1. `propose` reads router logs, conversation histories and legacy-bot exports, finds corrections ("no I meant"),
   repeats, "I don't know" answers and low-confidence routes, and proposes eval cases, router phrases, DC synonyms
   and glossary terms into the review file (evidence masked).
2. An owner approves items (`review` interactively, or `approve` / `reject`; the local panel can edit the same JSON
   later). Eval cases and phrases need an intent from the owner; glossary terms need a meaning.
3. `apply` builds the next snapshot, re-runs the offline benchmark on the case set as it was before the change, and
   writes `bench/learned/vNNNN.json` + `current.json` only if intent accuracy, macro F1 and DC correctness did not
   drop and hallucination did not rise. Every attempt is logged in `bench/learned/history.jsonl`. `rollback`
   returns to an earlier version.

`zevbot/router.py` reads the active snapshot itself (approved phrases and DC topic words, docs/ROUTER.md).
Other readers: `bench.learned.dc_synonyms()` (for `cfg["dc"]["synonyms"]`) and `glossary_block()` (a prompt block
for the responder); wiring those two into the live DC service / responder prompt is still a small follow-up.
