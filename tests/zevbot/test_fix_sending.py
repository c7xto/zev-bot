"""Messages and replies that got lost: odd reference spellings, messages sent while STOP_BOT is set (M2), replies cut off
by a crash (M6), internal errors with no answer (M7). Synthetic names and references only."""
import contextlib
import sqlite3
from unittest import mock

from zevbot.jobs import ERROR_TEXT, LATE_TEXT, TOO_OLD_TEXT
from zevbot.outbox import FAILURE_TEXT
from zevbot.pilot import Pilot
from zevbot.router import CHAT, DC_LOOKUP, GATEPASS, Router
from zevbot.state import StateStore
from zevbot.approvals import engine as E
from zevbot.gatepass.flow import T as FLOW_T

from tests.zevbot.flow_support import CM, FlowCase
from tests.zevbot.helpers import OWNER, SECOND, T0, FakeResponder, event
from tests.zevbot.test_jobs_inbox import db_ts
from tests.zevbot.test_media_support import FakeInterceptor, MediaCase, make_messages_db
from tests.zevbot.test_no_lost_replies import RestartCase

H = 3600.0


class TestOddSpellingsAreRouted(MediaCase):
    def route(self, text, role="owner", **kw):
        return Router({}, classify=None).route(text, "", role, **kw).intent

    def test_a_bare_odd_spelling_goes_to_the_document_lookup(self):
        for t in ("SD_ELE_0012", "SD\u2013ELE\u20130012", "SD/ELE/0012", "SD-ELE-0012-R1", "SD/ELE/0012-R1",
                  "send me SD\u2013ELE\u20130012", "send me SD_ELE_0012"):
            self.assertEqual(self.route(t), DC_LOOKUP, t)
            self.assertEqual(self.route(t, role="director"), self.route("SD-ELE-0012", role="director"), t)

    def test_dates_plates_and_gate_pass_text_keep_their_route(self):
        for t in ("24/12/2026", "2026-12-24", "24-Dec-2026", "24/MAR/2026", "A/12345", "DXB/A/12345", "50/kg/200",
                  "in/out/0012", "SD/24/12345", "C:/Docs/SD/ELE/0012.pdf", "A:\\Projects\\SD\\ELE\\0012",
                  "https://example.com/SD/ELE/0012"):
            self.assertNotEqual(self.route(t), DC_LOOKUP, t)
        for t in ("Dubai A 12345", "AUH-12-34567", "gate pass for SD_ELE_0012", "truck DXB-A-12345 tomorrow"):
            self.assertEqual(self.route(t), GATEPASS, t)


class StopCase(MediaCase):
    def make(self, fake=None, interceptor=None, roles=None):
        self.db = self.tmp / "messages.db"
        make_messages_db(self.db, [])
        self.fake = fake or FakeResponder("the answer")
        self.store = self.jobstore()
        self.icpt = interceptor
        self.conf = self.mcfg(roles=roles)
        return self.again()

    def again(self):
        """The bot started again on the same databases."""
        p, _ = self.pilot(self.conf, self.fake, jobs=self.store, messages_db=self.db, interceptor=self.icpt)
        return p

    def msg(self, mid, ts, text, sender=OWNER):
        make_messages_db(self.db, [(mid, sender, sender.split("@")[0], text, db_ts(ts), 0, "", "")])

    def settle(self, p):
        self.clock.t += 11
        p.run_ready()


class TestMessagesWhileStopped(StopCase):
    def stop_for(self, p, seconds):
        """STOP_BOT is set, noticed, the process ends, and the bot is started again `seconds` later."""
        self.stop_file.write_text("stop")
        p.pump()
        self.clock.t += seconds
        self.stop_file.unlink()
        p = self.again()
        p.start()
        return p

    def test_a_message_that_arrives_while_stopped_is_answered_after_the_restart(self):
        p = self.make()
        self.assertEqual(p.scan_bridge_db(), 0)
        self.stop_file.write_text("stop")
        self.msg("S1", T0, "still there?")
        self.assertEqual(p.intake(event(mid="S1", content="still there?", ts=T0))["action"], "halted")
        self.assertEqual(p.scan_bridge_db(), 0)                   # the scan must not step over it either
        self.assertEqual(self.fake.calls, [])
        self.stop_file.unlink()
        self.clock.t += 120
        p = self.again()
        p.start()
        p.on_stream_connect()
        self.settle(p)
        self.assertEqual([c[1] for c in self.fake.calls], ["still there?"])
        p.scan_bridge_db()
        p.run_ready()
        self.assertEqual(len(self.fake.calls), 1)                 # once

    def test_hours_old_messages_get_one_note_and_only_recent_ones_an_answer(self):
        p = self.make()
        p.scan_bridge_db()
        for i in range(4):
            self.msg(f"A{i}", T0 + 60 + i * 900, f"old question {i}")
            self.msg(f"B{i}", T0 + 90 + i * 900, f"other old question {i}", SECOND)
        self.msg("A9", T0 + 5 * H - 1200, "recent question")
        p = self.stop_for(p, 5 * H)
        p.on_stream_connect()
        self.settle(p)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertIn("recent question", self.fake.calls[0][1])
        self.assertNotIn("old question", self.fake.calls[0][1])
        self.assertEqual(sum(TOO_OLD_TEXT in t for t in self.dry_texts()), 2)          # one for each sender
        # a second long stop the same day: told again, not silently skipped
        t1 = self.clock.t
        self.msg("A10", t1 + 60, "asked in the second stop")
        p = self.stop_for(p, 3 * H)
        p.on_stream_connect()
        self.settle(p)
        self.assertEqual(sum(TOO_OLD_TEXT in t for t in self.dry_texts()), 3)
        self.assertEqual(len(self.fake.calls), 1)

    def test_an_approvers_old_word_is_not_skipped(self):
        icpt = FakeInterceptor({"handled": True, "status": "ok", "replies": []})
        p = self.make(interceptor=icpt, roles={SECOND: "approver"})
        p.scan_bridge_db()
        self.msg("W1", T0 + 60, "approved", SECOND)
        p = self.stop_for(p, 5 * H)
        p.on_stream_connect()
        self.assertEqual([(e["text"], int(e["ts_epoch"])) for e, _r in icpt.calls], [("approved", int(T0) + 60)])
        self.assertEqual(self.dry_texts(), [])

    def test_an_outage_that_was_not_a_stop_keeps_its_rule(self):
        p = self.make()
        p.scan_bridge_db()
        p.jobs.heartbeat()
        self.msg("D1", T0 + 60, "sent in the outage")
        self.clock.t += 5 * H
        p = self.again()
        p.start()
        p.on_stream_connect()
        self.settle(p)
        self.assertEqual(self.dry_texts(), [f"{LATE_TEXT}\nthe answer"])

    def test_a_second_stop_before_the_first_scan_keeps_the_first_start(self):
        p = self.make()
        p.scan_bridge_db()
        self.msg("F1", T0 + 60, "asked in the first stop")
        p = self.stop_for(p, 3 * H)                               # started again, but stopped before it read anything
        self.msg("F2", self.clock.t + 60, "asked in the second stop")
        p = self.stop_for(p, 3 * H)
        p.on_stream_connect()
        self.settle(p)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.dry_texts(), [TOO_OLD_TEXT])

    def test_a_stop_while_the_model_works_does_not_lose_the_answer(self):
        p = self.make()
        jid = p.intake(event(mid="G1", content="a question"))["job"]
        real = self.fake.answer

        def answer(*a, **k):
            self.stop_file.write_text("stop")
            return real(*a, **k)
        with mock.patch.object(self.fake, "answer", answer):
            p.run_job(p.jobs.claim_next(2))
        self.assertEqual((p.jobs.job(jid)["state"], self.dry_texts()), ("queued", []))
        self.stop_file.unlink()
        p = self.again()
        p.start()
        p.run_ready()
        self.assertEqual(self.dry_texts(), ["the answer"])

    def test_a_job_that_already_acted_is_not_run_again_after_a_stop(self):
        p = self.make()
        jid = p.intake(event(mid="G2", content="a question"))["job"]
        job = p.jobs.claim_next(2)
        events = p.jobs.job_events(jid)
        self.stop_file.write_text("stop")
        p._run_model(job, OWNER, events, [], self.clock(), finish=False)      # the gate pass part of the job ran before
        self.assertEqual(p.jobs.job(jid)["state"], "running")
        with mock.patch.object(p.jobs, "job_events", return_value=events * 2):    # another desk took one of its messages
            p._run_model(job, OWNER, events, [], self.clock())
        self.assertEqual(p.jobs.job(jid)["state"], "done")

    def test_a_stop_taken_back_without_a_restart_ends_there(self):
        p = self.make()
        p.scan_bridge_db()
        self.stop_file.write_text("stop")
        p.pump()
        self.clock.t += 5
        self.stop_file.unlink()
        p.pump()
        p.jobs.heartbeat()
        self.msg("E1", T0 + 600, "sent in a later outage")
        self.clock.t += 5 * H
        p = self.again()
        p.start()
        p.on_stream_connect()
        self.settle(p)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertNotIn(TOO_OLD_TEXT, self.dry_texts())


class TestReplyCutOffByACrash(RestartCase):
    def crash_after_enqueue(self, text="the reply", key="k"):
        cfg = self.live_cfg()
        ob = self.outbox(cfg)
        self.assertEqual(ob.enqueue(OWNER, text, key, self.clock())["status"], "queued")
        return cfg                                                # no flush: the process died here

    def test_it_is_sent_once_after_the_restart(self):
        cfg = self.crash_after_enqueue()
        ob, res = self.restart(cfg)
        self.assertEqual(res["resumed"], 1)
        ob.pump()
        self.assertEqual(self.texts(), ["the reply"])
        self.assertEqual(self.pending_rows(), [])
        ob, res = self.restart(cfg)
        self.assertEqual(res["resumed"], 0)
        ob.pump()
        ob.notify_failures()
        self.assertEqual(self.texts(), ["the reply"])

    def test_a_crash_in_the_retry_is_never_sent_again(self):
        cfg = self.crash_after_enqueue()
        ob, _ = self.restart(cfg)
        self.assertTrue(self.state.mark_sending("k"))             # died right after the commit point
        ob, res = self.restart(cfg)
        self.assertEqual(res["resumed"], 0)
        ob.pump()
        self.assertEqual(self.texts(), [])
        self.assertEqual(self.state.outbox_get("k")["status"], "unknown")

    def test_a_stale_one_is_not_sent_the_sender_gets_the_note(self):
        cfg = self.crash_after_enqueue()
        self.clock.t += 1801
        ob, res = self.restart(cfg)
        self.assertEqual((res["resumed"], res["expired"]), (0, 1))
        ob.pump()
        ob.notify_failures()
        self.assertEqual(self.texts(), [FAILURE_TEXT["en"]])

    def test_a_lost_file_gets_the_note(self):
        self.state.outbox_insert("f", "masked", "queued", "", self.state.hid(OWNER), "file:request")
        ob, _ = self.restart(self.live_cfg())
        ob.notify_failures()
        self.assertEqual(self.texts(), [FAILURE_TEXT["en"]])

    def test_normal_sends_and_refusals_leave_no_text_behind(self):
        ob = self.outbox(self.live_cfg())
        self.assertEqual(self.send_one(ob, key="a")["status"], "sent")
        self.stub.connected = False
        self.assertEqual(self.send_one(ob, key="b")["status"], "blocked")
        self.assertEqual(self.pending_rows(), [])

    def test_a_deleted_text_is_overwritten_in_the_file(self):
        self.assertEqual(self.state.con.execute("PRAGMA secure_delete").fetchone()[0], 1)

    def test_the_send_test_script_leaves_the_running_bots_rows_alone(self):
        import scripts.send_test as ST
        with mock.patch.object(ST, "StateStore", side_effect=SystemExit) as store:
            with self.assertRaises(SystemExit):
                ST.main([], cfg=self.cfg(), bridge=self.client(), out=lambda m: None)
        store.assert_called_once_with(recover=False)

    def test_a_one_time_code_is_never_saved(self):
        ob = self.outbox(self.live_cfg())
        with mock.patch.object(self.state, "pending_put") as put:
            self.assertEqual(ob.send_secret(OWNER, "code 000000", "s", self.clock())["status"], "sent")
        put.assert_not_called()


class TestCrashInAJob(StopCase):
    def test_the_answer_arrives_once_and_the_model_is_not_asked_again(self):
        p = self.make()
        p.intake(event(mid="C1", content="a question"))
        with mock.patch.object(p.outbox, "flush", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                p.run_ready()
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        for _ in range(2):
            p = self.again()
            p.outbox.restore_pending()
            p.start()
            p.run_ready()
        self.assertEqual(self.dry_texts(), ["the answer"])
        self.assertEqual(len(self.fake.calls), 1)


class TestInternalErrors(StopCase):
    def run_failing(self, p):
        try:
            p.run_ready()
        except RuntimeError:
            pass

    def test_a_job_that_fails_sends_one_card(self):
        p = self.make()
        for mid, text, lang in (("J1", "a question", "en"), ("J2", "ما هو وضع المشروع", "ar")):
            jid = p.intake(event(mid=mid, content=text))["job"]
            job = p.jobs.job(jid)
            with mock.patch.object(p, "_run_model", side_effect=RuntimeError):
                self.run_failing(p)
                with self.assertRaises(RuntimeError):
                    p.run_job(job)                                # the same message again: no second card
            p.jobs.finish(job["jid"], "failed", "error")
            self.assertEqual(self.dry_texts()[-1], ERROR_TEXT[lang])
        self.assertEqual(len(self.dry_texts()), 2)

    def test_no_card_when_the_answer_already_went_out(self):
        p = self.make()
        p.intake(event(mid="J3", content="a question"))
        with mock.patch.object(Pilot, "_finish", side_effect=RuntimeError):
            self.run_failing(p)
        self.assertEqual(self.dry_texts(), ["the answer"])

    def test_on_it_is_not_an_answer(self):
        p = self.make()
        p.intake(event(mid="J4", content="a question"))

        def fail(job, sender, *a, **k):
            p._ack(job["jid"], sender)
            raise RuntimeError
        with mock.patch.object(p, "_run_model", side_effect=fail):
            self.run_failing(p)
        self.assertEqual(self.dry_texts()[-1], ERROR_TEXT["en"])

    def test_a_job_cut_off_twice_gets_one_card(self):
        p = self.make()
        p.intake(event(mid="J5", content="a question"))
        for _ in range(2):
            self.assertIsNotNone(p.jobs.claim_next(2))            # the process died while it ran
            p = self.again()
            p.start()
        self.assertEqual(self.dry_texts(), [ERROR_TEXT["en"]])
        self.again().start()
        self.assertEqual(self.dry_texts(), [ERROR_TEXT["en"]])

    def test_answered_in_the_first_try_then_cut_off_twice(self):
        p = self.make()
        p.intake(event(mid="J7", content="a question"))
        with mock.patch.object(p.jobs, "finish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                p.run_ready()                                     # answered, then the process died
        self.clock.t += 60
        p = self.again()
        p.start()
        self.assertIsNotNone(p.jobs.claim_next(2))                # and died again
        self.clock.t += 60
        self.again().start()
        self.assertEqual(self.dry_texts(), ["the answer"])

    def test_a_failing_approvals_check_sends_one_card(self):
        for i, icpt in enumerate((mock.Mock(side_effect=RuntimeError),
                                  FakeInterceptor({"handled": True, "status": "interceptor_error", "replies": []}))):
            p = self.make(interceptor=icpt)
            for _ in range(2):
                p.handle(event(mid=f"I{i}", content="approve 12"))
            self.assertEqual(self.dry_texts(), [ERROR_TEXT["en"]] * (i + 1))
        self.assertEqual(self.fake.calls, [])
        p = self.make(interceptor=mock.Mock(side_effect=RuntimeError), roles={SECOND: "viewer"})
        p.handle(event(chat=SECOND, mid="I9", content="hello"))   # a viewer never gets a reply, so no card either
        self.assertEqual(len(self.dry_texts()), 2)

    def test_an_error_while_the_message_is_taken_in_sends_one_card(self):
        p = self.make()
        with mock.patch.object(p, "_text_desk", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                p.intake(event(mid="K1", content="a question"))
        self.assertEqual(self.dry_texts(), [ERROR_TEXT["en"]])
        p = self.again()
        p.start()
        p.run_ready()
        self.assertEqual(self.dry_texts(), [ERROR_TEXT["en"]])    # told to send it again: not answered on top of that
        self.assertEqual(self.fake.calls, [])

    def test_the_card_follows_the_house_style_and_the_stop_switch(self):
        from zevbot import housestyle as HS
        for text in ERROR_TEXT.values():
            self.assertEqual(HS.problems(text, strict=True), [])
        p = self.make()
        p.intake(event(mid="J6", content="a question"))
        job = p.jobs.jobs("queued")[0]
        with mock.patch.object(p, "_run_job", side_effect=RuntimeError):
            self.stop_file.write_text("stop")
            with self.assertRaises(RuntimeError):
                p.run_job(job)
        self.assertEqual(self.dry_texts(), [])


class TestNoCardAfterTheActionWasDone(FlowCase):
    """The error card must never push someone to do again what already happened (review of 2dc5633)."""
    mode = "live"

    def draft(self):
        self.photo(run=False)
        self.photo(run=False)
        self.say("gate pass, 5 steel bars", step=0)

    def failing(self, target, name, text, who):
        """`text` from `who` while the bookkeeping call `name` fails -> what that person got."""
        self.ensure_mode(who)
        n = self.mark()
        with mock.patch.object(target, name, side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                self.say(text, who=who)
                self.settle()
        return [m for _f, m in self.transcript(who, n)]

    def assert_no_card(self, got):
        self.assertTrue(got)                                      # the person did get the normal answer
        self.assertFalse(set(got) & set(ERROR_TEXT.values()), got)

    def test_the_requesters_yes(self):
        self.draft()
        got = self.failing(self.p.jobs, "mark_event", "YES", OWNER)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)
        self.assert_no_card(got)

    def test_the_cms_ok(self):
        self.draft()
        self.say("YES")
        got = self.failing(self.p.jobs, "mark_event", "ok", CM)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_RE)
        self.assert_no_card(got)

    def test_a_draft_that_was_sent(self):
        self.photo(run=False)
        self.photo(run=False)
        self.assert_no_card(self.failing(self.p.jobs, "finish", "gate pass, 5 steel bars", OWNER))
        self.assertIsNotNone(self.rec(4))

    def test_signed_but_nothing_sent_gets_the_careful_card(self):
        self.draft()
        self.say("YES")
        n = self.mark()
        with mock.patch.object(self.p.approvals, "dispatch", side_effect=sqlite3.OperationalError):
            with contextlib.suppress(sqlite3.OperationalError):
                self.say("ok", who=CM)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_RE)
        got = [m for _f, m in self.transcript(CM, n)]
        self.assertEqual(len(got), 1)
        self.assertIn(got[0], ERROR_TEXT.values())
        self.assertNotIn("Please send it again", got[0])

    def test_a_progress_card_is_no_answer(self):
        self.photo(run=False)

        def step(skey, photos, texts, pdf, lang, say, *a, **k):
            say(FLOW_T(lang, "preparing"))
            raise RuntimeError
        n = self.mark()
        with mock.patch.object(self.p.flow, "step", side_effect=step):
            with self.assertRaises(RuntimeError):
                self.say("gate pass, 5 steel bars")
        self.assertEqual(self.texts(OWNER, n), [FLOW_T("en", "preparing"), ERROR_TEXT["en"]])

    def test_the_card_never_says_to_just_send_it_again(self):
        self.assertIn("check", ERROR_TEXT["en"].lower())
        self.assertNotIn("Please send it again", ERROR_TEXT["en"])
        self.assertIn("التحقق", ERROR_TEXT["ar"])
        self.assertNotIn("يرجى إرسالها", ERROR_TEXT["ar"])


class TestANewRequestWithTheWordSend(FlowCase):
    """A draft waits for the requester's OK, and they write a new request with "send" in it."""
    mode = "live"

    def test_a_text_with_a_plate_is_a_new_request_not_an_attempt_at_ok(self):
        self.photo(run=False)
        self.photo(run=False)
        self.say("gate pass, 5 steel bars", step=0)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        n = self.mark()
        res = self.say("driver will send his licence tomorrow, plate Dubai C 23456, cement 20 bags")
        self.settle()
        got = " ".join(m for _f, m in self.transcript(start=n))
        self.assertNotEqual(res["action"], "intercepted", got)
        self.assertTrue(got)
        self.assertNotIn("reply OK (or EDIT", got)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)       # the waiting draft is untouched
        self.assertNotIn("23456", str(self.rec(4)["meta"]))

    def test_an_attempt_at_ok_with_a_plate_outside_gate_pass_mode_gets_the_reply_ok_line(self):
        self.photo(run=False)
        self.photo(run=False)
        self.say("gate pass, 5 steel bars", step=0)
        self.auto_mode = False                                        # the draft closed the mode, no new /gp
        for text in ("ok send it, plate DUBAI Z 90001", "موافق ارسله لوحة DUBAI Z 90001"):
            with self.subTest(text):
                res = self.say(text)
                self.assertEqual(res["action"], "intercepted")        # never ordinary chat
                self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_an_attempt_at_ok_without_a_plate_still_gets_the_reply_ok_line(self):
        self.photo(run=False)
        self.photo(run=False)
        self.say("gate pass, 5 steel bars", step=0)
        n = self.mark()
        self.say("ok send it")
        self.assertIn("reply OK", " ".join(m for _f, m in self.transcript(start=n)))
