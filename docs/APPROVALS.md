# Gate pass approvals (CM / RE)

Package `zevbot/approvals/`. Deterministic code only: no model call anywhere in the approval path, and
no model output can create, approve, reject or route a pass, or address an approver.

## States

```
AWAIT_PROCEED --requester YES n--> AWAIT_CM --CM approves--> AWAIT_RE --RE approves--> DONE
     | NO n, 24 h                     | reject, 24 h            | reject, 24 h
     v                                v                         v
CANCELLED / EXPIRED              REJECTED / EXPIRED        REJECTED / EXPIRED
```

- On YES n: the draft SHA and the anchors are checked, the expired-licence policy is applied, the
  Northgate Builders stamp (`stamp_image`) goes into the `STAMP (CONTRACTOR)` box, and the pass goes to the CM
  with the PDF. The stamp is applied only here, exactly once (the stamper refuses a file that already
  carries a stamp or signature), so a cancelled, held or expired pass never carries it; it is the first
  entry of the PDF's approval log, before the CM and RE signatures.
- On the CM's approval: the CM's signature (with the date, Dubai time) goes into the
  `COORDINATOR(CONTRACTOR)` box; the pass goes to the RE; the requester is told.
- On the RE's approval: the RE's signature (with the date) goes into the `APPROVED BY CONSULTANT` box;
  `<n>__FINAL.pdf` goes to the requester (and to the owners if `final_to_owners`).
- One message per event: an approver who is also an owner gets one line for a rejection, a failed stamp or the final PDF, not the approver's line and the owners' line.
- Rejections go to the requester and the owners, with the reason. A "no" without a reason is asked why;
  the approver's next message is the reason (a "yes" instead means they changed their mind).
- Files: `<drafts>/<requester_key>/GP-<n>.pdf` + `GP-<n>.json` from the gate pass engine
  (`gatepass.number_prefix`, default `GP-`), then `GP-<n>__stamped.pdf`, `__cm.pdf`, `__re.pdf`,
  `__FINAL.pdf` next to it. The engine's files are never edited.

## Commands

| Who | Command | Notes |
|---|---|---|
| Anyone asked | `OK` | **One-word OK rule (owner, 2026-11-13).** A message approves only when the WHOLE message, trimmed and without trailing `.` / `!`, is exactly one of: ok, okay, yes, approve, approved, تمام, موافق, نعم, اوكي, or 👍 (any case; a skin tone / variation selector on 👍 is fine). RLM / LRM / zero-width marks are dropped first; any other control or bidi character (U+202A-202E, U+2066-2069, U+061C) rejects the message. The same word followed by ONE pending pass number is also an OK for that pass: "ok 1016", "تمام ١٠١٦", "ok #1016" (Arabic-Indic digits and a leading # are normalised; nothing else may appear). A number that is not pending gets "❓ No pending gate pass n. Reply OK to the gate pass message." and approves nothing. Nothing else counts: "ok send it", "yes please", "send 1016", "Sami, ok", "ok?", "ok send 1016", "ok GP-1016" are not approvals. A requester never sends a pass with an approver-only word (approve, approved, موافق). |
| Anyone asked | anything else | a message that is not the OK but looks like an attempt at one (an approval / send word, a yes emoji, a labelled pass number such as GP-7 / #7, or the bare number of a pass that waits; "Wood, 7 logs" is not; a requester's text with a number plate while gate pass mode is open is a gate pass request, not an attempt) while something waits on the sender gets ONE short line per event, in the sender's language: requester "❓ To send GP-n, reply OK (or EDIT to change it)", approver "❓ To approve gate pass n, reply OK" / "مهندس ...، للموافقة على التصريح رقم n يرجى الرد بكلمة OK فقط.". At most once per pending request per approver (per draft for a requester); later attempts are consumed silently (ban safety). Unrelated chat goes to chat (a pure approver's chat is forwarded to the owners as before). |
| Anyone asked | several passes waiting | a bare OK never picks one: the sender gets one line listing them, "Reply OK and the pass number, e.g. OK n". `ok n` approves exactly that pass. The list line is sent once per sender per set of waiting passes (later bare OKs are quiet until a new pass joins the set). The wording counts: one distinct pass is "Gate pass n is waiting", never "Several passes waiting"; the same pass reached twice (its requester who also holds the stage, `NO n`) is resolved to the stage. (A swipe-reply to one of the pass messages answers that pass.) |
| Requester | `NO n` / `cancel n` | cancels that open pass of theirs (unchanged). |
| CM / RE / requester | `REJECT n reason` / `NO n` / swipe-reply to the pass | a no acts on a pass only when its number stands directly after the no word, or the message swipe-replies to that pass; thanks, praise, questions and requests never act. Without a reason the approver is asked why (the next 5 minutes). Anything not accepted gets one short how-to card. One no names one pass: a list ("NO 1168, 1169") rejects or cancels nothing, and one card names every number to send on its own. "REJECT ..." without a number always gets the how-to card, even while another question is open. Captions and forwarded messages never approve or reject. |
| Owner | `OVERRIDE n` | releases a pass held for an expired vehicle licence. An owner overriding their own pass gets one line: "owner allowed it. Reply YES to send it." |

Timing: an OK without a number counts only when exactly one pass waits on the sender (`ok n` names its pass) AND the message's own timestamp is not
older than the moment the request was sent to them; otherwise the sender gets the 'several passes' line (or,
for a replayed old message, one short 'written before the pass reached you' line). `approve all`, `APPROVE n` and `CM YES` aims were removed.

## Test phase identities

Approver identity comes only from the `approvals` config (`cm_jid`, `re_jid`, plus optional
`approvers.cm|re.jids`), never from the chat role. With `mode: "test"` (the default) only owner numbers
can act as CM / RE: any other configured approver id is dropped, so a real engineer's number cannot sign
by mistake during testing. In the test phase an owner plays the CM and the second owner plays the RE.
A person who is both owner and test approver gets approval words (APPROVE / REJECT / ok... with the
casual-ok rule) routed to the engine first; any other text from them is not handled and goes to the model
under their normal role. Pure approvers (role `approver`, not an owner) never reach the model.
Switch to `mode: "live"` with the real CM / RE ids only when the owners decide (last step).

Caution for owner-approvers: a casual "ok" while exactly one pass waits on them and after the request
was sent counts as an approval, as for the real CM / RE. On a pass they requested themselves, a plain YES / ok
counts at the CM / RE stage only 60 s after that stage was asked (sooner: a bare `APPROVE` / `موافق`).

### Test-mode watermark

While `mode` is `"test"` (real signatures and the real company stamp may be used, with an owner playing the
CM and the second owner playing the RE), every copy that leaves the engine carries a large semi-transparent
red diagonal "TEST – NOT VALID" on every page, written into the page content after (on top of) the stamp
and signatures, in three parallel bands so the approval block is always crossed. The PDF title starts
with "TEST – NOT VALID". This covers the copy sent to the CM (`GP-<n>__stamped__TEST.pdf`), the copy sent
to the RE (`GP-<n>__cm__TEST.pdf`, also used by reminders) and the final signed copy (`GP-<n>__FINAL.pdf`).
The stamping chain itself works on clean internal files (`__stamped`, `__cm`, `__re`) so each signature
is placed on an unmarked page and the watermark is always the top layer; when a test pass ends (done,
rejected, cancelled, expired) those clean files are deleted, so no clean signed copy made in test mode
stays on disk (SHAs remain in the record and log). In `"live"` mode there is no watermark and the working
files are kept as before. Each watermarked copy has its own recorded SHA (`stamped_test`, `cm_test`,
`final`), so the pilot's link SHA check still applies.

## Gate pass engine contract

- Registration requires the engine's sidecar `GP-<n>.json` with `signed: false` and the PDF's `sha256`
  (refused if missing, signed, or not matching; `require_sidecar`). `create_pass` accepts `1043` or
  `GP-1043`. Plate and driver are taken from the sidecar when not given; sidecar warnings
  `WARNING: vehicle registration|driving licence expired ...` become `meta.expired` (licence hold).
- Placement uses the engine's exported `builder.SIGNATURE_BOXES` (and `APPROVAL_BOTTOM` for the date row)
  when `zevbot.gatepass` is installed: company stamp in the `stamp` cell, left of the `NAME:` /
  `SIGNATURE:` labels; CM signature in `coordinator`, RE in `consultant`, each scaled to fit inside its box.
  The anchors must still be found and must sit inside those boxes, otherwise stamping is refused (layout
  changed). Without the engine (synthetic tests) the boxes are derived from the anchor texts.
- Date rule (one rule): each signer's date cell shows the date that signer approved (Dubai). The draft
  already prints its build date in both cells, so: same day -> the printed date is kept and nothing is
  written on top; a later day -> the printed date's text is removed from that cell (PDF redaction, grid
  lines untouched) and the approval date written; empty cell -> written. The PDF log records
  `date_cell: kept|replaced|written`, and the exact approval time is in the log and the PDF metadata.
- Pass numbers: only the engine's ledger issues them (`zevbot/gatepass/ledger.py`); this package never
  creates one. With `gatepass.ledger_path` set, a number the ledger has not issued is refused. the previous system's last
  counter is not read automatically: owners set `gatepass.legacy_counter_last` / `number_start` there.
- Only the Material Exit Pass carries the anchors; a Gate Access Pass draft (different approval block) is
  blocked at YES ("not in the expected format") until a separate rule is agreed.
- Verified on a real engine draft (builder of branch `platform-gatepass`, 5b30e94) rendered and inspected
  in a scratch run; the permanent real-builder test runs automatically once `zevbot.gatepass` is merged.

## Safety

- A signature is stamped only when the approver's own configured id (`approvers.cm/re.jids`) approves a
  pass waiting for that role. Requesters, owners and strangers cannot approve.
- Messages older than the request (replay after a reconnect) or without a timestamp never count; an approver gets one
  short line ("written before GP-n reached you" / "send your reply again"), never silence. The same message id again
  is a true duplicate and is skipped quietly. Exception (owner, 20 Nov, guard off): one person who is CM and RE, an
  APPROVE written at or after their own CM signature (`approved.cm.by`) but before the RE ask was recorded (the ask
  time is when the CM tap was processed) is the RE signature.
- Each message id is handled once, across restarts (`seen_ids.json`, keyed hashes only, 14 days).
- SHA-256 of the draft is stored at registration and checked before sending; every stamped file's SHA is
  stored and checked before the next stamp (CM file before the RE stamp).
- Stamping refuses if `COORDINATOR(CONTRACTOR)`, `APPROVED BY CONSULTANT` or `SIGNATURE:` (or
  `STAMP (CONTRACTOR)` for the company stamp) is missing; the anchors are checked before the pass is sent.
- Signature images are read only by `stamp.py`, by path, from `signatures_dir`, which must be outside Git
  (refused otherwise). They are never copied, logged, or named in an error or message.
- Every step is appended to `<store_dir>/log/<n>.jsonl`; the approval log (role, name, time, input SHA
  prefix) is written into the PDF metadata (`keywords`). No visible e-approval text, only the date.
- Pass numbers come from the gate pass engine's ledger; when `gatepass.ledger_path` is set, a number not
  issued there is refused, and a number is registered only once.
- Separation of duties: when the requester also holds the CM or RE role, a YES / ok from them counts as the
  approval at that stage only when it is clearly aimed at it: a bare approver-only word (`APPROVE`, `موافق`: it cannot repeat their own YES; held at the RE stage
  only when the double-tap guard is on, see below), or a reply sent more than 60 s (`SELF_APPROVAL_WINDOW_S`) after that stage was asked. A quicker plain
  YES is a duplicate of their own go-ahead: they get "already with the CM" (a requester's bare YES / ok while their pass is with the CM or the RE within 60 s of the step gets "already with the CM / RE" at once from the engine, once per stage; it never goes to the model) and the event `self_approval_held` is
  logged. A pure requester's YES repeated within 60 s of the CM ask gets the same note (`duplicate_yes`), not
  chat. A swipe-reply to a pass message answers that pass (`zevbot/quotes.py` gives the engine the quoted text). With several passes
  waiting on one person, a bare OK approves none of them (they get the list line); `ok <number>` picks one.
- Double-tap guard for one person who is CM and RE (`approvals.self_approval_window_s`, default **0 = off**, owner
  20 Nov): off, their APPROVE / ok after their own CM signature is the RE signature at once. Set to e.g. 60 and an
  APPROVE that soon after their CM signature is held with "Your APPROVE for GP-n came within <the window, e.g. a
  minute / 30 seconds> of your CM approval, so it wasn't counted. Send APPROVE again" on EVERY held tap (it used to go silent after the first line,
  which read as "the bot is not responding"). The requester's own-go-ahead rule above (60 s, `SELF_APPROVAL_WINDOW_S`)
  is separate and unchanged.
- Expired vehicle licence or driving licence (`meta.expired` contains a `blocking_docs` entry): with
  `expired_licence_policy: "block"` (default) the pass is held and the owners are told ONCE, when the draft is made
  (not at YES), once per request: an EDIT rebuild (`create_pass(replaces=...)`) never pings again. The PDF and its
  caption are unchanged (owner, 2026-11-13): the caption's "owner must OVERRIDE <n>" line is the one warning to the
  requester, and YES still gets the one held line. Messages per held pass are the same as before (the owner ping only
  moved from YES to the draft); an owner's
  `OVERRIDE n` releases it. `"warn"` routes it with a warning to the requester.

## Timers

`due_actions(now)` (call it from the pilot's scheduler, e.g. every 5 minutes; `glue.tick(cfg, outbox)`
does that and dispatches). For each wait (requester go-ahead, CM, RE), measured from the stored start
time: reminder to the waiting party after `remind_after_h` (2 h), owners told after `owners_after_h`
(6 h), expiry at exactly `expire_after_h` (24 h). Each step is marked in the pass record, so after the
PC was off every overdue step fires exactly once on start-up and never again; if the gap passed the
expiry, only the expiry fires. One message per person per pass per tick: whoever gets the reminder (an owner who is also the requester or the approver) does not also get the owners' line, the requester never gets the owners' line about their own go-ahead, and a licence-held draft (owners already told at draft time) gets no second owners' line. Late delivery: WhatsApp may deliver a reply hours later (PC was off). A reply is judged
at its own timestamp: if it was written after the request and before the 24 h expiry and the pass is
still waiting, it counts (the signature date is the reply's own time); if it was written after the
expiry it does not; only messages older than the request are replays. Reminders are not sent for a wait
that the late reply itself ends.

## Messages

A bare `ok` / `yes` with nothing waiting for that person is not consumed: it is ordinary chat. The
exception is a pure approver (role `approver`, never the model), who still gets `already signed` for a
pass they signed in the last `late_reply_window_h` hours.

Language rule: a reply goes in the language the person writes (Arabic letters -> Arabic; Latin words beyond a
bare command -> English; `ok` / `APPROVE 4` / `no 4` say nothing), else the language they last wrote in
(remembered by a keyed hash in the store), else `people.<jid>.language`, else the pass language for a requester.
Approver texts are formal Arabic for a real CM / RE in live mode who has not written English, or anyone writing
Arabic; otherwise the English set `APPROVER_EN` (no "مهندس"), e.g. an owner playing the CM in the test phase.
Commands without a number apply to the only pending pass; a number is needed only when several wait. `STATUS`
lists the sender's open passes, each with how long it has waited and with whom (`with the RE · 25 min`, `2 h 5 min`;
Arabic `س` / `د`). Every requester / English approver text is one short line with an emoji and the
pass label (`number_prefix` + number, e.g. TEST-4):
- draft (ONE message): the PDF with a stacked caption (`texts.card`): 📄 Pass, 🚚 Plate, 👤 Driver, 📦 Material,
  a ⚠️ line only for what must be acted on (licence hold "owner must OVERRIDE <n>" (unchanged), missing card faces, no truck
  photo, plate / driver to confirm), a blank line, then `✅ YES — send for approval`,
  `✏️ EDIT — change material, plate or driver`, `❌ NO 4 — cancel` (EDIT is handled by the gate pass flow);
- every PDF caption (and the rejection) uses the same 4 stacked lines, values in WhatsApp bold (`*TEST-4*`), then
  per stage: to the CM (English) `🕐 Waiting for CM approval`, blank, `✅ APPROVE`, `❌ REJECT 4 + reason`; to the RE
  `✍️ CM approved · waiting for RE`, blank, the same two lines; final to the requester `✅ Approved by CM and RE`;
  rejected `❌ Rejected by <CM/RE>: <reason>` (Arabic mirrors this for Arabic requesters); reminder to an approver:
  the PDF with `⏰ TEST-4 still waiting · ✅ APPROVE   ❌ REJECT 4 + reason`;
- the file name WhatsApp shows: `Gate Pass TEST-4 - SHARJAH-55158 - Draft.pdf` / `- For CM.pdf` / `- For RE.pdf` /
  `- Approved.pdf` (the copy in the recipient's outbox folder; the working files keep their names);
- to the requester (one line): `📤 TEST-4 sent to the CM` (sent BEFORE the PDF to the CM: the PDF takes seconds to hand over), `✍️ CM approved, now with the RE`,
  `⏰ TEST-4 is waiting for your YES`, `⌛ TEST-4 expired: ...`. These lines are never dropped by the rate limit
  (held and sent when the window allows). The requester acting as CM / RE (test phase) gets only the requester line.
Formal Arabic approver texts stay emoji-free. Low-resolution cards and other notes stay in the logs.

All texts are in `zevbot/approvals/texts.py` (owners may edit). To the CM / RE: formal Arabic,
`مهندس <first name>`, no emoji, no "يا", always the pass number; the request is 3 lines plus the PDF:

```
السلام عليكم مهندس <name>
تصريح خروج رقم <n> للاعتماد (<plate>)
هل التصريح معتمد؟
```

Late replies after a pass is finished get `التصريح رقم <n> معتمد مسبقاً، شكراً مهندس <name>.` instead
of an error. Requesters get English or Arabic per profile (`lang` given at registration). Owner notes are
one line in English. Non-approval messages from a pure approver are never sent to the model; the owners
get a one-line note.

## Integration

- `Engine(cfg).create_pass(n, requester_jid, requester_key, draft_path=None, meta=None, lang="en")` is called
  by the gate pass flow right after a draft is built (meta: `plate`, `driver`, `item`, `expired`).
- `glue.register(cfg)` registers `glue.interceptor(event, role, cfg)` with
  `zevbot.hooks.register_interceptor`. It
  returns `None` (not for us) or `{"handled": bool, "actions": [...]}`; `handled` is always true for role
  `approver`. Group chats, own messages and history events are ignored.
- `glue.dispatch(actions, outbox, origin_ts)`: every PDF and every message to someone other than the
  sender goes through the outbox's `approver` recipient class (`enqueue_file` / `enqueue_text|enqueue`
  with `klass=`), replies to the sender through `reply`. An outbox without recipient classes is refused,
  never downgraded. All outbox gates (dry run, kill switch, allow-list...) still apply.

## Admin sign orders (23 Nov)

An owner / admin (role `owner` or `admin` from config) who says "put RE sign", "approve RE", "RE approve", "sign as CM",
"approve as CM" (or the Arabic equivalents) is never refused. Code takes the order before the model
(`Pilot._answer_adminsign`, parser in `zevbot/approvals/adminsign.py`; "CM signed" is a status, not an order):

- the pass is on record (pass number in the order, the replied-to / forwarded PDF's number, or the only open pass):
  `Engine.admin_sign` runs the normal stamping and sending path (`_approve`) and writes `admin_override` to the audit.
  An order before the requester said YES is the go-ahead (company stamp first, the CM is not asked); an expired-licence
  hold is released by the order; RE before CM is allowed (`re_signed_before_cm` in the audit, the CM then signs the RE's copy);
- the pass is not on record (e.g. a pre-migration pass): the signature and date are stamped onto THAT PDF with the same boxes
  and images (`adminsign.sign_loose`), the signed PDF comes back in one card; boxes or image missing: one card says so;
- a forwarded Material Exit Pass PDF with only a status caption gets one card of what was read (pass number from the
  `PASS NO.` text or the stamper's approval log in the PDF metadata, who has signed).

A forwarded message (also a forwarded PDF with a caption) never acts: one "Sign as ...?" card that remembers its PDF, and a
typed or swiped YES within 24 h signs it. When the bridge's row cannot say whether a message was forwarded (no row yet,
no raw_proto, locked database) the bot asks the same way and logs it. An order for CM and RE checks both stages before
signing either.

Non-admin roles keep every existing guard.

## Config (`approvals`)

`enabled`, `store_dir`, `drafts_dir` (default `gatepass.out_dir`), `signatures_dir`, `stamp_image` (file name
inside `signatures_dir`), `mode` (`test`|`live`), `cm_jid`, `re_jid`,
`approvers.cm|re.{jids,name,first_name_ar,signature_file}`, `owners`, `final_to_owners`,
`rejections_to_owners`, `timers.{remind_after_h,owners_after_h,expire_after_h}`,
`expired_licence_policy` (`block`|`warn`), `blocking_docs`, `late_reply_window_h`.

## Not done here

- Pilot wiring is done in `zevbot/approvals/link.py` (see `docs/INTEGRATION.md`): the pilot registers
  `ApprovalsLink.hook` through `zevbot.hooks`, dispatches with SHA-checked copies through the outbox classes
  (`glue.dispatch` stays for the FakeOutbox tests; the pilot uses the link), calls `create_pass` from the one
  hand-off point after `draft_ready`, and ticks the timers on start-up and every 300 s.
- Owner "relay approval" for verbal approvals (audit W7) is not built.
