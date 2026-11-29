"""No lost replies (#6, #7, I17): held replies survive a restart and are never sent twice; replies blocked by a
down bridge get the 'may not have arrived' note; the daily cap tells the owner once per window, inside the cap."""
import sqlite3

from zevbot.outbox import FAILURE_TEXT, Outbox, cap_notice_text
from zevbot.state import StateStore

from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_outbox import OutboxCase

HELD = {"rate_limit": {"max": 1, "window_s": 60}}


class RestartCase(OutboxCase):
    def restart(self, cfg, restore=True):
        """A pilot restart: a new StateStore (startup recovery) and a new Outbox, then restore_pending()."""
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        ob = self.outbox(cfg)
        res = ob.restore_pending() if restore else None
        return ob, res

    def texts(self, to=None):
        return [x["body"]["message"] for x in self.stub.sends if to is None or x["body"]["recipient"] == to]

    def pending_rows(self):
        con = sqlite3.connect(str(self.tmp / "state.db"))
        try:
            return con.execute("SELECT key, recipient_key, text FROM pending").fetchall()
        finally:
            con.close()


class TestHeldRepliesSurviveRestart(RestartCase):
    def test_held_reply_is_resent_once_after_restart(self):
        cfg = self.live_cfg(**HELD)
        ob = self.outbox(cfg)
        self.assertEqual(self.send_one(ob, key="a", text="first")["status"], "sent")
        self.assertEqual(self.send_one(ob, key="b", text="second")["status"], "deferred")
        self.assertEqual(len(self.pending_rows()), 1)
        ob, res = self.restart(cfg)
        self.assertEqual(res, {"resumed": 1, "expired": 0, "dropped": 0})
        self.assertEqual(self.state.outbox_get("b")["status"], "deferred")
        self.clock.t += 61
        ob.pump()
        self.assertEqual(self.texts(OWNER), ["first", "second"])
        self.assertEqual(self.state.outbox_get("b")["status"], "sent")
        self.assertEqual(self.pending_rows(), [])                  # the text is gone once it was handed over
        ob, res = self.restart(cfg)                                # a second restart resends nothing
        self.assertEqual(res["resumed"], 0)
        self.clock.t += 61
        ob.pump()
        self.assertEqual(self.texts(OWNER), ["first", "second"])
        self.assertEqual(self.send_one(ob, key="b", text="second")["reason"], "duplicate_key")

    def test_crash_after_the_commit_point_is_never_resent(self):
        cfg = self.live_cfg(**HELD)
        ob = self.outbox(cfg)
        self.send_one(ob, key="a")
        self.send_one(ob, key="b")
        self.state.mark_sending("b")                               # crash right after the commit point
        self.assertEqual(self.pending_rows(), [])                  # same transaction as 'sending'
        ob, res = self.restart(cfg)
        self.assertEqual(res["resumed"], 0)
        self.assertEqual(self.state.outbox_get("b")["status"], "unknown")
        self.clock.t += 61
        ob.pump()
        self.assertEqual(len(self.stub.sends), 1)

    def test_too_old_after_restart_gets_the_note_instead(self):
        cfg = self.live_cfg(**HELD)
        ob = self.outbox(cfg)
        self.send_one(ob, key="a", text="first")
        self.send_one(ob, key="b", text="second")
        self.clock.t += 1801                                       # held_max_age_s (default 1800) passed
        ob, res = self.restart(cfg)
        self.assertEqual(res["expired"], 1)
        row = self.state.outbox_get("b")
        self.assertEqual((row["status"], row["reason"]), ("failed", "expired_while_held"))
        self.assertEqual(self.pending_rows(), [])
        ob.notify_failures()
        self.assertEqual(self.texts(OWNER), ["first", FAILURE_TEXT["en"]])   # never 'second'

    def test_restored_reply_expires_while_held_with_the_note(self):
        cfg = self.live_cfg(rate_limit={"max": 1, "window_s": 3600})
        ob = self.outbox(cfg)
        self.send_one(ob, key="a", text="first")
        self.send_one(ob, key="b", text="second")
        ob, _ = self.restart(cfg)
        self.clock.t += 1801
        ob.pump()
        self.assertEqual(self.state.outbox_get("b")["reason"], "expired_while_held")
        ob.notify_failures()                                       # the note itself waits for the 1 h window
        self.clock.t += 1800
        ob.pump()
        self.assertEqual(self.texts(OWNER), ["first", FAILURE_TEXT["en"]])

    def test_recipient_removed_from_allow_list_is_dropped(self):
        cfg = self.live_cfg(**HELD)
        ob = self.outbox(cfg)
        self.send_one(ob, key="a", recipient=SECOND)
        self.send_one(ob, key="b", recipient=SECOND, text="held for second")
        ob, res = self.restart(self.live_cfg(allowed_recipients=[OWNER], **HELD))
        self.assertEqual(res["dropped"], 1)
        self.clock.t += 61
        ob.pump()
        self.assertNotIn("held for second", self.texts())

    def test_paced_reply_is_saved_too(self):
        cfg = self.live_cfg(send_pacing_s=[2, 2])
        ob = self.outbox(cfg)
        self.send_one(ob, key="a", text="one")
        self.assertEqual(self.send_one(ob, key="b", text="two")["reason"], "paced")
        self.assertEqual([r[0] for r in self.pending_rows()], ["b"])
        ob, res = self.restart(cfg)
        self.assertEqual(res["resumed"], 1)
        self.clock.t += 3
        ob.pump()
        self.assertEqual(self.texts(OWNER), ["one", "two"])

    def test_saved_row_holds_no_phone_number(self):
        ob = self.outbox(self.live_cfg(**HELD))
        self.send_one(ob, key="a")
        self.send_one(ob, key="b", text="Synthetic held reply.")
        (key, rkey, text), = self.pending_rows()
        digits = OWNER.split("@")[0]
        self.assertNotIn(digits, rkey)
        self.assertEqual(len(rkey), 32)
        self.assertNotIn(digits, text)

    def test_watchdog_process_never_restores_or_clears_held_replies(self):
        cfg = self.live_cfg(**HELD)
        ob = self.outbox(cfg)
        self.send_one(ob, key="a")
        self.send_one(ob, key="b")
        side = StateStore(self.tmp / "state.db", clock=self.clock, recover=False)   # what the watchdog opens
        Outbox(cfg, side, bridge=self.client(), clock=self.clock, stop_file=self.stop_file,
               dry_run_path=self.dry_path, exposure_check=lambda: (True, "ok")).pump()
        side.close()
        self.assertEqual(len(self.pending_rows()), 1)
        self.assertEqual(self.state.outbox_get("b")["status"], "deferred")
        self.assertEqual(len(self.stub.sends), 1)


class TestBridgeDownGetsTheNote(RestartCase):
    def test_reply_blocked_by_a_disconnected_bridge_gets_one_note(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 50, "window_s": 60}))
        self.stub.connected = False
        for i in range(2):
            res = self.send_one(ob, key=f"r{i}")
            self.assertEqual(res["status"], "blocked")
            self.assertIn("bridge_connected", res["reason"])
        self.assertEqual(ob.notify_failures(), [])                 # still down: wait
        self.stub.connected = True
        ob.notify_failures()
        self.assertEqual(self.texts(OWNER), [FAILURE_TEXT["en"]])  # two blocked replies, one line
        self.clock.t += 3600
        ob.notify_failures()
        self.assertEqual(len(self.texts()), 1)

    def test_bridge_down_rows_from_before_the_upgrade_never_get_a_note(self):
        self.state.outbox_insert("old", "masked", "blocked", "bridge_connected:bridge_not_connected", "x" * 32)
        self.state.con.execute("DELETE FROM cursor WHERE k='migr_bridge_down_note'")
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        self.assertEqual(self.state.unnotified_failures(), [])

    def test_other_blocks_still_get_no_note(self):
        ob = self.outbox(self.live_cfg())
        self.stop_file.write_text("stop", encoding="utf-8")
        ob.enqueue(OWNER, "x", "k", self.clock() - 5)
        self.stop_file.unlink()
        self.state.outbox_insert("ka", "masked", "blocked", "linked_account:linked_account_mismatch", "x" * 32)
        self.assertEqual(self.state.unnotified_failures(), [])


class TestDailyCapNotice(RestartCase):
    def cap_cfg(self, **kw):
        return self.live_cfg(daily_cap=3, rate_limit={"max": 100, "window_s": 1}, **kw)

    def fill(self, ob, n, start=0):
        out = []
        for i in range(start, start + n):
            self.clock.t += 5
            out.append(self.send_one(ob, key=f"u{i}", recipient=SECOND, text=f"user {i}"))
        return out

    def test_one_owner_notice_inside_the_cap(self):
        ob = self.outbox(self.cap_cfg())
        out = self.fill(ob, 4)
        self.assertEqual([o["status"] for o in out], ["sent", "sent", "blocked", "blocked"])  # one slot kept
        self.clock.t += 5
        ob.pump()
        notice = cap_notice_text(3)
        self.assertEqual(self.texts(OWNER), [notice])
        self.assertEqual(len(self.stub.sends), 3)                  # never more than daily_cap in 24 h
        self.assertEqual(self.state.attempts_since(self.clock() - 24 * 3600), 3)
        self.fill(ob, 2, start=10)
        ob.pump()
        self.assertEqual(len(self.stub.sends), 3)                  # one notice per window, nothing more

    def test_notice_not_repeated_after_a_restart_in_the_same_window(self):
        cfg = self.cap_cfg()
        ob = self.outbox(cfg)
        self.fill(ob, 3)
        self.clock.t += 5
        ob.pump()
        ob, _ = self.restart(cfg)
        self.clock.t += 3600
        self.fill(ob, 1, start=20)
        ob.pump()
        self.assertEqual(len(self.texts(OWNER)), 1)

    def test_next_window_gets_its_own_notice(self):
        ob = self.outbox(self.cap_cfg())
        self.fill(ob, 3)
        self.clock.t += 5
        ob.pump()
        self.clock.t += 24 * 3600 + 60                             # all sends aged out
        out = self.fill(ob, 3, start=30)
        self.assertEqual([o["status"] for o in out], ["sent", "sent", "blocked"])
        self.clock.t += 5
        ob.pump()
        self.assertEqual(len(self.texts(OWNER)), 2)
        self.assertLessEqual(self.state.attempts_since(self.clock() - 24 * 3600), 3)

    def test_watchdog_alerts_never_trigger_the_notice(self):
        ob = self.outbox(self.cap_cfg())
        self.fill(ob, 2)
        self.clock.t += 5
        self.assertEqual(ob.enqueue(OWNER, "watchdog line", "notice:watchdog:x", self.clock())["status"], "queued")
        self.assertIn("daily_cap", ob.flush()[0]["reason"])
        ob.pump()
        self.assertEqual(self.texts(OWNER), [])

    def test_notice_off_keeps_the_full_cap_for_replies(self):
        ob = self.outbox(self.cap_cfg(cap_notice={"enabled": False}))
        self.assertEqual([o["status"] for o in self.fill(ob, 4)], ["sent", "sent", "sent", "blocked"])
        ob.pump()
        self.assertEqual(self.texts(OWNER), [])

    def test_notice_follows_the_effective_cap_from_config(self):
        # the live config sets daily_cap 250 (zevbot.config's default 100 applies only when the key is missing)
        ob = self.outbox(self.live_cfg(daily_cap=250))
        self.assertEqual((ob.daily_cap, ob.user_cap()), (250, 249))
        self.assertIn("(250 messages in 24 h)", cap_notice_text(ob.daily_cap))
        from zevbot.config import merge
        self.assertEqual(merge({})["daily_cap"], 100)              # the default, unchanged

    def test_dry_run_uses_the_same_reserve(self):
        ob = self.outbox(self.cfg(daily_cap=3, rate_limit={"max": 100, "window_s": 1}))
        self.assertEqual([o["status"] for o in self.fill(ob, 3)], ["dry_run", "dry_run", "blocked"])
        self.clock.t += 5
        ob.pump()
        self.assertEqual(len(self.dry_records()), 3)
        self.assertEqual(self.stub.sends, [])


class TestHeldWindow(RestartCase):
    def test_held_reply_past_max_message_age_still_goes_out_inside_the_held_window(self):
        # the live 'not_expired' gate uses held_max_age_s for a held item, not max_message_age_s (600 s)
        ob = self.outbox(self.live_cfg(rate_limit={"max": 1, "window_s": 900}))
        self.send_one(ob, key="a", text="first")
        self.assertEqual(self.send_one(ob, key="b", text="second")["status"], "deferred")
        self.clock.t += 901
        ob.pump()
        self.assertEqual(self.texts(OWNER), ["first", "second"])

    def test_fresh_reply_still_expires_at_max_message_age(self):
        ob = self.outbox(self.live_cfg())
        self.assertEqual(self.send_one(ob, key="old", age=601)["reason"], "expired")


class TestPilotMainRestores(RestartCase):
    def run_main(self, *argv):
        from unittest import mock
        from zevbot import pilot as P
        ob = mock.Mock()
        pl = mock.Mock()
        pl.wait_for_bridge.return_value = False
        with mock.patch.object(P, "build", return_value=(mock.Mock(), mock.Mock(), ob, pl)), \
                mock.patch.object(P, "load_config", return_value={}), \
                mock.patch.object(P, "print_status"):
            self.assertEqual(P.main(list(argv)), 0)
        return ob

    def test_run_restores_held_replies_but_status_does_not(self):
        self.assertTrue(self.run_main().restore_pending.called)
        self.assertFalse(self.run_main("--status").restore_pending.called)


class TestTwoProcesses(RestartCase):
    """Fable review of 91628cf: the pilot and the watchdog share the state db. A held item must go out at most once
    whichever process holds it (compare-and-set at the commit point), and a pilot that starts while the watchdog
    drains an alert never resumes that alert."""

    def watchdog(self, cfg, sleep, drain_s=30):
        from zevbot import watchdog as wd
        snd = wd.OutboxSender(cfg, {**wd.DEFAULTS, "drain_s": drain_s}, lambda m: None,
                              state_db=self.tmp / "state.db", sleep=sleep, clock=self.clock,
                              stop_file=self.stop_file, exposure_check=lambda: (True, "ok"))
        self.addCleanup(snd.close)
        return snd

    def test_pilot_starting_while_the_watchdog_drains_never_resends_its_alert(self):
        cfg = self.live_cfg(**HELD)
        self.send_one(self.outbox(cfg), key="a", text="first")      # fills the 1/60 s window: the alert is held
        seen = {}

        def sleep(_s):                                               # the pilot restarts inside the drain loop
            if "resumed" not in seen:
                ob, res = self.restart(cfg)
                seen.update(resumed=res["resumed"], ob=ob)
                self.clock.t += 61
                ob.pump()
            self.clock.t += 0.5

        snd = self.watchdog(cfg, sleep)
        status, _ = snd.send("ALERT", "notice:watchdog:recovered:i1:1", self.clock())
        self.assertEqual(status, "sent")
        self.assertEqual(seen["resumed"], 0)                         # never saved, never resumed
        self.clock.t += 120
        seen["ob"].pump()
        self.assertEqual(self.texts().count("ALERT"), 1)
        self.assertEqual(self.pending_rows(), [])

    def process(self, cfg):
        """Another process on the same db (its own connection, no startup recovery)."""
        st = StateStore(self.tmp / "state.db", clock=self.clock, recover=False)
        self.addCleanup(st.close)
        return Outbox(cfg, st, bridge=self.client(), clock=self.clock, stop_file=self.stop_file,
                      dry_run_path=self.dry_path, exposure_check=lambda: (True, "ok"))

    def test_two_holders_of_one_item_send_it_once(self):
        # whatever got an item into two processes' queues, the commit point lets exactly one of them send
        cfg = self.live_cfg(**HELD)
        first = self.process(cfg)
        self.send_one(first, key="a", text="one")
        self.send_one(first, key="b", text="two")                    # held by `first`, text saved
        second, res = self.restart(cfg)                              # resumes the same row
        self.assertEqual(res["resumed"], 1)
        self.clock.t += 61
        second.pump()
        self.clock.t += 61                                           # past the window: `first` reaches its commit point
        out = first.pump()
        self.assertEqual([(r["key"], r["status"]) for r in out], [("b", "taken")])
        self.assertEqual(self.texts().count("two"), 1)
        self.assertEqual(self.state.outbox_get("b")["status"], "sent")   # the loser never overwrites the row

    def test_watchdog_timeout_settles_only_an_unclaimed_row_and_the_holder_then_sends_nothing(self):
        # variant 2: the watchdog gives up (blocked) while another holder still has the item in memory
        cfg = self.live_cfg(**HELD)
        first = self.process(cfg)
        self.send_one(first, key="a", text="one")
        self.send_one(first, key="b", text="two")
        holder, _ = self.restart(cfg)
        self.assertTrue(self.state.settle_if_held("b", "blocked", "watchdog_not_sent_in_time"))
        self.assertEqual(self.pending_rows(), [])
        self.clock.t += 61
        holder.pump()
        first.pump()
        self.assertNotIn("two", self.texts())
        self.assertEqual(self.state.outbox_get("b")["status"], "blocked")
        self.assertFalse(self.state.settle_if_held("a", "blocked", "x"))   # a sent row is never re-settled

    def test_real_watchdog_timeout_leaves_nothing_saved(self):
        cfg = self.live_cfg(rate_limit={"max": 1, "window_s": 3600})
        self.send_one(self.outbox(cfg), key="a", text="first")
        snd = self.watchdog(cfg, lambda s: setattr(self.clock, "t", self.clock.t + 0.5), drain_s=2)
        self.assertEqual(snd.send("ALERT", "notice:watchdog:gave_up:i1:1", self.clock())[0], "deferred")
        self.assertEqual(self.state.outbox_get("notice:watchdog:gave_up:i1:1")["status"], "blocked")
        self.assertEqual(self.pending_rows(), [])
        ob, res = self.restart(cfg)
        self.assertEqual(res["resumed"], 0)

    def test_pilot_recovery_never_touches_a_draining_watchdog_alert(self):
        cfg = self.live_cfg(**HELD)
        self.send_one(self.outbox(cfg), key="a")
        side = StateStore(self.tmp / "state.db", clock=self.clock, recover=False)
        wdob = Outbox(cfg, side, bridge=self.client(), clock=self.clock, stop_file=self.stop_file,
                      dry_run_path=self.dry_path, exposure_check=lambda: (True, "ok"), persist_held=False)
        wdob.enqueue(OWNER, "ALERT", "notice:watchdog:x:i1:1", self.clock())
        self.assertEqual(wdob.flush()[0]["status"], "deferred")
        self.restart(cfg)                                            # pilot startup recovery
        self.assertEqual(self.state.outbox_get("notice:watchdog:x:i1:1")["status"], "deferred")
        self.clock.t += 61
        wdob.pump()
        side.close()
        self.assertEqual(self.texts().count("ALERT"), 1)
