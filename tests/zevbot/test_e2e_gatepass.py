"""End-to-end, fully simulated, gate pass flow v2: stub bridge (live-send mode, every outbox gate runs) -> pilot ->
durable inbox -> router -> deterministic flow -> REAL gate pass service (synthetic registry, OCR, cards) -> draft PDF
with caption -> approvals engine (company stamp, CM / RE signatures, TEST watermark) -> signed PDF back.
No model is involved in any gate pass step. Synthetic ids, registry, photos and signatures only.
"""
from __future__ import annotations

import json
from pathlib import Path

from zevbot import hooks
from zevbot.approvals import engine as E
from zevbot.approvals.stamp import pdf_log
from tests.zevbot.flow_support import CM, RE, FlowCase
from tests.zevbot.helpers import OWNER, SECOND, STRANGER
from tests.zevbot.test_media_support import MediaCase
from tests.zevbot.gp_texts import MATERIAL, PREPARING

H = 3600
# Every PDF caption: the same 4 stacked lines (values in WhatsApp bold), then the stage's own lines.
HEAD_4 = "📄 Pass: *TEST-4*\n🚚 Plate: *DUBAI-Z-90001*\n👤 Driver: *ALPHA TESTER*\n📦 Material: *Wood, 5 logs*"
CAPTION_4 = (HEAD_4 + "\n\n✅ YES — send for approval\n✏️ EDIT — change material, plate or driver\n❌ NO — cancel")
CM_CAPTION_4 = HEAD_4 + "\n🕐 Waiting for CM approval\n\n✅ APPROVE\n❌ REJECT + reason"
RE_CAPTION_4 = HEAD_4 + "\n✍️ CM approved · waiting for RE\n\n✅ APPROVE\n❌ REJECT + reason"
FINAL_4 = HEAD_4 + "\n✅ Approved by CM and RE"
FILE_4 = "Gate Pass TEST-4 - DUBAI-Z-90001 - {}.pdf"

# The exact transcript a requester sees in the test phase (the owner is requester, CM and RE).
SAMPLE_TRANSCRIPT = [
    ("", MATERIAL),
    ("", PREPARING),
    (FILE_4.format("Draft"), CAPTION_4),
    ("", "📤 TEST-4 sent to the CM"),               # I12: the one line first, the PDF after
    (FILE_4.format("For CM"), CM_CAPTION_4),
    (FILE_4.format("For RE"), RE_CAPTION_4),
    ("", "✍️ CM approved, now with the RE"),
    (FILE_4.format("Approved"), FINAL_4),
]


class TestE2ETestMode(FlowCase):
    """Phone test sequence: 2 photos -> material question -> 'Wood, 5 logs' -> ONE PDF with caption -> YES ->
    CM APPROVE -> RE ok -> the signed PDF. The owner plays CM and RE."""

    def test_photos_material_pdf_yes_cm_re_final(self):
        self.assertIn(self.p.approvals.hook, hooks.interceptors())
        self.photo(run=False)
        self.photo(run=False)
        self.settle()
        self.say("Wood, 5 logs")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)
        self.say("APPROVE")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_RE)
        self.clock.t += 61       # the owner is requester and RE: a plain "ok" counts at the RE stage after 60 s
        self.say("ok")           # (sooner it needs "RE ok"; see test_self_approval_guard)
        r = self.rec(4)
        self.assertEqual(r["state"], E.DONE)
        self.assertEqual([e["role"] for e in pdf_log(r["files"]["final"])], ["company_stamp", "cm", "re"])
        self.assertEqual(self.transcript(full=True), SAMPLE_TRANSCRIPT)
        self.assertEqual(self.model.calls, [], "no gate pass step reaches the model")
        self.assertEqual(self.llm.prompts, [], "no classification needed: every step was decided by code")
        self.assertEqual(self.transcript(SECOND), [], "nothing to the second owner (final_to_owners off)")
        for _f, text in self.transcript():
            self.assertNotIn("مهندس", text)
        # the draft went to the requester from the job's own folder
        draft = next(b for b in self.sends() if (b.get("media_path") or "").endswith(FILE_4.format("Draft")))
        self.assertIn("/job-", draft["media_path"].replace("\\", "/"))

    def test_two_photos_one_album_one_question_more_photos_silent(self):
        self.photo(run=False)
        self.photo(run=False)
        self.settle()
        self.photo()
        self.photo()
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("Steel bars 5")
        side = json.loads((Path(self.gp.out_dir) / self.model.sender_key(OWNER) / "TEST-4.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(side["items"], ["Steel Bars: 5"])
        self.assertEqual([f for f, _ in self.transcript() if f], ["TEST-4.pdf"])

    def test_reject_with_reason(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        mark = self.mark()
        self.say("REJECT wrong truck")
        self.assertEqual(self.rec(4)["state"], E.REJECTED)
        self.assertEqual(self.texts(start=mark), [HEAD_4.replace("Wood, 5 logs", "Wood 5 logs")
                                                  + "\n❌ Rejected by CM: wrong truck"])


class TestE2ELiveMode(FlowCase):
    """Separate CM / RE (live mode): wrong people cannot sign, reminders, restart with a late reply, licence hold."""
    mode = "live"

    def test_full_flow(self):
        self.photo(run=False)
        self.photo(run=False)
        self.say("gate pass, 5 steel bars", step=0)   # photos + material in one batch: no question
        self.assertEqual(self.transcript()[:2], [("", PREPARING),
                                                 ("TEST-4.pdf", CAPTION_4.replace("Wood, 5 logs", "5 Steel bars"))])
        self.assertEqual(self.transcript(CM) + self.transcript(RE), [])
        mark = self.mark()
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)
        cm_got = self.transcript(CM, mark)            # a live CM who has not written yet: formal Arabic
        self.assertEqual([f for f, _ in cm_got], [FILE_4.format("For CM")])
        self.assertIn("مهندس سامر", cm_got[0][1])
        self.assertEqual(self.texts(OWNER, mark), ["📤 TEST-4 sent to the CM"])
        # wrong people: a stranger is dropped, the RE cannot sign a pass waiting on the CM
        self.assertEqual(self.say("APPROVE 4", who=STRANGER)["action"], "drop")
        self.say("APPROVE 4", who=RE)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)
        mark = self.mark()
        self.say("APPROVE", who=CM)                  # no number: the only pass waiting on the CM
        self.assertEqual(self.rec(4)["state"], E.AWAIT_RE)
        self.assertEqual(len(self.texts(CM, mark)), 1)
        self.assertIn("مهندس سامر", self.texts(CM, mark)[0], "a bare APPROVE says nothing about language")
        self.assertEqual(self.texts(OWNER, mark), ["✍️ CM approved, now with the RE"])
        self.assertEqual([f for f, _ in self.transcript(RE, mark)], [FILE_4.format("For RE")])
        sent_re = self.rec(4)["sent"]["re"]
        # reminder after 2 h: one line with the pass, once
        self.clock.t = sent_re + 2 * H + 60
        mark = self.mark()
        self.p.tick()
        self.p.tick()
        self.assertEqual([f for f, _ in self.transcript(RE, mark)], [FILE_4.format("For RE")])
        # PC off 3 h; the RE wrote 'ok' 10 min into the gap; delivered after the restart, it counts
        self.p.jobs.heartbeat()
        off_at = self.clock.t
        self.clock.t = off_at + 3 * H
        self.p.start()
        mark = self.mark()
        self.say("ok", who=RE, ts=off_at + 600)
        r = self.rec(4)
        self.assertEqual(r["state"], E.DONE)
        self.assertEqual(r["approved"]["re"]["at"], off_at + 600)
        self.assertEqual(self.transcript(OWNER, mark), [(FILE_4.format("Approved"),
                                                         FINAL_4.replace("Wood, 5 logs", "5 Steel bars"))])
        self.assertEqual(self.model.calls, [])

    def test_expired_licence_is_held_until_owner_override(self):
        self.photo(plate_text=None, caption="gate pass, scrap, plate AJMAN B 90004")
        self.assertIn("licence", self.rec(4)["meta"]["expired"])
        draft = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("⚠️ Licence expired: owner must OVERRIDE 4", draft)
        pings = [m for _, m in self.transcript(SECOND) if "OVERRIDE 4" in m]
        self.assertEqual(len(pings), 1, "the owners are pinged once, when the draft is made")
        mark = self.mark()
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(self.transcript(SECOND, mark), [], "and not again at YES")
        self.assertEqual(self.transcript(CM, mark), [], "held: nothing goes to the CM")
        self.say("OVERRIDE 4", who=SECOND)
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)

    def test_english_writing_cm_never_gets_arabic(self):
        self.say("hello", who=CM)                    # the CM writes English once
        self.photo(caption="gate pass, Wood 5 logs")
        mark = self.mark()
        self.say("YES")
        for f, text in self.transcript(CM, mark):
            self.assertNotIn("مهندس", text)
            self.assertIsNone(E.ARABIC_RX.search(text), text)


class TestConfigExample(MediaCase):
    def test_example_is_json_with_every_section(self):
        from zevbot.config import REPO
        cfg = json.loads((REPO / "config.example.json").read_text(encoding="utf-8"))
        for key in ("roles", "people", "profiles", "media", "jobs", "inbox", "files", "gatepass", "approvals", "router"):
            self.assertIn(key, cfg)
        self.assertFalse(cfg["approvals"]["enabled"])
        self.assertNotEqual(cfg["gatepass"]["work_dir"], cfg["paths"]["work_dir"])
        approvers = cfg["approvals"]["approvers"]
        for r in ("cm", "re"):
            for j in approvers[r]["jids"]:
                self.assertEqual(cfg["roles"][j], "approver")
                self.assertIn(j, cfg["files"]["approver"]["recipients"])

