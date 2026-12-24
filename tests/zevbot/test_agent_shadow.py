"""The shadow hook in the pilot (zevbot/agent.py Shadow): after the normal path, in a background thread, owner / admin text
only; it never sends, never blocks, never changes the normal answer, swallows every failure and logs metadata only.

Synthetic ids and text; a mocked `claude` child; no WhatsApp send, no network."""
from __future__ import annotations

import json
import threading
import time
from unittest import mock

from zevbot import agent as AG
from zevbot import responder as RS
from zevbot.outbox import Outbox
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_agent import FINAL, GOOD_AUTH, SEARCH_RES, WOULD, FakeRunner, stream
from tests.zevbot.test_responder_pilot import PilotCase
from tests.zevbot.helpers import FakeResponder

MSG = "Walls recently revise and resubmit sd send please comment sheet"
OUT = stream(FINAL, [("submittal_search", {"text": "wall"}, SEARCH_RES),
                     ("send_file", {"ref": "SD-STR-0084", "rev": 1, "kind": "comment_sheet"}, WOULD)])


class ShadowCase(PilotCase):
    def setUp(self):
        super().setUp()
        RS.PAID_LATCH.clear()
        self.agent_dir = self.tmp / "agent"

    def shadow_pilot(self, runner, responder=None, shadow=True, **over):
        cfg = self.cfg(agent={"shadow": shadow, "dir": str(self.agent_dir), "min_gap_s": 0, "max_per_hour": 100}, **over)
        p, ob = self.pilot(cfg, responder or FakeResponder("Synthetic answer."))
        if p.agent_shadow is not None:
            p.agent_shadow.agent = AG.Agent(cfg, runner=runner, auth_check=lambda c, e: dict(GOOD_AUTH),
                                            claude_path="claude-fake", clock=self.clock)
        return p, ob

    def rows(self):
        path = self.agent_dir / "shadow.jsonl"
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class TestShadowOffByDefault(ShadowCase):
    def test_default_config_has_no_shadow_and_writes_nothing(self):
        p, _ = self.pilot(self.cfg(), FakeResponder())
        self.assertIsNone(p.agent_shadow)
        self.assertEqual(p.handle(event(mid="d1", content=MSG))["action"], "replied")
        self.assertFalse(self.agent_dir.exists())

    def test_shadow_true_in_a_worktree_without_a_folder_stays_off(self):
        cfg = self.cfg(agent={"shadow": True})
        with mock.patch("zevbot.agent.agent_dir", return_value=None):
            p, _ = self.pilot(cfg, FakeResponder())
        self.assertIsNone(p.agent_shadow)


class TestShadowObserves(ShadowCase):
    def test_owner_text_runs_one_turn_after_the_normal_path_and_logs_metadata(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        res = p.handle(event(mid="s1", content=MSG))
        p.agent_shadow.wait()
        self.assertEqual(res["action"], "replied")                      # the normal answer, as before
        self.assertEqual(len(runner.calls), 1)
        self.assertIn(MSG, runner.calls[0]["stdin"])                    # the agent saw the message ...
        row, = self.rows()
        self.assertEqual((row["handler"], row["intent"], row["agree"], row["role"], row["status"]),
                         ("replied", "send_file", "disagree", "owner", "ok"))
        self.assertEqual((row["tools"], row["refs"], row["kind"]), (["submittal_search", "send_file"],
                                                                    ["SD-STR-0084"], "comment_sheet"))
        raw = (self.agent_dir / "shadow.jsonl").read_text(encoding="utf-8")
        for secret in (MSG, "Synthetic answer.", "Sending the comment sheet", OWNER.split("@")[0]):
            self.assertNotIn(secret, raw)                               # ... the log never holds text or ids
        private = (self.agent_dir / "private" / "replies.jsonl").read_text(encoding="utf-8")
        self.assertIn(MSG, private)
        self.assertNotIn(OWNER.split("@")[0], raw + private)

    def test_it_never_sends_anything(self):
        runner = FakeRunner((0, OUT))
        p, ob = self.shadow_pilot(runner)
        with mock.patch.object(Outbox, "enqueue", wraps=ob.enqueue) as enq:
            p.handle(event(mid="n1", content=MSG))
            p.agent_shadow.wait()
        self.assertEqual(enq.call_count, 1)                             # the normal reply only, none from the agent
        self.assertEqual([d["payload"]["message"] for d in self.dry()], ["Synthetic answer."])
        self.assertEqual(self.stub.sends, [])

    def test_the_same_normal_answer_with_and_without_shadow(self):
        plain, _ = self.pilot(self.cfg(), FakeResponder("Same."))
        shadow, _ = self.shadow_pilot(FakeRunner((0, OUT)), FakeResponder("Same."))
        a = plain.handle(event(mid="a1", content=MSG))
        b = shadow.handle(event(mid="b1", content=MSG))
        shadow.agent_shadow.wait()
        self.assertEqual((a["action"], a["reason"]), (b["action"], b["reason"]))

    def test_a_second_owner_role_is_observed_but_site_and_viewer_are_not(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner, roles={OWNER: "admin", SECOND: "site"})
        p.handle(event(mid="r1", content=MSG))
        p.handle(event(chat=SECOND, mid="r2", content=MSG))
        p.agent_shadow.wait()
        self.assertEqual([r["role"] for r in self.rows()], ["admin"])
        self.assertEqual(len(runner.calls), 1)

    def test_media_only_and_captured_events_are_not_observed(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        p.handle(event(mid="m1", media="image", content=""))
        p.agent_shadow.wait()
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.rows(), [])

    def test_a_redelivered_message_is_observed_once(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        p.handle(event(mid="dup", content=MSG))
        p.agent_shadow.wait()
        job = p.jobs.jobs()[0]
        snap = {"sender": OWNER, "role": "owner", "events": [{"kind": "text", "text": MSG, "message_id": "dup", "ts": 1.0}]}
        p.agent_shadow.after_job(job, {"action": "replied"}, snap)      # the same message id again
        p.agent_shadow.wait()
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.rows()), 1)


class TestShadowStaysQuiet(ShadowCase):
    SNAP = [{"kind": "text", "text": MSG, "message_id": "k2", "ts": 1.0}]

    def test_the_kill_switch_stops_the_agent_turn_too(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        self.stop_file.write_text("stop")
        self.assertEqual(p.handle(event(mid="k1", content=MSG))["action"], "halted")
        p.agent_shadow.wait()
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.rows(), [])
        self.assertEqual(p.agent_shadow.threads, [])

    def test_the_kill_switch_set_after_the_hook_still_stops_the_turn(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        self.stop_file.write_text("stop")
        p.agent_shadow._work(OWNER, "owner", self.SNAP, "replied")
        self.assertEqual(runner.calls, [])
        self.stop_file.unlink()
        p.agent_shadow._work(OWNER, "owner", self.SNAP, "replied")
        self.assertEqual(len(runner.calls), 1)

    def test_handlers_outside_the_agents_scope_start_no_thread(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        snap = {"sender": OWNER, "role": "owner", "events": self.SNAP}
        job = {"jid": 1}
        for tag in ("halted", "drop", "silent", "adminsign", "codes", "noise", "voice", "captured", "intercepted",
                    "refused", "no_reply", "already_replied", "unknown", "never_heard_of_it"):
            p.agent_shadow.after_job(job, {"action": tag}, snap)
        self.assertEqual(p.agent_shadow.threads, [])
        self.assertIsNone(AG.HANDLER_FAMILIES.get("adminsign"))
        with mock.patch.object(p.agent_shadow, "_work") as work:
            for tag in ("file_request", "pages", "watch", "gatepass", "routed", "submittals", "replied"):
                p.agent_shadow.after_job(job, {"action": tag}, snap)
            p.agent_shadow.wait()
        self.assertEqual(work.call_count, 7)

    def test_a_silent_job_through_the_real_pilot_is_not_observed(self):
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner, FakeResponder(status="role_no_model"))
        p.handle(event(mid="s9", content=MSG))
        p.agent_shadow.wait()
        self.assertEqual(self.rows(), [])
        self.assertEqual(runner.calls, [])

    def test_private_cache_is_pruned_when_the_shadow_starts(self):
        private = self.agent_dir / "private"
        private.mkdir(parents=True)
        live, dead = {"mid": "live", "exp": time.time() + 3600}, {"mid": "dead", "exp": time.time() - 5}
        (private / "replies.jsonl").write_text(json.dumps(dead) + "\n" + json.dumps(live) + "\n", encoding="utf-8")
        self.shadow_pilot(FakeRunner((0, OUT)))
        mids = [json.loads(ln)["mid"] for ln in (private / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(mids, ["live"])


class TestShadowBackoff(ShadowCase):
    def test_a_timeout_pauses_the_agent_for_a_while(self):
        runner = FakeRunner(None)                                      # every call times out
        p, _ = self.shadow_pilot(runner)
        for i in range(3):
            p.handle(event(mid=f"b{i}", content=MSG))
            p.agent_shadow.wait()
        self.assertEqual(len(runner.calls), 1)                         # the 2nd and 3rd never asked Claude
        self.assertEqual([r["status"] for r in self.rows()], ["timeout"])
        sh = p.agent_shadow
        self.assertGreater(sh._backoff_until, time.monotonic() + 25 * 60)
        sh._backoff_until = 0.0                                        # the pause is over
        p.handle(event(mid="b9", content=MSG))
        sh.wait()
        self.assertEqual(len(runner.calls), 2)

    def test_claude_error_and_nonzero_back_off_but_success_and_no_json_do_not(self):
        bad = stream("x", subtype="error", is_error=True)
        for n, (runner, backs) in enumerate(((FakeRunner((1, "")), True), (FakeRunner((0, bad)), True),
                                             (FakeRunner((0, OUT)), False), (FakeRunner((0, stream("no json"))), False))):
            p, _ = self.shadow_pilot(runner)
            p.handle(event(mid=f"e{n}", content=MSG))
            p.agent_shadow.wait()
            self.assertEqual(p.agent_shadow._backoff_until > 0, backs, n)

    def test_backoff_minutes_come_from_config_and_zero_turns_it_off(self):
        cfg = {"agent": {"shadow": True, "dir": str(self.agent_dir), "min_gap_s": 0, "backoff_min": 0}}
        p, _ = self.pilot(self.cfg(**cfg), FakeResponder())
        p.agent_shadow.agent = AG.Agent(cfg, runner=FakeRunner(None), auth_check=lambda c, e: dict(GOOD_AUTH), claude_path="x")
        p.handle(event(mid="z1", content=MSG))
        p.agent_shadow.wait()
        self.assertEqual(p.agent_shadow._backoff_until, 0.0)


class TestShadowNeverHurts(ShadowCase):
    def test_a_slow_agent_never_blocks_the_normal_path(self):
        gate = threading.Event()

        def runner(cmd, env, timeout, stdin):
            gate.wait(10)
            return 0, OUT
        p, _ = self.shadow_pilot(runner)
        t0 = time.monotonic()
        res = p.handle(event(mid="slow", content=MSG))
        took = time.monotonic() - t0
        self.assertEqual(res["action"], "replied")
        self.assertLess(took, 3.0)
        self.assertTrue(any(t.is_alive() for t in p.agent_shadow.threads))      # still thinking in the background
        gate.set()
        p.agent_shadow.wait()
        self.assertEqual(len(self.rows()), 1)

    def test_every_kind_of_agent_failure_is_swallowed(self):
        def boom(cmd, env, timeout, stdin):
            raise RuntimeError("secret path C:\\private")
        for n, runner in enumerate((boom, FakeRunner(None), FakeRunner((1, "")), FakeRunner((0, "garbage")),
                                    FakeRunner((0, stream("no json here"))))):
            p, _ = self.shadow_pilot(runner)
            res = p.handle(event(mid=f"f{n}", content=MSG))
            p.agent_shadow.wait()
            self.assertEqual(res["action"], "replied", n)
        statuses = [r["status"] for r in self.rows()]
        self.assertNotIn("ok", statuses)                                  # failures are recorded as statuses, no trace
        raw = (self.agent_dir / "shadow.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("secret path", raw)

    def test_a_failing_shadow_internals_does_not_touch_the_job(self):
        p, _ = self.shadow_pilot(FakeRunner((0, OUT)))
        p.agent_shadow.pilot = None                                       # after_job breaks on its first access
        res = p.handle(event(mid="x1", content=MSG))
        self.assertEqual(res["action"], "replied")
        p2, _ = self.shadow_pilot(FakeRunner((0, OUT)))
        with mock.patch.object(p2.agent_shadow, "after_job", side_effect=RuntimeError("hook broke")):
            self.assertEqual(p2.handle(event(mid="x2", content=MSG))["action"], "replied")

    def test_an_unwritable_folder_is_swallowed(self):
        p, _ = self.shadow_pilot(FakeRunner((0, OUT)))
        with mock.patch.object(AG.ShadowLog, "record", side_effect=OSError("disk full")):
            res = p.handle(event(mid="w1", content=MSG))
            p.agent_shadow.wait()
        self.assertEqual(res["action"], "replied")

    def test_one_turn_at_a_time_a_busy_agent_skips(self):
        gate = threading.Event()
        runner = FakeRunner((0, OUT))

        def slow(cmd, env, timeout, stdin):
            gate.wait(10)
            return runner(cmd, env, timeout, stdin)
        p, _ = self.shadow_pilot(slow)
        p.handle(event(mid="b1", content=MSG))
        time.sleep(0.2)
        p.handle(event(mid="b2", content="another question"))
        gate.set()
        p.agent_shadow.wait()
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.rows()), 1)

    def test_the_hourly_cap_and_min_gap_hold(self):
        runner = FakeRunner((0, OUT))
        cfg = {"agent": {"shadow": True, "dir": str(self.agent_dir), "min_gap_s": 0, "max_per_hour": 2}}
        p, _ = self.pilot(self.cfg(**cfg), FakeResponder())
        p.agent_shadow.agent = AG.Agent(cfg, runner=runner, auth_check=lambda c, e: dict(GOOD_AUTH), claude_path="x")
        for i in range(4):
            p.handle(event(mid=f"c{i}", content=MSG))
            p.agent_shadow.wait()
        self.assertEqual(len(runner.calls), 2)

    def test_the_paid_latch_stops_the_agent_not_the_bot(self):
        RS.PAID_LATCH.set()
        self.addCleanup(RS.PAID_LATCH.clear)
        runner = FakeRunner((0, OUT))
        p, _ = self.shadow_pilot(runner)
        self.assertEqual(p.handle(event(mid="l1", content=MSG))["action"], "replied")
        p.agent_shadow.wait()
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.rows()[0]["status"], "paid_latched")
