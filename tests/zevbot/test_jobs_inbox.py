"""Durable inbox, job worker, catch-up after downtime, SSE-gap safety net, acknowledgements.
Offline: loopback stubs, a stub bridge messages.db, synthetic ids/text/bytes, fake responders."""
from __future__ import annotations

import threading
import time
from datetime import datetime

from zevbot.bridge import BridgeClient, BridgeError, EventStream
from zevbot.jobs import ACK_TEXT, LATE_TEXT, TOO_OLD_TEXT
from zevbot.responder import UNAVAILABLE_TEXT
from tests.zevbot.helpers import OWNER, SECOND, STRANGER, T0, TZ, FakeResponder, event, raw_event
from tests.zevbot.test_media_support import JPG, FakeInterceptor, MediaCase, make_messages_db

H = 3600


class SlowResponder(FakeResponder):
    def __init__(self, delay, reply="Done."):
        super().__init__(reply)
        self.delay = delay

    def answer(self, sender_jid, text):
        time.sleep(self.delay)
        return super().answer(sender_jid, text)


def db_ts(epoch: float) -> str:
    """mattn/go-sqlite3 time.Time text format."""
    return datetime.fromtimestamp(epoch, TZ).strftime("%Y-%m-%d %H:%M:%S") + ".123456789+04:00"


class TestJobStore(MediaCase):
    def test_one_running_job_per_sender_and_global_cap(self):
        js = self.jobstore()
        for i, sender in enumerate((OWNER, OWNER, SECOND, STRANGER)):
            eid = js.add_event(f"k{i}", self.state.hid(sender), "dm", "text", f"m{i}", "", "t", T0 - 10 + i)
            js.assign(eid, 0.0)
        a = js.claim_next(2)
        b = js.claim_next(2)
        self.assertEqual({a["sender_key"], b["sender_key"]}, {self.state.hid(OWNER), self.state.hid(SECOND)})
        self.assertIsNone(js.claim_next(2))                          # cap reached
        js.finish(b["jid"], "done")
        c = js.claim_next(2)
        self.assertEqual(c["sender_key"], self.state.hid(STRANGER))  # OWNER's second job waits for the first
        js.finish(a["jid"], "done")
        js.finish(c["jid"], "done")
        self.assertEqual(js.claim_next(2)["sender_key"], self.state.hid(OWNER))
        self.assertIsNone(js.add_event("k0", "x", "dm", "text", "m0", "", "t", T0))  # never persisted twice
        self.assertTrue(js.set_acked(a["jid"]))
        self.assertFalse(js.set_acked(a["jid"]))

    def test_recover_requeues_interrupted_and_expires_only_past_hard_limit(self):
        js = self.jobstore()
        e1 = js.add_event("a", "s1", "dm", "text", "m1", "", "secret text", T0 - 20 * 86400)
        e2 = js.add_event("b", "s2", "dm", "text", "m2", "", "t", T0 - 5 * 3600)
        j1, j2 = js.assign(e1, 0), js.assign(e2, 0)
        js.claim_next(5)
        self.assertEqual(js.recover(14 * 86400), ["s1"])
        self.assertEqual(js.job(j1)["state"], "expired")
        self.assertEqual(js.job(j2)["state"], "queued")              # 5 h old: kept and processed
        self.assertEqual(js.job_events(j1)[0]["text"], "")           # text purged once the job ended


class TestDurableInbox(MediaCase):
    def test_crash_and_restart_processes_each_event_once(self):
        cfg = self.mcfg()
        fake1 = FakeResponder("first run")
        store1 = self.jobstore()
        p1, _ = self.pilot(cfg, fake1, jobs=store1)
        evs = [event(mid="c1", content="one"), event(chat=SECOND, mid="c2", content="two"),
               event(mid="c3", content="three")]
        self.assertEqual([p1.intake(e)["action"] for e in evs], ["queued"] * 3)
        p1.run_job(store1.claim_next(5))                             # c1 done
        store1.claim_next(5)                                         # c2 claimed: crash before it ran
        store1.close()                                               # power cut

        fake2 = FakeResponder("after restart")
        store2 = self.jobstore()
        p2, _ = self.pilot(cfg, fake2, jobs=store2)
        p2.start()
        p2.run_ready()
        self.assertEqual(fake1.calls, [(OWNER, "one")])
        self.assertEqual(sorted(fake2.calls), sorted([(SECOND, "two"), (OWNER, "three")]))
        keys = [d["idempotency_key"] for d in self.dry()]
        self.assertEqual(len(keys), 3)
        self.assertEqual(len(set(keys)), 3)
        for e in evs:                                                # the stream or db replays them
            self.assertEqual(p2.handle(e)["action"], "drop")
        p2.start()
        self.assertEqual(p2.run_ready(), {})
        self.assertEqual(len(fake2.calls), 2)
        self.assertEqual(store2.counts()["done"], 3)

    def test_events_persisted_before_processing(self):
        p, _ = self.pilot(self.mcfg(), FakeResponder())
        res = p.intake(event(mid="p1", content="hello"))
        evs = p.jobs.job_events(res["job"])
        self.assertEqual([(e["message_id"], e["text"], e["state"]) for e in evs], [("p1", "hello", "assigned")])
        self.assertNotIn("0000", evs[0]["sender_key"])               # keyed hash, never the number


class TestCatchUp(MediaCase):
    def down_then_start(self, p, hours=3):
        self.clock.t = T0 - hours * H
        p.jobs.heartbeat()
        self.clock.t = T0
        p.start()

    def test_model_apology_removed_so_only_one_apology(self):
        fake = FakeResponder("Sorry for the delay, I was offline. Gate pass draft is ready.")
        p, _ = self.pilot(self.mcfg(), fake)
        self.down_then_start(p)
        p.intake(event(mid="L1", content="need a gate pass", ts=T0 - 2 * H))
        self.clock.t += 11
        p.run_ready()
        self.assertIn("Any apology for the delay is added by the system", fake.calls[0][1])
        self.assertEqual(self.dry_texts()[-1], f"{LATE_TEXT}\nGate pass draft is ready.")
        sent = self.dry_texts()[-1].lower()
        self.assertEqual(sent.count("sorry"), 1)

    def test_strip_late_apology(self):
        from zevbot.jobs import strip_late_apology as s
        self.assertEqual(s("Sorry for the late reply! Here it is."), "Here it is.")
        self.assertEqual(s("Apologies, I was offline.\nPass 12 is ready."), "Pass 12 is ready.")
        self.assertEqual(s("عذراً على التأخير. التصريح جاهز."), "التصريح جاهز.")
        self.assertEqual(s("Sorry, which truck? Pass 3 is late."), "Sorry, which truck? Pass 3 is late.")
        self.assertEqual(s("Sorry, which plate?"), "Sorry, which plate?")      # not about being late
        self.assertEqual(s("Line one.\n\nLine two."), "Line one.\n\nLine two.")

    def test_three_hour_gap_texts_and_photos_one_job_with_sent_at_and_one_apology(self):
        fake = FakeResponder("Gate pass draft is ready.")
        p, _ = self.pilot(self.mcfg(), fake)
        self.down_then_start(p)
        base = T0 - 3 * H
        for mid in ("P1", "P2", "P3"):
            self.mstub.add(mid, OWNER, JPG, "image/jpeg", "image", f"image_{mid}.jpg")
        burst = [event(mid="T1", content="need a gate pass", ts=base + 60),
                 event(mid="P1", media="image", ts=base + 120), event(mid="P2", media="image", ts=base + 150),
                 event(mid="P3", media="image", ts=base + 180),
                 event(mid="T2", content="blue truck, steel pipes", ts=base + 200)]
        jobs = {p.intake(e)["job"] for e in burst}
        self.assertEqual(len(jobs), 1)
        self.assertEqual(p.run_ready(), {})                          # settling: more may still arrive
        self.clock.t += 11
        out = p.run_ready()
        self.assertEqual(len(out), 1)
        res = list(out.values())[0]
        self.assertEqual(len(fake.calls), 1)
        text = fake.calls[0][1]
        hhmm = datetime.fromtimestamp(base + 60).strftime("%H:%M")
        self.assertIn("sent_at=" + datetime.fromtimestamp(base + 60).strftime("%Y-%m-%d %H:%M"), text)
        self.assertIn(f"delay_minutes={res['delay_minutes']}", text)
        self.assertGreaterEqual(res["delay_minutes"], 179)
        self.assertEqual(res["sent_at"], base + 60)
        self.assertIn(f"[{hhmm}] need a gate pass", text)
        self.assertIn("blue truck, steel pipes", text)
        self.assertIn("3 photo(s)", text)
        self.assertEqual(self.dry_texts(), [ACK_TEXT, f"{LATE_TEXT}\nGate pass draft is ready."])
        # a later separate missed request in the same catch-up: no second apology
        p.intake(event(mid="T3", content="also the access pass", ts=T0 - H))
        self.clock.t += 11
        p.run_ready()
        self.assertEqual(self.dry_texts()[-1], "Gate pass draft is ready.")
        self.assertEqual(sum(t.startswith(LATE_TEXT) for t in self.dry_texts()), 1)

    def test_without_catchup_old_message_of_site_staff_is_stale(self):
        fake = FakeResponder()
        p, _ = self.pilot(self.mcfg(), fake)
        self.assertEqual(p.handle(event(chat=SECOND, mid="old", ts=T0 - 3 * H))["reason"], "stale")
        self.assertEqual(fake.calls, [])

    def test_catchup_after_reconnect_too(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.mcfg(), fake)
        p.on_stream_disconnect()
        self.clock.t += 40
        p.on_stream_connect()
        self.assertTrue(p.jobs.was_down(T0 + 20))
        p.intake(event(mid="r1", content="sent during the gap", ts=T0 - 2 * H))
        self.clock.t += 11
        p.run_ready()
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("delay_minutes=", fake.calls[0][1])

    def test_past_hard_limit_skipped_with_one_note(self):
        fake = FakeResponder()
        p, _ = self.pilot(self.mcfg(), fake)
        self.down_then_start(p, hours=24 * 20)
        r1 = p.handle(event(mid="v1", content="ancient", ts=T0 - 15 * 86400))
        r2 = p.handle(event(mid="v2", content="ancient too", ts=T0 - 15 * 86400 + 60))
        self.assertEqual((r1["action"], r1["reason"]), ("missed", "notice_sent"))
        self.assertEqual((r2["action"], r2["reason"]), ("missed", "notice_rate_limited"))
        self.assertEqual(self.dry_texts(), [TOO_OLD_TEXT])
        self.assertEqual(fake.calls, [])

    def test_late_approver_words_go_to_interceptor_with_original_time(self):
        fake, icpt = FakeResponder(), FakeInterceptor()
        p, _ = self.pilot(self.mcfg(roles={SECOND: "approver"}), fake, interceptor=icpt)
        self.down_then_start(p)
        res = p.handle(event(chat=SECOND, mid="ap", content="approved", ts=T0 - 2 * H))
        self.assertEqual(res["action"], "intercepted")
        self.assertEqual(len(icpt.calls), 1)
        ev, role = icpt.calls[0]
        self.assertEqual((ev["ts_epoch"], ev["text"], ev["while_down"], role), (T0 - 2 * H, "approved", True, "approver"))
        self.clock.t += 60
        p.run_ready()
        self.assertEqual(fake.calls, [])

    def test_handled_interceptor_replies_still_pass_outbox_gates(self):
        icpt = FakeInterceptor({"handled": True, "status": "approval_recorded",
                                "replies": [{"text": "Thank you, noted."},
                                            {"to": STRANGER, "text": "leak"}]})
        fake = FakeResponder()
        p, _ = self.pilot(self.mcfg(roles={SECOND: "approver"}), fake, interceptor=icpt)
        res = p.handle(event(chat=SECOND, mid="ap2", content="approved"))
        self.assertEqual((res["action"], res["reason"], res["refused"]),
                         ("intercepted", "approval_recorded", ["recipient_not_allowed"]))
        self.assertEqual([d["payload"]["message"] for d in self.dry()], ["Thank you, noted."])
        self.assertEqual(fake.calls, [])

    def test_silent_status_sends_nothing(self):
        p, _ = self.pilot(self.mcfg(unavailable_note=True), FakeResponder(status="role_no_model"))
        self.assertEqual(p.handle(event(mid="sil"))["action"], "silent")
        self.assertEqual(self.dry(), [])


class TestGapSafetyNet(MediaCase):
    def test_finds_message_the_stream_missed_without_double_processing(self):
        db = make_messages_db(self.tmp / "messages.db", [
            ("M1", OWNER, "000000000001", "seen on stream", db_ts(T0 - 30), 0, "", ""),
            ("M2", OWNER, "000000000001", "missed by stream", db_ts(T0 - 20), 0, "", ""),
            ("M0", OWNER, "000000000001", "our own send", db_ts(T0 - 10), 1, "", ""),
            ("X1", STRANGER, "000000000099", "stranger", db_ts(T0 - 10), 0, "", ""),
            ("G1", "120363000000000009@g.us", "000000000001", "group", db_ts(T0 - 10), 0, "", ""),
        ])
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.mcfg(), fake, messages_db=db)
        p.handle(event(mid="M1", content="seen on stream", ts=T0 - 30))
        self.assertEqual(p.scan_bridge_db(), 1)
        p.run_ready()
        self.assertEqual(fake.calls, [(OWNER, "seen on stream"), (OWNER, "missed by stream")])
        self.assertEqual(p.scan_bridge_db(), 0)                      # cursor: nothing new
        make_messages_db(db, [("M2", OWNER, "000000000001", "missed by stream", db_ts(T0 - 20), 0, "", "")])
        self.assertEqual(p.scan_bridge_db(), 0)                      # re-stored row: deduped by id
        make_messages_db(db, [("M4", OWNER, "000000000001", "during reconnect", db_ts(T0 + 5), 0, "", "")])
        p.on_stream_disconnect()
        self.clock.t += 30
        p.on_stream_connect()                                        # reconnect triggers a scan
        p.run_ready()
        self.assertEqual([c[1] for c in fake.calls][-1], "during reconnect")
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual(len(self.dry()), 3)

    def test_db_opened_read_only_and_missing_db_is_harmless(self):
        p, _ = self.pilot(self.mcfg(), FakeResponder(), messages_db=self.tmp / "absent.db")
        self.assertEqual(p.scan_bridge_db(), 0)
        self.assertFalse((self.tmp / "absent.db").exists())

    def test_stream_hooks_fire_on_every_connect(self):
        self.stub.stream_batches = [[raw_event(mid="s1")], [raw_event(mid="s2")]]
        seen, conn, disc = [], [], []
        stream = EventStream(BridgeClient("127.0.0.1", self.stub.port), lambda ev: seen.append(ev["message_id"]),
                             backoff=(0,), on_connect=lambda: conn.append(1), on_disconnect=lambda: disc.append(1))
        stream.run(threading.Event(), max_connects=2)
        self.assertEqual((seen, len(conn)), (["s1", "s2"], 2))
        self.assertGreaterEqual(len(disc), 1)


class TestAckAndTimeout(MediaCase):
    def test_ack_once_for_long_job_and_rate_limited(self):
        p, _ = self.pilot(self.mcfg(jobs={"ack_after_s": 0.05}), SlowResponder(0.4, "Long answer."))
        p.handle(event(mid="L1", content="big question"))
        self.assertEqual(self.dry_texts(), [ACK_TEXT, "Long answer."])
        p.handle(event(mid="L2", content="another big one"))
        self.assertEqual(self.dry_texts(), [ACK_TEXT, "Long answer.", "Long answer."])  # rate limited
        p2, _ = self.pilot(self.mcfg(jobs={"ack_after_s": 5}), FakeResponder("Quick."))
        p2.handle(event(mid="Q1", content="quick one"))
        self.assertEqual(self.dry_texts()[-1], "Quick.")
        self.assertEqual(self.dry_texts().count(ACK_TEXT), 1)

    def test_job_timeout_fails_job_with_fixed_note(self):
        p, _ = self.pilot(self.mcfg(jobs={"timeout_s": 1, "timeout_grace_s": 0}), SlowResponder(1.6))
        res = p.handle(event(mid="hang", content="q"))
        self.assertEqual(res["reason"], "job_timeout")
        self.assertEqual(self.dry_texts(), [UNAVAILABLE_TEXT])
        self.assertEqual(p.jobs.jobs()[0]["state"], "failed")

    def test_attachment_jobs_get_the_long_timeout(self):
        seen = []
        p, _ = self.pilot(self.mcfg(media={"album_window_s": 0}, jobs={"timeout_s": 90,
                                                                        "attachment_timeout_s": 300}), None)
        p.responder_factory = lambda t: seen.append(t) or FakeResponder("ok")
        self.mstub.add("I1", OWNER, JPG, "image/jpeg", "image", "image_1.jpg")
        p.handle(event(mid="I1", media="image"))
        p.handle(event(mid="T1", content="text"))
        self.assertEqual(seen, [300.0, 90.0])


class TestWaitForBridge(MediaCase):
    def test_waits_with_backoff_until_connected_never_asks_for_qr(self):
        class FakeBridge:
            def __init__(self):
                self.seq = [BridgeError("health_unreachable:URLError"), {"connected": False, "logged_in": True},
                            {"connected": True, "logged_in": True}]
                self.calls = 0

            def health(self):
                self.calls += 1
                v = self.seq.pop(0)
                if isinstance(v, Exception):
                    raise v
                return v

        fb = FakeBridge()
        p, _ = self.pilot(self.mcfg(), FakeResponder())
        p.bridge = fb
        self.assertTrue(p.wait_for_bridge(threading.Event(), backoff=(0.01,)))
        self.assertEqual(fb.calls, 3)
        self.assertFalse(hasattr(fb, "qr_png"))
        stop = threading.Event()
        stop.set()
        self.assertFalse(p.wait_for_bridge(stop))
        self.stop_file.write_text("stop")
        self.assertFalse(p.wait_for_bridge(threading.Event(), backoff=(0.01,)))
