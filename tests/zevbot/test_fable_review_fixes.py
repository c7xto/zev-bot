"""Fable review of 4a027c5..4e4b38f: pacing is checked before the bridge is asked, and held replies get a few
seconds to go out on stop. (Its YES-parser findings are now covered by the one-word OK rule: test_one_word_ok.py.)
Synthetic data only."""
import unittest

from bench.harness import Harness

from tests.zevbot.test_outbox import OutboxCase


class TestPacingBeforeBridgeGates(OutboxCase):
    """Finding 4 (LOW): a paced item asked the bridge for its health on every pump (every 0.5 s)."""

    def test_held_item_does_not_call_health_while_waiting(self):
        ob = self.outbox(self.live_cfg(send_pacing_s=[3, 3]))
        self.assertEqual(self.send_one(ob, key="a", age=1)["status"], "sent")
        self.assertEqual(self.send_one(ob, key="b", age=1)["reason"], "paced")
        before = self.stub.health_calls
        for _ in range(4):
            self.clock.t += 0.5
            ob.pump()
        self.assertEqual(self.stub.health_calls, before)          # no network call while inside the gap
        self.clock.t += 2
        ob.pump()
        self.assertEqual(self.state.outbox_get("b")["status"], "sent")

    def test_local_gates_still_come_first(self):
        ob = self.outbox(self.live_cfg(send_pacing_s=[3, 3]))
        self.send_one(ob, key="a", age=1)
        res = self.send_one(ob, key="x", recipient="000000000077@s.whatsapp.net", age=1)
        self.assertIn(res["status"], ("blocked", "refused"))         # not allowed: stopped at once, never held
        self.assertIn("recipient", res["reason"])
        self.assertEqual(ob.deferred, [])


class TestHeldRepliesOnStop(unittest.TestCase):
    """Finding 2 (MEDIUM): replies held by pacing (1-3 s) were lost on stop (--once, Ctrl-C, --max-seconds)."""

    def setUp(self):
        self.h = Harness(n_senders=1, live=True, kind="basic", cfg_over={"send_pacing_s": [2, 2]})
        self.addCleanup(self.h.close)
        self.p = self.h.pilot(responder=None)
        self.who = self.h.senders[0]

    def _advance(self, s):
        self.h.clock.t += s

    def _two(self):
        self.p._send_text(self.who, "Synthetic file caption line.", "k1", self.h.clock.t - 1, "ok")
        self.p._send_text(self.who, "Synthetic text after the file.", "k2", self.h.clock.t - 1, "ok")
        self.assertEqual(len(self.p.outbox.deferred), 1)

    def test_drain_sends_the_held_reply_before_main_returns(self):
        self._two()
        left = self.p.drain_held(5.0, sleep=self._advance, now=self.h.clock)
        self.assertEqual(left, 0)
        self.assertEqual([x["body"]["message"] for x in self.h.stub.sends],
                         ["Synthetic file caption line.", "Synthetic text after the file."])

    def test_drain_gives_up_after_the_limit(self):
        self._two()
        left = self.p.drain_held(1.0, sleep=self._advance, now=self.h.clock)
        self.assertEqual(left, 1)                                    # 2 s gap > 1 s limit: next start notes it
        self.assertEqual(len(self.h.stub.sends), 1)

    def test_kill_switch_never_drains(self):
        self._two()
        self.h.stop_file.write_text("stop", encoding="utf-8")
        left = self.p.drain_held(5.0, sleep=self._advance, now=self.h.clock)
        self.assertEqual(left, 1)
        self.assertEqual(len(self.h.stub.sends), 1)


if __name__ == "__main__":
    unittest.main()
