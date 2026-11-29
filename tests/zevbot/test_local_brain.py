"""zevbot.brain.local with a fake Ollama (no network) and the router wiring."""
import json
import unittest

from zevbot import router as RT
from zevbot.brain import local as LB
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER

GOOD = {"intent": "file_request", "ref": "PRQ-MEP-0009", "rev": "", "kind": "commented",
        "needs_clarification": False, "question": "free text that must never reach a user"}


def reply(p):
    return {"message": {"content": p if isinstance(p, str) else json.dumps(p)}}


class Fake:
    def __init__(self, *outs):
        self.outs, self.bodies = list(outs), []

    def __call__(self, url, body, timeout):
        self.bodies.append(body)
        o = self.outs.pop(0) if self.outs else TimeoutError()
        if isinstance(o, Exception):
            raise o
        return o


def brain(post, enabled=True):
    return LB.LocalBrain({"local_brain": {"enabled": enabled}}, post=post)


class LocalBrainTests(unittest.TestCase):
    def test_flag_off_by_default_and_never_calls(self):
        f = Fake(reply(GOOD))
        self.assertFalse(LB.settings({})["enabled"])
        self.assertIsNone(brain(f, enabled=False).read("send prq mep 9"))
        self.assertIsNone(LB.LocalBrain({}, post=f).read("x"))
        self.assertEqual(f.bodies, [])

    def test_schema_pass_drops_question_and_sets_request_options(self):
        f = Fake(reply(GOOD))
        r = brain(f).read("send prq mep 9 commented")
        self.assertEqual(r["intent"], "file_request")
        self.assertEqual(r["ref"], "PRQ-MEP-0009")
        self.assertTrue(r["confident"])
        self.assertNotIn("question", r)
        b = f.bodies[0]
        self.assertIs(b["think"], False)
        self.assertEqual(b["format"], LB.SCHEMA)
        self.assertEqual(b["options"]["temperature"], 0.2)

    def test_retry_once_with_other_seed(self):
        f = Fake(reply("not json"), reply(GOOD))
        self.assertIsNotNone(brain(f).read("x"))
        self.assertNotEqual(f.bodies[0]["options"]["seed"], f.bodies[1]["options"]["seed"])

    def test_invalid_schema_twice_falls_back(self):
        bad = dict(GOOD, intent="banana")
        f = Fake(reply(bad), reply(bad))
        b = brain(f)
        self.assertIsNone(b.read("x"))
        self.assertEqual((len(f.bodies), b.fallbacks), (2, 1))

    def test_timeout_and_down_fall_back_silently(self):
        self.assertIsNone(brain(Fake(TimeoutError(), TimeoutError())).read("x"))
        self.assertIsNone(brain(Fake(ConnectionRefusedError(), OSError())).read("x"))
        self.assertIsNone(brain(Fake(reply(None), reply([1]))).read("x"))

    def test_transport_failure_is_not_retried_and_starts_cooldown(self):
        t = [0.0]
        f = Fake(TimeoutError(), reply(GOOD), reply(GOOD))
        b = LB.LocalBrain({"local_brain": {"enabled": True, "cooldown_s": 120}}, post=f, clock=lambda: t[0])
        self.assertIsNone(b.read("x"))
        self.assertEqual(len(f.bodies), 1)                      # no retry after a timeout
        t[0] = 60
        self.assertIsNone(b.read("x"))
        self.assertEqual(len(f.bodies), 1)                      # cooling down: Ollama not asked at all
        t[0] = 121
        self.assertIsNotNone(b.read("x"))                       # cooldown over
        self.assertEqual(len(f.bodies), 2)

    def test_invalid_answer_is_retried_but_does_not_cool_down(self):
        f = Fake(reply("junk"), reply("junk"), reply(GOOD))
        b = brain(f)
        self.assertIsNone(b.read("x"))
        self.assertIsNotNone(b.read("x"))
        self.assertEqual(len(f.bodies), 3)

    def test_bad_config_values_fall_back_to_defaults(self):
        b = LB.LocalBrain({"local_brain": {"enabled": True, "num_ctx": "x", "seed": "x", "timeout_s": None,
                                           "cooldown_s": "x", "temperature": "hot"}}, post=Fake(reply(GOOD)))
        self.assertIsNotNone(b.read("x"))
        self.assertEqual((b.num_ctx, b.seed), (4096, 7))

    def test_confidence_gate(self):
        for p in (dict(GOOD, intent="unclear", needs_clarification=True), dict(GOOD, ref=""),
                  dict(GOOD, ref="not a ref"), dict(GOOD, kind="none"),
                  dict(GOOD, intent="chat", ref="", kind="full"),
                  dict(GOOD, intent="dc_status", kind="commented")):
            self.assertFalse(brain(Fake(reply(p))).read("x")["confident"], p)
        ok = dict(GOOD, intent="chat", ref="", kind="none")
        self.assertTrue(brain(Fake(reply(ok))).read("x")["confident"])


def route(local, classify=None, text="hmm the thing from yesterday", role="owner"):
    return RT.Router({}, classify=classify, local=local, learned={}).route(text, "", role)


class RouterWiringTests(unittest.TestCase):
    def claude(self):
        calls = []
        return calls, lambda prompt: calls.append(1) or {"intent": "CHAT", "confidence": 0.9}

    def test_confident_local_skips_claude(self):
        calls, cl = self.claude()
        g = dict(GOOD, intent="gate_pass", ref="", kind="none")
        r = route(brain(Fake(reply(g))), cl)
        self.assertEqual((r.intent, r.method), (RT.GATEPASS, "local"))
        self.assertEqual(calls, [])

    def test_file_request_maps_to_dc(self):
        _, cl = self.claude()
        r = route(brain(Fake(reply(GOOD))), cl)
        self.assertEqual(r.intent, RT.DC_LOOKUP)
        self.assertEqual(r.extra, {})

    def test_unconfident_failure_and_flag_off_use_claude(self):
        for lb in (brain(Fake(reply(dict(GOOD, intent="unclear", needs_clarification=True)))),
                   brain(Fake(TimeoutError(), TimeoutError())), brain(Fake(reply(GOOD)), enabled=False), None):
            calls, cl = self.claude()
            r = route(lb, cl)
            self.assertEqual((calls, r.method), ([1], "model"))

    def test_code_rules_still_win_without_calling_local(self):
        f = Fake(reply(GOOD))
        r = route(brain(f), None, text="thanks")
        self.assertEqual(r.rule, "greeting")
        self.assertEqual(f.bodies, [])

    def test_role_without_dc_rights_cannot_be_sent_to_dc(self):
        r = RT.Router({}, local=brain(Fake(reply(GOOD))), learned={})._local_route("x", "visitor")
        self.assertEqual(r.intent, RT.CHAT)


class Boom:
    enabled = True

    def read(self, text):
        raise RuntimeError("boom")


class PilotWiringTests(FlowCase):
    """Pilot._route_job with a local brain: outside gate pass mode a local GATEPASS goes to the model; inside the
    mode the local model is never asked."""
    auto_mode = False

    def setUp(self):
        super().setUp()
        self.skey = self.model.sender_key(OWNER)

    def job(self, text):
        e = {"eid": 1, "text": text, "kind": "text", "media_type": "", "ts": self.clock.t, "message_id": "M1"}
        return self.p._route_job(OWNER, "owner", self.skey, [e], self.clock.t)

    def test_local_gatepass_outside_mode_goes_to_model_and_never_starts_the_mode(self):
        g = dict(GOOD, intent="gate_pass", ref="", kind="none")
        f = Fake(reply(g))
        self.p.router.local = brain(f)
        self.p.router.classify = None
        started = []
        self.p.flow.start_mode = lambda *a, **k: started.append(1)
        self.assertFalse(self.p.flow.mode_open(self.skey))
        gp_texts, gp_eids, model_eids, flow_needed, _ = self.job("hmm the thing from yesterday")
        self.assertEqual(len(f.bodies), 1)                      # the local model was asked
        self.assertEqual((model_eids, gp_texts, flow_needed, started), ({1}, [], False, []))

    def test_inside_gatepass_mode_the_local_model_is_never_called(self):
        self.say("/gp")
        self.assertTrue(self.p.flow.mode_open(self.skey))
        f = Fake(reply(GOOD))
        self.p.router.local = brain(f)
        self.job("hmm the thing from yesterday")
        self.assertEqual(f.bodies, [])

    def test_reading_that_raises_falls_back_to_claude(self):
        calls, cl = [], None
        r = RT.Router({}, classify=lambda p: calls.append(1) or {"intent": "CHAT", "confidence": 0.9}, local=Boom(), learned={})
        self.assertEqual((r.route("hmm the thing from yesterday", "", "owner").method, calls), ("model", [1]))


class WarmUpTests(unittest.TestCase):
    def test_same_options_as_a_real_call_but_one_token(self):
        f = Fake(reply(GOOD), reply(GOOD))
        b = brain(f)
        b.read("x")
        self.assertTrue(b.warm_up())
        real, warm = f.bodies
        for k in ("model", "think", "keep_alive", "format", "stream"):
            self.assertEqual(real[k], warm[k], k)
        self.assertEqual(real["options"]["num_ctx"], warm["options"]["num_ctx"])
        self.assertEqual((real["options"]["num_predict"], warm["options"]["num_predict"]), (200, 1))

    def test_long_timeout_and_not_counted(self):
        seen = []
        b = brain(lambda url, body, timeout: seen.append(timeout) or reply(GOOD))
        b.warm_up()
        self.assertEqual(seen, [60.0])
        self.assertEqual((b.calls, b.fallbacks), (0, 0))

    def test_failure_is_swallowed_retried_logged_and_leaves_no_cooldown(self):
        logs, t, waits = [], [0.0], []
        f = Fake(TimeoutError(), TimeoutError(), TimeoutError(), reply(GOOD))
        b = LB.LocalBrain({"local_brain": {"enabled": True}}, post=f, log=logs.append, clock=lambda: t[0],
                          sleep=waits.append)
        self.assertFalse(b.warm_up())
        self.assertEqual(logs, ["local_brain: warm-up retry 1", "local_brain: warm-up retry 2",
                                "local_brain: warm-up failed after 3 tries (up to ~4 min)"])
        self.assertEqual(waits, [20.0, 40.0])                   # bounded backoff, 3 tries in all
        self.assertEqual((b.calls, b.fallbacks), (0, 0))
        self.assertIsNotNone(b.read("x"))                       # no cooldown: the real call goes straight out
        ok = []
        LB.LocalBrain({"local_brain": {"enabled": True}}, post=Fake(reply(GOOD)), log=ok.append).warm_up()
        self.assertEqual(ok, ["local_brain: ready"])

    def test_retry_succeeds_when_memory_frees_up(self):
        logs, waits = [], []
        f = Fake(RuntimeError("bad_alloc"), reply(GOOD))
        b = LB.LocalBrain({"local_brain": {"enabled": True}}, post=f, log=logs.append, sleep=waits.append)
        self.assertTrue(b.warm_up())
        self.assertEqual(logs, ["local_brain: warm-up retry 1", "local_brain: ready"])
        self.assertEqual(waits, [20.0])

    def test_disabled_never_posts(self):
        f = Fake(reply(GOOD))
        self.assertFalse(brain(f, enabled=False).warm_up())
        self.assertEqual(f.bodies, [])


class PilotWarmUpTests(FlowCase):
    def start(self, enabled):
        import threading
        from unittest import mock
        done = threading.Event()
        self.cfg["local_brain"] = {"enabled": enabled}
        with mock.patch.object(LB.LocalBrain, "warm_up", lambda self_: done.set()):
            self.make_pilot()
            return done.wait(2)

    def test_thread_started_only_when_enabled(self):
        self.assertTrue(self.start(True))
        self.assertFalse(self.start(False))


if __name__ == "__main__":
    unittest.main()
