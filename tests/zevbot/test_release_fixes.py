"""v1.0 release fixes at pilot level: burst replies held and pumped, the failure note, a material text sent
just before the album photos, no second model call after a power cut between send and job finish."""
from zevbot.gatepass.flow import TEXTS as GP_TEXTS
from zevbot.outbox import FAILURE_TEXT

from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND, FakeResponder, event
from tests.zevbot.test_media_support import MediaCase

T = GP_TEXTS["en"]


class TestMaterialBeforeAlbum(FlowCase):
    def test_material_text_then_album_is_one_request_without_question(self):
        self.p.intake(event(chat=OWNER, mid="TM1", content="Wood, 5 logs", ts=self.clock.t - 1))
        for _ in range(3):                                   # the album lands right after the text
            self.photo(run=False)
        self.settle()
        texts = self.texts(OWNER)
        self.assertNotIn(T["material"], texts)
        self.assertEqual(texts.count(T["preparing"]), 1)
        self.assertEqual(len([f for f, _ in self.transcript(OWNER) if f.endswith(".pdf")]), 1)
        self.assertEqual(self.model.calls, [])               # the model never sees the gate pass

    def test_material_text_arriving_mid_album_keeps_the_album_together(self):
        self.photo(run=False)
        self.photo(run=False)
        self.p.intake(event(chat=OWNER, mid="TM3", content="Wood, 5 logs", ts=self.clock.t - 1))   # closes the batch
        self.photo(run=False)                                # the rest of the album still joins the queued job
        self.photo(run=False)
        self.settle()
        self.assertNotIn(T["material"], self.texts(OWNER))
        self.assertEqual(len([f for f, _ in self.transcript(OWNER) if f.endswith(".pdf")]), 1)
        self.assertEqual(len(self.p.jobs.jobs()), 1)

    def test_eleven_photos_trickling_in_are_one_job(self):
        for _ in range(11):                                  # one per second, like the owner's live album
            self.photo(run=False)
        self.settle()
        self.assertEqual(len(self.p.jobs.jobs()), 1)
        self.assertEqual(self.texts(OWNER), [T["material"]])

    def test_album_window_is_capped(self):
        js = self.p.jobs
        jids = set()
        for i in range(12):                                  # a photo every 2.5 s for 30 s
            eid = js.add_event(f"cap{i}", "skey", "dm", "media", f"c{i}", "image", "", self.clock.t)
            jids.add(js.assign(eid, 3.0, media_extend_s=3.0, media_cap_s=20.0))
            self.clock.t += 2.5
        self.assertEqual(len(jids), 2)                       # 20 s cap: a second job after that

    def test_questions_and_approval_words_are_not_held(self):
        for i, text in enumerate(["is quillcell submitted?", "hello", "yes 4"]):
            res = self.p.intake(event(chat=OWNER, mid=f"Q{i}", content=text, ts=self.clock.t - 1))
            if res["action"] == "queued":
                self.assertEqual(self.p.jobs.job(res["job"])["batch_until"], 0.0, text)

    def test_text_while_a_request_is_open_is_not_held(self):
        self.photo()                                         # photos only -> request open, material asked
        self.assertIn(T["material"], self.texts(OWNER))
        res = self.p.intake(event(chat=OWNER, mid="TM2", content="Steel pipes, 20 pcs", ts=self.clock.t - 1))
        self.assertEqual(self.p.jobs.job(res["job"])["batch_until"], 0.0)


class TestPilotPumpAndNotes(MediaCase):
    def test_burst_over_the_rate_limit_is_answered_later(self):
        cfg = self.mcfg(live=True, rate_limit={"max": 2, "window_s": 60, "per_recipient_max": 1})
        resp = FakeResponder()
        p, ob = self.pilot(cfg, resp)
        for i in range(3):
            p.intake(event(chat=OWNER, mid=f"B{i}", content=f"question {i}", ts=self.clock.t - 1))
        p.intake(event(chat=SECOND, mid="B9", content="other question", ts=self.clock.t - 1))
        p.run_ready()
        self.assertEqual(len(self.mstub.sends), 2)          # one each: the per-person limit holds OWNER's rest
        for _ in range(3):
            self.clock.t += 61
            p.pump()                                         # the worker tick
        self.assertEqual(len(self.mstub.sends), 4)
        self.assertEqual(len(resp.calls), 4)
        self.assertEqual(ob.deferred, [])

    def test_failed_reply_gets_one_note_in_sender_language(self):
        cfg = self.mcfg(live=True)
        p, ob = self.pilot(cfg, FakeResponder(reply="جواب"))
        self.mstub.send_status = 500
        p.intake(event(chat=OWNER, mid="F1", content="شو صار على الكويلسل", ts=self.clock.t - 1))
        p.run_ready()
        self.mstub.send_status = 200
        self.clock.t += 11
        p.pump()
        p.pump()
        notes = [s["body"]["message"] for s in self.mstub.sends if s["body"]["message"] in FAILURE_TEXT.values()]
        self.assertEqual(notes, [FAILURE_TEXT["ar"]])


class TestNoSecondModelCall(MediaCase):
    def test_power_cut_between_send_and_finish(self):
        cfg = self.mcfg(live=True)
        r1 = FakeResponder()
        store = self.jobstore("inbox.db")
        p1, _ = self.pilot(cfg, r1, jobs=store)
        ev = event(chat=OWNER, mid="PC1", content="question before the cut", ts=self.clock.t - 1)
        p1.intake(ev)
        job = store.claim_next(2)

        class PowerCut(Exception):
            pass

        def cut(*a, **k):
            raise PowerCut()
        p1._finish = cut
        with self.assertRaises(PowerCut):
            p1.run_job(job)
        store.close()
        self.stores.remove(store)
        self.assertEqual(len(self.mstub.sends), 1)
        r2 = FakeResponder()
        store2 = self.jobstore("inbox.db")
        p2, _ = self.pilot(cfg, r2, jobs=store2)
        p2.start()
        p2.run_ready()
        p2.intake(ev)                                        # the stream replays it: dropped
        p2.run_ready()
        self.assertEqual(r2.calls, [])                       # quota not spent twice
        self.assertEqual(len(self.mstub.sends), 1)           # nothing resent
        self.assertEqual(store2.job(job["jid"])["state"], "done")
        self.assertEqual(store2.job(job["jid"])["reason"], "already_replied")
