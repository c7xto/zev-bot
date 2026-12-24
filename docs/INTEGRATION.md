# Integration: gate pass request -> CM / RE approval -> signed pass

Status (10 Nov 2026): gate pass flow v2 (deterministic, code-driven; `docs/ROUTER.md`) wired and tested offline
only (`tests/zevbot/test_e2e_gatepass.py`: stub bridge in live-send mode, synthetic registry, cards, photos, dummy
signatures and stamp; no model in any gate pass step). Nothing has run against a real bridge or phone yet.

## Message path
1. **In**: bridge event -> `zevbot/ingest.py` (allow-list, dedupe, age / catch-up rules) -> role from
   `zevbot/roles.py`. Roles that may not chat with the model (`approver`, `viewer`, ...) go to step 2 only.
2. **Router rules, then the approvals interceptor** (`zevbot/router.py`, `zevbot/hooks.py`): `EDIT [n]` from a
   role allowed `gatepass_prepare` starts an edit in the flow. The approvals engine's hook
   (`zevbot/approvals/link.py`, registered by the pilot) sees every accepted DM before anything else. YES / NO
   [n] from the requester, APPROVE / REJECT / ok... from the configured CM / RE, OVERRIDE <n> from an owner,
   STATUS, and anything from a pure approver are consumed and never reach the model or the flow. A `cancel` /
   `NO` that no pass took cancels the open gate pass request. The engine's actions are dispatched right after.
3. **Job**: other messages become a durable job. Gate pass roles: one album (+ a text sent with it) inside
   `media.gatepass_album_s` (3 s) = one job; other roles: `media.album_window_s`.
4. **Router per event** (worker thread, `Pilot._route_job`): photos / PDFs and gate pass texts (and any text
   that joins an open request) go to the flow; submittal questions and chat go to the model. Ambiguous text: one
   cheap `claude -p` classification, low confidence -> "🚚 Gate pass or 📑 submittal status?". Every decision is
   logged to `router.log_path` (schema in `docs/ROUTER.md`).
5. **Flow** (`zevbot/gatepass/flow.py`, `Pilot._run_flow`): saved photos are copied to
   `<gatepass.work_dir>/<sender key>/`, PDF pages rendered there (max 5) and the PDF text kept as material. The
   flow keeps ONE open request per sender in SQLite and answers each event with one line (📦 material? /
   📷 photos? / 🚚 plate? / 👤 driver?) or, when photos + material are there, "⏳ Preparing your gate pass…" and
   calls `GatepassService.prepare` directly. **Hand-off (one point)**: `Pilot._register_draft` ->
   `ApprovalsLink.handoff_drafts`: the new unsigned Material Exit draft is registered (`Engine.create_pass`,
   AWAIT_PROCEED), copied into the job folder `<paths.out_dir>/<recipient key>/job-<id>/` and sent through the
   outbox **reply** class (origin `engine`) as ONE message: the PDF with the stacked caption (📄 Pass / 🚚 Plate
   / 👤 Driver / 📦 Material, a ⚠️ line only when action is needed, then ✅ YES / ✏️ EDIT / ❌ NO). An EDIT
   rebuild withdraws the pass it replaces. The model never gets `gatepass_prepare` (`responder.MODEL_EXCLUDED_TOOLS`);
   an access pass is still prepared by the model and is not registered (no CM/RE block yet).
6. **Approvals out** (`ApprovalsLink.dispatch`): each PDF must be one of the pass's own files with its
   recorded SHA; it is copied into the recipient's folder `<paths.out_dir>/<recipient key>/approvals/`.
   Stamped / CM-signed passes go to the CM / RE through the **approver** class (PDF only, recipient in
   `files.approver.recipients`); the FINAL signed PDF goes to the requester through the **reply** class.
   Texts to the requester or the sender are reply class, all others approver class.
7. **Timers**: `Pilot.tick()` -> `due_actions(now)`: at start-up (so overdue steps fire once after the PC was
   off) and every 300 s. Reminder 2 h, owners 6 h, expiry 24 h. A late reply is judged at its own timestamp.
8. Every send still passes all outbox gates (SEND_ENABLED, DRY_RUN, kill switch, allow-list, age, rate,
   daily cap, bridge health, LAN exposure, linked account) and the file rules.

## Keys
- One requester key: the responder's `ZEVBOT_SENDER_KEY` (`Responder.sender_key`). It names the gate pass
  work and draft folders and the approvals record. The outbox folders use the state key (`state.hid`); the
  link copies files across, so the two never mix.

## Config for the live test (`config.local.json`, never in Git)
| Key | What to set |
|---|---|
| `paths.work_dir`, `paths.out_dir` | media in and files out, outside Git |
| `gatepass.registry_dir`, `cards_dir`, `out_dir`, `work_dir`, `ledger_path` | outside Git; `work_dir` separate from `paths.work_dir` |
| `gatepass.number_start` (or `legacy_counter_last`) | ledger start above anything the previous system can reach during the overlap |
| `gatepass.expired_policy` | `warn` lets the approvals engine hold the pass (owner `OVERRIDE <n>`) |
| `approvals.enabled` | `true` |
| `approvals.mode` | `test` (default): only owner numbers act as CM / RE; `cm_jid` = owner 1, `re_jid` = owner 2 |
| `approvals.store_dir` | outside Git |
| `approvals.signatures_dir` | outside Git; holds `approvers.cm/re.signature_file` and `stamp_image` |
| `approvals.stamp_image` | company stamp file name inside `signatures_dir` |
| `approvals.owners` | both owners |
| `files.approver.recipients` | CM, RE and the owners (owner notes and held / rejected passes go there) |
| `allowed_senders`, `allowed_recipients` | requesters, owners, CM, RE |
| `roles` | requesters `site` (or `owner`), CM / RE `approver` (live mode) |
| `media.enabled` | `true` |
| `SEND_ENABLED`, `DRY_RUN` | dry run first (`false` / `true`), then the owner procedure in `docs/PILOT.md` |

| `router.log_path` | routing log (JSONL) outside Git, read by the benchmark stream (`docs/ROUTER.md`) |

## Not verified / not done
- Real bridge, phone, the router's `claude -p` classification / extraction, RapidOCR on real photos, real registry.
- The router's patterns are a first set; the routing log is there to tune them (bot-benchmark stream).
- An EDIT rebuild gets a new pass number (the ledger never reuses one); the old draft is withdrawn quietly.
- Approvals wording: the owner note for a held pass still says "vehicle licence" also for a driving licence.
