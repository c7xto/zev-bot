# Intent router and gate pass flow v2

Code: `zevbot/router.py` (router), `zevbot/gatepass/flow.py` (request state machine), `zevbot/llm.py` (the one
cheap `claude -p` JSON call), wired in `zevbot/pilot.py`. Tests: `tests/zevbot/test_router.py`,
`tests/zevbot/test_gatepass_flow.py`, `tests/zevbot/test_gatepass_pdf.py`, `tests/zevbot/test_e2e_gatepass.py`.

## Intents

| Intent | Goes to |
|---|---|
| `GATEPASS` | the deterministic gate pass flow; the model never steers it and never gets `gatepass_prepare` |
| `DC_LOOKUP` | the model with the Document Control tools |
| `APPROVAL_COMMAND` | the approvals engine (`zevbot/approvals/`); `EDIT` goes to the flow |
| `CHAT` | the model |

## Order of decisions (every accepted DM)

1. **Intake (stream thread, code only).** The one-word OK (ok / yes / approve / تمام / موافق / نعم / اوكي / 👍,
   the whole message), a no / REJECT with or without a number, OVERRIDE, STATUS; every other message also reaches the
   engine first, which answers an approval attempt once with 'reply OK':
   the approvals engine sees the message first (`zevbot.hooks`). `EDIT [n]` from a role allowed `gatepass_prepare`
   starts an edit (`✏️ What to change?`). A `cancel` / `NO` that no pass took cancels the open request.
2. **Job (worker thread).** Each remaining event is routed:
   - photos / PDFs from a role allowed `gatepass_prepare` -> `GATEPASS` (rule `media`); a caption that is clearly
     a submittal question goes to the model, the photo still to the flow;
   - text: a bare `ok` / `yes` / 👍 / تمام (no number) that the approvals engine did not take at intake (nothing
     waits for that person's word) -> `CHAT` (rule `yes_nothing_waiting`), unless a gate pass request is open
     (then it is that request's `ok`);
   - text from a role with DC rights: a Phase 2 list question ("what's pending with the consultant [over 14 days]",
     "what came back today / this week", "what was rejected / approved last week", Arabic equivalents) -> `DC_LOOKUP`
     with rule `submittal_list`, answered **from code, without the model** (`Pilot._answer_submittals`, docs/PHASE2_SUBMITTALS.md
     section 8); a bare LIST / القائمة right after one is rule `submittal_list_more`. Unreadable data, a job with media or
     another role leaves the message to the next rules and the model.
   - text: greetings -> `CHAT`; submittal patterns (submitted, MIR / WIR / MAT refs, "any update on", تم تقديم ...)
     -> `DC_LOOKUP`; gate pass words (gate pass, exit pass, تصريح, بوابة) or a plate (DUBAI-1234, دبي 4533) ->
     `GATEPASS`; gate pass typos / short forms (gatepas, get pass, جيت باس, "do / prepare the pass") -> `GATEPASS`
     (rule `gatepass_loose`); a document ref (any case, `zevbot.dc.refs`), a status word with a typo next to
     other words, "any news on", "what happened with", responded, under review, shop drawing, method statement,
     open NCRs / RFIs, "check gmail / master logs", Arabic شو صار / وش وضع / في تحديث على / اعتماد ->
     `DC_LOOKUP` (rule `dc_more`); a bare "?", "so?", "can u reply faster?" -> `CHAT` (rule `meta_question`);
     other questions -> `DC_LOOKUP` for roles with DC rights, else `CHAT`.
   - a text from a gate pass role with no open request that no rule claims (it may be the material line of an
     album about to arrive) opens the short album batch (`media.gatepass_album_s`, 3 s) itself, so photos sent
     right after it join the same job: no "What material?" for a material already sent.
3. **Open request.** While the sender has an open gate pass request, a message that no rule claims joins it
   (method `open_request`). A message that is clearly something else ("is quillcell submitted?") is answered
   separately and the request stays open. An unconsumed "ok" / "done" while a request is open re-asks the
   current question; it is never taken as material.
   Outside an open request, a distinctive DC topic name on its own (quillcell / quillcel, artificial grass, light
   fitting, luminaire, or a config `dc.synonyms` word; one typo allowed) is `DC_LOOKUP` (rule `dc_topic`).
4. **Ambiguous** (no rule, no open request, role can do gate passes): one `claude -p` call (`router.model`,
   default `haiku`, tool-less, subscription only, strict JSON `{"intent", "confidence"}`). Confidence below
   `router.min_confidence` (0.6) or a failed call -> one line `🚚 Gate pass or 📑 submittal status?` (only for
   roles with DC rights; others go to `CHAT`). The reply (`🚚` / `gate pass` / `1`, or `📑` / `submittal` / `2`)
   re-routes the original message. A role without gate pass rights is never classified (`CHAT`, method `role`).

## Gate pass request (one open request per sender, SQLite `gp_requests` in the inbox db)

| They send | Bot |
|---|---|
| photos / PDF + material | ⏳ Preparing your gate pass… then ONE PDF with the caption |
| photos / PDF only | 📦 What material and quantity? (more photos before the answer join silently) |
| text only | 📷 Send the truck photos. |
| plate unreadable / not in registry | 🚚 Plate not found. Send the plate number. |
| driver not linked | 👤 Which driver? Send name or phone. |
| EDIT | ✏️ What to change? -> rebuild (new number, the old draft is withdrawn) -> the same caption |
| cancel / NO | ❌ Cancelled. |
| ~30 min idle (`gatepass.request_idle_minutes`) | ⌛ Gate pass request closed (no reply in 30 min). |

Replies follow the language of the message (Arabic letters -> Arabic). For model replies (DC answers, chat)
the responder checks the reply's script after the answer: an Arabic question that got a mostly English reply
(document refs, codes and links do not count) is regenerated once in Arabic from the first draft (same facts),
and the reverse holds for English. There is never more than one retry. If the retry fails or is still in the
wrong language, the first reply is sent (`zevbot/responder.py` `reply_language_mismatch`). One WhatsApp album (and a text sent with
it) is batched for `media.gatepass_album_s` (3 s) so it lands as one event; that is not a wait for more photos.
PDF pages (max 5) become photos (`zevbot/gatepass/pdfpages.py`) and the PDF text is the material when none was
typed. Plate / driver / material come from regexes; only free text too long for them is sent to the JSON call
(`{"plate", "driver", "material"}`, data only). The service (`zevbot/gatepass/service.py`) is called by code.
Restart: the open request, its photos and the last question survive; queued jobs run once.

Approvals messaging (engine unchanged otherwise): the draft caption ends `✅ YES — send for approval` /
`✏️ EDIT — change material, plate or driver` / `❌ NO — cancel`; the CM / RE (English) get
`📄 TEST-4 · DUBAI-4533 · Wood, 5 logs` + `✅ APPROVE   ❌ REJECT + reason`; the requester gets one line per step
(`📤 TEST-4 sent to the CM`, `✍️ CM approved, now with the RE`, `❌ TEST-4 rejected by CM: <reason>`); the
final PDF caption is `✅ TEST-4 approved`. Commands without a number apply to the only pending pass. `STATUS`
lists the sender's open passes. Formal Arabic (`مهندس <name>`) goes only to a live CM / RE who has not written
English words (bare `ok` / `APPROVE 4` say nothing about language) or who writes Arabic.

## Routing log (JSONL, for the benchmark / learning stream)

Path: `router.log_path`, default `<pilot state dir>/router.jsonl` (`.sessions/`, gitignored). Outside Git.
One JSON object per line, appended; never rotated by the bot. Schema version `v` = 1:

| Field | Type | Meaning |
|---|---|---|
| `v` | int | schema version (1) |
| `ts` | string | UTC ISO time of the decision (`2026-11-10T12:00:00+00:00`) |
| `sender` | string | first 12 hex chars of the keyed sender hash (`state.hid`); never a number |
| `role` | string | the sender's role from config (`owner`, `site`, ...) |
| `kind` | string | `text`, `image`, `document` (or another media type) |
| `intent` | string | `GATEPASS` / `DC_LOOKUP` / `APPROVAL_COMMAND` / `CHAT` / `ASK` (the router asked) |
| `method` | string | `rule`, `open_request`, `model`, `model_low` (low confidence or failed call), `role`, `answer` |
| `confidence` | float | 0..1 (1.0 for rules) |
| `rule` | string | which rule fired: `submittal_list`, `submittal_list_more`, `media`, `gatepass_words`, `plate`, `dc_pattern`, `question`, `greeting`, `yes`, `no`, `edit`, `status`, `override`, `approve_all`, `approver`, `cancel`, `open_request`, `gatepass_loose`, `dc_more`, `meta_question`, `dc_topic`, `yes_nothing_waiting`, `classify`, `classify_low`, `classify_failed`, `ask_answer`, `caption_dc`, `media_other`, `no_gatepass_role` |
| `open_request` | bool | the sender had an open gate pass request |
| `chars` | int | message length |
| `lang` | string | `ar`, `en` or `""` (no letters) |
| `outcome` | string | `""`, or e.g. `approvals`, `asked`, `cancelled`, `edit` |
| `text` | string | only when `router.log_text` is true: first 200 chars, digit runs of 5+ replaced by `#` |

Config (`router`): `log_path`, `log_text` (false), `model` (`haiku`), `timeout_s` (25), `min_confidence` (0.6).
The learning loop can only count without text; set `router.log_text` true (masked) when the owner agrees.

## Learned data (owner-approved, `bench/learned/`)

The router reads `bench/learned/current.json` -> `vNNNN.json`, written only by `python -m bench.learn apply`
after an owner approved the items and the re-benchmark did not drop (see `bench/README.md`). Two uses, both
additive: an approved phrase (`router_patterns`) is a rule after approval words and greetings (rule `learned`;
approval phrases are ignored, approvals stay code-only; GATEPASS / DC_LOOKUP still need the role's rights); an
approved DC topic word (`synonyms`) routes to `DC_LOOKUP` when no gate pass request is open (rule
`learned_synonym`). A missing or broken file means nothing learned. Config: `router.learned` (false = off),
`router.learned_dir`. The committed snapshot is empty (v0), so routing is unchanged until an owner applies items.

## Benchmark entry point

`python -m bench.run --router zevbot.router:classify` — `classify(text, attachments, context)` runs the code rules
only (no model call, owner role): attachments `[{"kind": "image"|"pdf"|"audio"}]`, context `{"open_gatepass": bool}`
-> `{"intent", "confidence", "method", "rule"}`; the router's question is reported as `CHAT` with method `ask`.
