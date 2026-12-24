"""Rate-limited items are held and sent later (never dropped); failed replies get one 'may not have arrived' line."""
import sqlite3

from zevbot.outbox import FAILURE_TEXT, OWNER_FAILURE_TEXT
from zevbot.state import StateStore

from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_outbox import OutboxCase


class TestDeferral(OutboxCase):
    def test_per_recipient_limit_holds_one_person_not_the_others(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 10, "window_s": 60, "per_recipient_max": 2}))
        st = [self.send_one(ob, key=f"o{i}", text=f"o{i}")["status"] for i in range(3)]
        self.assertEqual(st, ["sent", "sent", "deferred"])
        self.assertEqual(self.send_one(ob, key="s0", recipient=SECOND, text="s0")["status"], "sent")
        # a new item for the held person queues behind the held one (order per person)
        self.assertEqual(self.send_one(ob, key="o3", text="o3")["reason"], "behind_deferred")
        self.clock.t += 61
        ob.pump()
        to_owner = [x["body"]["message"] for x in self.stub.sends if x["body"]["recipient"] == OWNER]
        self.assertEqual(to_owner, ["o0", "o1", "o2", "o3"])

    def test_global_window_releases_fifo(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 2, "window_s": 60}))
        for i, who in enumerate([OWNER, SECOND, OWNER, SECOND, OWNER]):
            self.send_one(ob, key=f"g{i}", recipient=who, text=f"g{i}", age=1)
        self.assertEqual(len(ob.deferred), 3)
        for _ in range(2):
            self.clock.t += 61
            ob.pump()
        self.assertEqual([x["body"]["message"] for x in self.stub.sends], ["g0", "g1", "g2", "g3", "g4"])

    def test_daily_cap_still_blocks_held_items(self):
        ob = self.outbox(self.live_cfg(daily_cap=3, rate_limit={"max": 2, "window_s": 60},
                                       cap_notice={"enabled": False}))
        for i in range(4):
            self.send_one(ob, key=f"d{i}", age=1)
        self.clock.t += 61
        ob.pump()
        self.assertEqual(len(self.stub.sends), 3)
        row = self.state.outbox_get("d3")
        self.assertEqual(row["status"], "blocked")
        self.assertIn("daily_cap", row["reason"])
        self.assertEqual(ob.deferred, [])

    def test_held_item_blocked_by_kill_switch_or_expired(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 1, "window_s": 60}))
        self.send_one(ob, key="a", age=1)
        self.send_one(ob, key="b", age=1)
        self.clock.t += 61
        self.stop_file.write_text("stop", encoding="utf-8")
        ob.pump()
        self.assertEqual(self.state.outbox_get("b")["status"], "blocked")      # kill switch
        self.stop_file.unlink()
        self.clock.t += 61
        self.send_one(ob, key="c", age=1)                                      # sent, fills the window
        self.send_one(ob, key="d", recipient=SECOND, age=500)                  # held
        self.clock.t += 1400
        ob.pump()
        row = self.state.outbox_get("d")                                       # past held_max_age_s (1800)
        self.assertEqual((row["status"], row["reason"]), ("failed", "expired_while_held"))   # -> failure note
        self.assertEqual(len(self.stub.sends), 2)

    def test_dry_run_defers_too(self):
        ob = self.outbox(self.cfg(rate_limit={"max": 1, "window_s": 60}))
        self.assertEqual([self.send_one(ob, key=f"x{i}", age=1)["status"] for i in range(2)],
                         ["dry_run", "deferred"])
        self.clock.t += 61
        ob.pump()
        self.assertEqual(len(self.dry_records()), 2)
        self.assertEqual(self.stub.sends, [])

    def test_queue_is_bounded(self):
        ob = self.outbox(self.live_cfg(rate_limit={"max": 1, "window_s": 60, "max_deferred": 2}))
        st = [self.send_one(ob, key=f"q{i}", recipient=[OWNER, SECOND][i % 2], age=1)["status"] for i in range(4)]
        self.assertEqual(st, ["sent", "deferred", "deferred", "blocked"])

    def test_held_item_without_saved_text_becomes_failed_after_restart(self):
        # a 'deferred' row from an older version (text was in memory only): the sender gets the note
        ob = self.outbox(self.live_cfg(rate_limit={"max": 1, "window_s": 60}))
        self.send_one(ob, key="a")
        self.send_one(ob, key="b")
        self.state.pending_drop("b")
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        row = self.state.outbox_get("b")
        self.assertEqual((row["status"], row["reason"]), ("failed", "deferred_lost_on_restart"))


class TestFailureNotes(OutboxCase):
    def fail_one(self, ob, key, recipient=OWNER, status=500, **kw):
        self.stub.send_status = status
        item = ob.enqueue(recipient, "Synthetic reply.", key, self.clock() - 5, **kw)
        self.assertEqual(item["status"], "queued")
        res = ob.flush()[0]
        self.stub.send_status = 200
        return res

    def notes(self, to=None):
        texts = set(FAILURE_TEXT.values()) | set(OWNER_FAILURE_TEXT.values())
        return [x["body"]["message"] for x in self.stub.sends
                if x["body"]["message"] in texts and (to is None or x["body"]["recipient"] == to)]

    def test_one_note_once_bridge_is_back(self):
        ob = self.outbox(self.live_cfg())
        self.assertEqual(self.fail_one(ob, "f1")["status"], "unknown")
        self.assertEqual(self.fail_one(ob, "f2", status="partial")["status"], "unknown")
        self.stub.connected = False
        self.assertEqual(ob.notify_failures(), [])                # bridge still down: wait
        self.assertEqual(self.notes(), [])
        self.stub.connected = True
        ob.notify_failures()
        self.assertEqual(self.notes(OWNER), [FAILURE_TEXT["en"]])  # two failures, one line
        self.clock.t += 3600
        ob.notify_failures()
        self.assertEqual(len(self.notes()), 1)                     # deduped: never again for those
        self.assertEqual(self.state.outbox_get("f1")["status"], "unknown")   # the reply itself is never resent
        self.assertEqual(sum(1 for x in self.stub.sends if x["body"]["message"] == "Synthetic reply."), 2)

    def test_note_in_sender_language_and_rate_limited(self):
        ob = self.outbox(self.live_cfg())
        ob.lang_fn = lambda jid: "ar"
        self.fail_one(ob, "f1", status=400)                        # 'failed'
        ob.notify_failures()
        self.fail_one(ob, "f2")
        ob.notify_failures()                                       # within min_interval_s: no second line
        self.assertEqual(self.notes(OWNER), [FAILURE_TEXT["ar"]])

    def test_approver_failure_tells_owner_not_approver(self):
        ob = self.outbox(self.live_cfg(files={"approver": {"recipients": [SECOND]}}))
        self.fail_one(ob, "ap1", recipient=SECOND, klass="approver", origin="approvals")
        ob.notify_failures()
        self.assertEqual(self.notes(SECOND), [])
        self.assertEqual(self.notes(OWNER), [OWNER_FAILURE_TEXT["en"]])

    def test_old_failures_and_failed_notes_are_never_noted(self):
        ob = self.outbox(self.live_cfg())
        self.fail_one(ob, "old")
        self.clock.t += 2 * 3600                                   # older than failure_note.max_age_s
        ob.notify_failures()
        self.assertEqual(self.notes(), [])
        self.fail_one(ob, "new")
        self.stub.send_status = 500                                # the note itself fails
        ob.notify_failures()
        self.stub.send_status = 200
        self.clock.t += 3600
        ob.notify_failures()
        self.assertEqual(sum(1 for x in self.stub.sends if x["body"]["message"] == FAILURE_TEXT["en"]), 1)

    def test_dry_run_and_switched_off_send_nothing(self):
        self.assertEqual(self.outbox(self.cfg()).notify_failures(), [])
        ob = self.outbox(self.live_cfg(failure_note={"enabled": False}))
        self.fail_one(ob, "f1")
        ob.notify_failures()
        self.assertEqual(self.notes(), [])

    def test_failures_from_before_the_upgrade_are_never_noted(self):
        path = self.tmp / "old.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE outbox (key TEXT PRIMARY KEY, recipient_masked TEXT NOT NULL, status TEXT NOT NULL,"
                    " reason TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, attempted_at REAL,"
                    " updated_at REAL NOT NULL)")
        con.execute("INSERT INTO outbox VALUES ('k', '***0001', 'unknown', '', ?, ?, ?)", (self.clock(),) * 3)
        con.commit()
        con.close()
        st = StateStore(path, clock=self.clock)
        try:
            self.assertEqual(st.unnotified_failures(), [])
        finally:
            st.close()


class TestLostFileIsNotClaimed(OutboxCase):
    """A saved text saying something was sent is not resent when the file of the same step was lost in a restart."""

    def restart(self, cfg):
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        ob = self.outbox(cfg)
        ob.restore_pending()
        return ob

    def held(self, texts):
        cfg = self.live_cfg(rate_limit={"max": 1, "window_s": 60})
        ob = self.outbox(cfg)
        self.send_one(ob, key="first", text="first")
        for key, text in texts:
            self.send_one(ob, key=key, text=text)
        # the file of step apv:e1 was held behind the text (file sends are not saved)
        self.state.outbox_insert("apv:e1:1", "***", "deferred", "behind_deferred", "x", "file:approver")
        return cfg

    def test_the_claim_is_not_resent_and_the_sender_is_told(self):
        cfg = self.held([("apv:e1:0", "📤 Pass 12 sent to the CM")])
        ob = self.restart(cfg)
        self.assertEqual(ob.deferred, [])
        row = self.state.outbox_get("apv:e1:0")
        self.assertEqual((row["status"], row["reason"]), ("failed", "file_lost_on_restart"))

    def test_other_texts_are_still_resent(self):
        cfg = self.held([("apv:e1:2", "⚠️ Licence expired"), ("apv:e2:0", "📤 Pass 13 sent to the CM")])
        ob = self.restart(cfg)
        self.assertEqual([d["key"] for d in ob.deferred], ["apv:e1:2", "apv:e2:0"])
