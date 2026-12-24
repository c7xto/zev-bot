"""I3 fair outbound limits: held replies drain round-robin across recipients inside the SAME global rate limit,
daily cap and pacing. Simulation of two / three concurrent, reactive gate passes (a step is produced only after the
step it waits for was delivered): the sends per minute never exceed the global limit, no flow finishes later than
with the old oldest-first drain and several finish sooner. The price, by design: one message of the busiest person
can wait longer (bounded, never starved). At the live limits (20 / 60 s, 10 per person) two concurrent passes never
contend at all.

    python -m tests.zevbot.test_fair_outbound      # prints the before / after numbers
"""
from __future__ import annotations

import unittest

from zevbot.state import StateStore

from tests.zevbot.helpers import OWNER
from tests.zevbot.test_outbox import OutboxCase

USERS = [f"0000000001{i:02d}@s.whatsapp.net" for i in range(1, 4)]      # synthetic requesters
CM, RE = "000000000201@s.whatsapp.net", "000000000202@s.whatsapp.net"   # synthetic approvers (shared)
# One gate pass, as the person and the approvers see it. It is REACTIVE: a step is produced only after the step it
# waits for was delivered, plus a delay (processing, or the approver reading and answering). (to, kind, after, delay)
# kind: chat = plain reply, flow = approvals origin to the requester, ask = approver class to the CM / RE.
FLOW = [("me", "chat", None, 0),   # 0 ⏳ preparing
        ("me", "flow", None, 2),   # 1 draft PDF (requester says YES right away)
        ("me", "flow", 1, 1),      # 2 📤 sent for approval
        ("cm", "ask", 1, 1),       # 3 CM ask
        ("me", "flow", 3, 10),     # 4 ✍️ CM signed (CM answers 10 s after the ask arrived)
        ("re", "ask", 3, 10),      # 5 RE ask
        ("me", "flow", 5, 10)]     # 6 the final pass (RE answers 10 s after the ask arrived)
LIVE_RL = {"max": 20, "window_s": 60, "per_recipient_max": 10, "per_recipient_window_s": 60}   # load_config
TIGHT_RL = {"max": 5, "window_s": 60}                                   # Outbox's own fallback (the 5 / 60 s case)


def max_in_window(times: list[float], window: float = 60.0) -> int:
    times, best, j = sorted(times), 0, 0
    for i, t in enumerate(times):
        while times[j] <= t - window:
            j += 1
        best = max(best, i - j + 1)
    return best


class FairCase(OutboxCase):
    def sim_cfg(self, rl: dict, fair: bool, pacing=(1.0, 3.0), **over):
        return self.live_cfg(**{"allowed_recipients": USERS + [CM, RE], "rate_limit": {**rl, "fair": fair},
                                "send_pacing_s": list(pacing), "daily_cap": 250, "max_message_age_s": 600,
                                "files": {"approver": {"recipients": [CM, RE]}}, **over})

    def simulate(self, n_users: int, rl: dict, fair: bool, stagger: float = 5.0, horizon: float = 900.0,
                 restart_at: float | None = None) -> dict:
        cfg = self.sim_cfg(rl, fair)
        ob = self.outbox(cfg)
        ob._rng.seed(7)
        t0 = self.clock.t
        todo = {(u, step) for u in range(n_users) for step in range(len(FLOW))}
        enq: dict[str, tuple[int, float]] = {}
        order: dict[str, list[str]] = {}                   # recipient -> messages in the order they were queued
        stamps: list[tuple[float, str, str]] = []          # (clock at the send, recipient, message) from the STUB
        old = None

        def stamp():                                        # the clock does not move inside one flush / pump call
            for x in self.stub.sends[len(stamps):]:
                stamps.append((self.clock.t, x["body"]["recipient"], x["body"]["message"]))

        def due_now(el: float) -> list[tuple[int, int]]:
            out = []
            for u, step in sorted(todo):
                _to, _kind, after, delay = FLOW[step]
                if after is None:
                    ready = u * stagger + delay
                else:
                    row = self.state.outbox_get(f"sim:{u}:{after}")
                    if not row or row["status"] != "sent":
                        continue
                    ready = row["attempted_at"] - t0 + delay
                if ready <= el:
                    out.append((u, step))
            return out

        while self.clock.t - t0 <= horizon:
            el = self.clock.t - t0
            for u, step in due_now(el):
                todo.discard((u, step))
                to, kind = {"me": USERS[u], "cm": CM, "re": RE}[FLOW[step][0]], FLOW[step][1]
                key = f"sim:{u}:{step}"
                kw = {} if kind == "chat" else {"klass": "approver" if kind == "ask" else "reply", "origin": "approvals"}
                item = ob.enqueue(to, f"u{u} step {step}", key, self.clock(), **kw)
                assert item["status"] == "queued", item
                enq[key] = (u, self.clock.t)
                order.setdefault(to, []).append(f"u{u} step {step}")
                ob.flush()
                stamp()
            if restart_at is not None and el >= restart_at and old is None:
                old = ob                                    # the old process keeps pumping (shared db) ...
                self.state = StateStore(self.tmp / "state.db", clock=self.clock)   # ... a new pilot starts
                ob = self.outbox(cfg)
                ob._rng.seed(8)
                ob.restore_pending()
            ob.pump()
            stamp()
            if old is not None:
                old.pump()
                stamp()
            if not todo and not ob.deferred and (old is None or not old.deferred):
                break
            self.clock.t += 0.5
        rows = {k: self.state.outbox_get(k) for k in enq}
        sent = {k: r["attempted_at"] for k, r in rows.items() if r["status"] == "sent"}
        finish = [max(sent[k] for k in sent if enq[k][0] == u) - (t0 + u * stagger) for u in range(n_users)]
        waits = [sent[k] - enq[k][1] for k in sent]
        first = [sent.get(f"sim:{u}:0", float("inf")) - (t0 + u * stagger) for u in range(n_users)]
        msgs = [m for _t, _r, m in stamps]
        fifo = all([m for _t, rr, m in stamps if rr == r] == q for r, q in order.items())
        return {"sent": len(sent), "expected": n_users * len(FLOW), "fifo_per_recipient": fifo,
                "max_per_min": max_in_window([t for t, _r, _m in stamps]),     # send times seen by the stub
                "worst_flow_s": round(max(finish), 1), "flows_s": [round(f, 1) for f in finish],
                "worst_wait_s": round(max(waits), 1), "worst_first_s": round(max(first), 1),
                "duplicates": len(msgs) - len(set(msgs))}


class TestFairDrain(FairCase):
    def check(self, n_users: int, rl: dict, stagger: float):
        before = self.simulate(n_users, rl, fair=False, stagger=stagger)
        self.tearDown()
        self.setUp()
        after = self.simulate(n_users, rl, fair=True, stagger=stagger)
        for r in (before, after):
            self.assertEqual(r["sent"], r["expected"])                      # nothing dropped, every flow done
            self.assertEqual(r["duplicates"], 0)
            self.assertTrue(r["fifo_per_recipient"])                        # order per person never changes
            self.assertLessEqual(r["max_per_min"], rl["max"])               # the global limit is never exceeded
        if rl is TIGHT_RL:
            self.assertEqual(after["max_per_min"], rl["max"])               # ... and it really was the bottleneck
        self.assertLessEqual(after["worst_flow_s"], before["worst_flow_s"])   # no flow finishes later
        # one message of the busiest person may wait longer than before (worst seen 101 s vs 59.5 s): bounded
        self.assertLessEqual(after["worst_wait_s"], 1.75 * rl["window_s"])
        return before, after

    def test_two_concurrent_gate_passes_tight_limit(self):
        before, after = self.check(2, TIGHT_RL, stagger=20)
        self.assertLess(after["worst_flow_s"], before["worst_flow_s"])     # the second person no longer waits
        self.assertLess(sum(after["flows_s"]), sum(before["flows_s"]))     # for the first one's whole flow

    def test_two_passes_starting_together_tight_limit(self):
        self.check(2, TIGHT_RL, stagger=5)

    def test_three_concurrent_gate_passes_tight_limit(self):
        before, after = self.check(3, TIGHT_RL, stagger=20)
        self.assertLessEqual(sum(after["flows_s"]), sum(before["flows_s"]))

    def test_three_concurrent_gate_passes_live_limits(self):
        before, after = self.check(3, LIVE_RL, stagger=5)
        self.assertEqual(before["flows_s"][:2], after["flows_s"][:2])

    def test_restart_mid_drain_sends_each_message_once(self):
        r = self.simulate(3, TIGHT_RL, fair=True, restart_at=40.0)
        self.assertEqual((r["sent"], r["duplicates"]), (r["expected"], 0))
        self.assertTrue(r["fifo_per_recipient"])
        self.assertEqual(r["max_per_min"], TIGHT_RL["max"])


class TestOrder(FairCase):
    def held(self, ob, to, key, **kw):
        self.assertEqual(ob.enqueue(to, key, key, self.clock(), **kw)["status"], "queued")
        ob.flush()

    def sends(self):
        return [x["body"]["message"] for x in self.stub.sends]

    def test_round_robin_and_order_kept_per_person(self):
        ob = self.outbox(self.sim_cfg({"max": 1, "window_s": 60}, True, pacing=(0, 0)))
        self.held(ob, USERS[0], "a0")                                  # sent, fills the window
        for k in ("a1", "a2", "a3"):
            self.held(ob, USERS[0], k)
        for k in ("b1", "b2"):
            self.held(ob, USERS[1], k)
        for _ in range(5):
            self.clock.t += 61
            ob.pump()
        self.assertEqual(self.sends(), ["a0", "b1", "a1", "b2", "a2", "a3"])

    def test_approval_message_breaks_a_tie(self):
        ob = self.outbox(self.sim_cfg({"max": 1, "window_s": 60}, True, pacing=(0, 0)))
        self.held(ob, USERS[0], "a0")
        self.held(ob, USERS[1], "chat")                               # never served, waiting longer
        self.held(ob, CM, "cm-ask", klass="approver", origin="approvals")   # never served either: the tie
        self.clock.t += 61
        ob.pump()
        self.assertEqual(self.sends(), ["a0", "cm-ask"])                # one slot, the ask
        self.clock.t += 61
        ob.pump()
        self.assertEqual(self.sends(), ["a0", "cm-ask", "chat"])

    def test_approval_ask_goes_first_within_the_same_recency_bucket(self):
        # the CM and a requester were both served earlier in the same rate window: the CM's ask still goes ahead of
        # the requester's chat reply (the tie-break is not limited to never-served recipients)
        ob = self.outbox(self.sim_cfg({"max": 2, "window_s": 60}, True, pacing=(0, 0)))
        self.clock.t = (self.clock.t // 60) * 60 + 1                     # start of a fresh 60 s bucket
        self.held(ob, USERS[0], "u-earlier")                            # requester served first ...
        self.clock.t += 2
        self.held(ob, CM, "cm-earlier", klass="approver", origin="approvals")   # ... the CM after: more recent
        self.held(ob, USERS[0], "chat")                                 # both held now (window of 2 is full)
        self.held(ob, CM, "cm-ask", klass="approver", origin="approvals")
        self.clock.t += 59                                              # the first send ages out: one slot,
        ob.pump()                                                       # same bucket for both recipients
        self.assertEqual(self.sends(), ["u-earlier", "cm-earlier", "cm-ask"])
        self.clock.t += 61
        ob.pump()
        self.assertEqual(self.sends()[-1], "chat")

    def test_priority_survives_a_restart(self):
        cfg = self.sim_cfg({"max": 1, "window_s": 60}, True, pacing=(0, 0))
        ob = self.outbox(cfg)
        self.held(ob, USERS[0], "a0")
        self.held(ob, USERS[1], "chat")
        self.held(ob, CM, "cm-ask", klass="approver", origin="approvals")
        self.state.close()
        self.state = StateStore(self.tmp / "state.db", clock=self.clock)
        ob = self.outbox(cfg)
        self.assertEqual(ob.restore_pending()["resumed"], 2)
        self.clock.t += 61
        ob.pump()
        self.assertEqual(self.sends()[-1], "cm-ask")

    def test_fair_off_is_the_old_oldest_first_drain(self):
        ob = self.outbox(self.sim_cfg({"max": 1, "window_s": 60}, False, pacing=(0, 0)))
        self.held(ob, USERS[0], "a0")
        for k in ("a1", "a2"):
            self.held(ob, USERS[0], k)
        self.held(ob, USERS[1], "b1")
        for _ in range(3):
            self.clock.t += 61
            ob.pump()
        self.assertEqual(self.sends(), ["a0", "a1", "a2", "b1"])

    def test_daily_cap_and_cap_notice_slot_unchanged(self):
        ob = self.outbox(self.sim_cfg({"max": 100, "window_s": 1}, True, pacing=(0, 0), daily_cap=3,
                                      allowed_recipients=USERS + [OWNER]))
        for i, to in enumerate([USERS[0], USERS[1], USERS[0], USERS[1]]):
            self.clock.t += 5
            ob.enqueue(to, f"c{i}", f"c{i}", self.clock())
            ob.flush()
        self.clock.t += 5
        ob.pump()
        self.assertEqual(len(self.stub.sends), 3)                       # 2 replies + the owner's one notice
        self.assertEqual(self.stub.sends[-1]["body"]["recipient"], OWNER)
        self.assertEqual(self.state.attempts_since(self.clock() - 86400), 3)


def main() -> None:
    import sys
    rows = []

    class Runner(FairCase):
        def runTest(self):
            pass

    for label, n, rl, stagger in (("2 passes 5 s apart, 5/60s", 2, TIGHT_RL, 5),
                                  ("2 passes 20 s apart, 5/60s", 2, TIGHT_RL, 20),
                                  ("3 passes 5 s apart, 5/60s", 3, TIGHT_RL, 5),
                                  ("3 passes 20 s apart, 5/60s", 3, TIGHT_RL, 20),
                                  ("2 passes, live 20/60s + 10/person", 2, LIVE_RL, 5),
                                  ("3 passes, live 20/60s + 10/person", 3, LIVE_RL, 5)):
        for fair in (False, True):
            c = Runner()
            c.setUp()
            try:
                rows.append((label, "fair" if fair else "before", c.simulate(n, rl, fair, stagger=stagger)))
            finally:
                c.tearDown()
    for label, mode, r in rows:
        sys.stdout.write(f"{label:36} {mode:7} worst flow {r['worst_flow_s']:6.1f}s  flows {r['flows_s']}  "
                         f"worst msg wait {r['worst_wait_s']:6.1f}s  max sends/min {r['max_per_min']}\n")


if __name__ == "__main__":
    main()
