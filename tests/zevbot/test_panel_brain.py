"""Brain tab: call log (metadata only), BrainView sources, the /api/brain route and brain_summary. Synthetic data only."""
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from zevbot.brain import events as EV
from zevbot.brain import local as LB
from zevbot.panel import brainview as BV
from zevbot.panel.brainview import BrainView, brain_summary
from tests.zevbot.test_local_brain import GOOD, Fake, reply
from tests.zevbot.test_panel_server import PanelCase

SECRET = "SECRETTEXT +971501234567 Mohammed"
PS = {"models": [{"name": "qwen3.5:4b", "size": 4 * 1073741824, "size_vram": 3 * 1073741824,
                  "expires_at": "2318-01-01T00:00:00Z"}]}


def tmpdir():
    d = tempfile.TemporaryDirectory()
    return d, Path(d.name)


def lb(post, path, enabled=True, clock=None):
    b = LB.LocalBrain({"local_brain": {"enabled": enabled}}, post=post, clock=clock or time.monotonic)
    b.events_path = path
    return b


class EventLogTests(unittest.TestCase):
    def setUp(self):
        self.d, self.p = tmpdir()
        self.f = self.p / "brain" / "local_calls.jsonl"

    def tearDown(self):
        self.d.cleanup()

    def test_record_writes_only_metadata_fields(self):
        EV.record(self.f, "router", "answered", 412.7, False, now=100.0)
        line = json.loads(self.f.read_text().strip())
        self.assertEqual(line, {"ts": 100.0, "site": "router", "outcome": "answered", "ms": 412, "fallback": False})

    def test_unknown_site_or_outcome_is_refused(self):
        EV.record(self.f, SECRET, "answered", 1, False)
        EV.record(self.f, "router", SECRET, 1, False)
        self.assertFalse(self.f.exists())

    def test_log_is_capped(self):
        for i in range(EV.MAX_LINES + EV.SLACK + 5):
            EV.record(self.f, "router", "answered", i, False, now=float(i))
        lines = self.f.read_text().splitlines()
        self.assertLessEqual(len(lines), EV.MAX_LINES + EV.SLACK)
        self.assertGreaterEqual(len(lines), EV.MAX_LINES)
        self.assertEqual(json.loads(lines[-1])["ms"], EV.MAX_LINES + EV.SLACK + 4)   # newest kept

    def test_read_drops_extra_keys_and_garbage(self):
        self.f.parent.mkdir(parents=True)
        self.f.write_text("not json\n" + json.dumps({"ts": 1, "site": "router", "outcome": "answered", "ms": 5,
                                                     "fallback": False, "text": SECRET}) + "\n"
                          + json.dumps({"ts": 2, "site": "evil", "outcome": "answered", "ms": 5, "fallback": False}) + "\n"
                          + json.dumps({"ts": 3, "site": "router", "outcome": "answered", "ms": True, "fallback": False}) + "\n")
        out = EV.read(self.f)
        self.assertEqual(out, [{"ts": 1.0, "site": "router", "outcome": "answered", "ms": 5, "fallback": False}])
        self.assertNotIn("SECRET", json.dumps(out))

    def test_read_missing_file(self):
        self.assertEqual(EV.read(self.f), [])


class LocalCallLoggingTests(unittest.TestCase):
    def setUp(self):
        self.d, self.p = tmpdir()
        self.f = self.p / "local_calls.jsonl"

    def tearDown(self):
        self.d.cleanup()

    def rows(self):
        return EV.read(self.f)

    def test_answered_confident_has_no_fallback(self):
        lb(Fake(reply(GOOD)), self.f).read(SECRET)
        r = self.rows()
        self.assertEqual([(e["site"], e["outcome"], e["fallback"]) for e in r], [("router", "answered", False)])

    def test_answered_unconfident_counts_as_fallback(self):
        unclear = dict(GOOD, intent="unclear", needs_clarification=True, ref="", kind="none")
        lb(Fake(reply(unclear)), self.f).read(SECRET)
        self.assertEqual([(e["outcome"], e["fallback"]) for e in self.rows()], [("answered", True)])

    def test_timeout_then_cooldown_are_logged(self):
        b = lb(Fake(TimeoutError()), self.f)
        b.read(SECRET)
        b.read(SECRET)                           # inside the cooldown: not even asked
        self.assertEqual([(e["outcome"], e["fallback"]) for e in self.rows()], [("timed_out", True), ("cooldown", True)])

    def test_bad_json_is_logged(self):
        lb(Fake(reply("nope"), reply("still nope")), self.f).read(SECRET)
        self.assertEqual([e["outcome"] for e in self.rows()], ["bad_json"])

    def test_material_site(self):
        b = lb(Fake(reply({"items": []}), TimeoutError(), reply("x")), self.f)
        b.ask_json("lines " + SECRET, {})
        b.ask_json("lines", {})
        self.assertEqual([(e["site"], e["outcome"]) for e in self.rows()],
                         [("material", "answered"), ("material", "timed_out")])

    def test_material_bad_json(self):
        lb(Fake(reply("[1,2]")), self.f).ask_json("lines", {})
        self.assertEqual([e["outcome"] for e in self.rows()], ["bad_json"])

    def test_warmup_events(self):
        lb(Fake(reply("{}")), self.f).warm_up()
        lb(Fake(TimeoutError()), self.f).warm_up()
        self.assertEqual([(e["site"], e["outcome"]) for e in self.rows()], [("warmup", "ready"), ("warmup", "unreachable")])

    def test_latency_comes_from_the_clock(self):
        ticks = iter([10.0, 10.25])
        lb(Fake(reply(GOOD)), self.f, clock=lambda: next(ticks)).read("hello")
        self.assertEqual(self.rows()[0]["ms"], 250)

    def test_log_never_contains_message_text(self):
        b = lb(Fake(reply(GOOD), TimeoutError(), reply("x")), self.f)
        b.read(SECRET)
        b.ask_json(SECRET, {})
        b.read(SECRET)
        raw = self.f.read_text()
        for bad in ("SECRET", "971", "Mohammed", "PRQ"):
            self.assertNotIn(bad, raw)

    def test_no_events_path_writes_nothing_and_flag_off_logs_nothing(self):
        b = LB.LocalBrain({"local_brain": {"enabled": True}}, post=Fake(reply(GOOD)))
        self.assertIsNone(b.events_path)
        b.read("hi")
        off = lb(Fake(reply(GOOD)), self.f, enabled=False)
        off.read("hi")
        self.assertFalse(self.f.exists())

    def test_a_broken_log_never_breaks_the_call(self):
        blocker = self.p / "blocker"
        blocker.write_text("file, not a folder")
        out = lb(Fake(reply(GOOD)), blocker / "x.jsonl").read("hi")
        self.assertEqual(out["intent"], "file_request")


class BrainViewTests(unittest.TestCase):
    def setUp(self):
        self.d, self.dir = tmpdir()
        self.now = 1_000_000.0
        self.calls = {"ps": 0, "gpu": 0}

    def tearDown(self):
        self.d.cleanup()

    def view(self, ps=PS, gpu="1500, 6141, 37\n", cfg=None):
        def get(url, timeout):
            self.calls["ps"] += 1
            self.assertEqual(url, BV.OLLAMA_PS)
            if isinstance(ps, Exception):
                raise ps
            return ps

        def run(cmd, timeout):
            self.calls["gpu"] += 1
            self.assertEqual(cmd, BV.GPU_CMD)
            self.assertEqual(timeout, 2.0)
            if isinstance(gpu, Exception):
                raise gpu
            return gpu
        return BrainView(self.dir, lambda: cfg or {}, lambda: self.now, get, run)

    def test_percentile_nearest_rank(self):
        self.assertEqual(BV.percentile(list(range(1, 101)), 0.95), 95)
        self.assertEqual(BV.percentile([7], 0.95), 7)
        self.assertIsNone(BV.percentile([], 0.95))

    def test_counters_ignore_warmup_and_count_fallbacks(self):
        ev = [{"ts": 1.0, "site": "warmup", "outcome": "ready", "ms": 9000, "fallback": False}] + [
            {"ts": 2.0 + i, "site": "router", "outcome": "answered", "ms": 100 * (i + 1), "fallback": i == 0}
            for i in range(4)]
        c = BV.counters(ev)
        self.assertEqual((c["calls"], c["avg_ms"], c["p95_ms"], c["fallback_rate"]), (4, 250, 400, 0.25))

    def test_counters_empty(self):
        self.assertEqual(BV.counters([])["fallback_rate"], None)

    def test_gpu_parsed_and_cached_for_two_seconds(self):
        v = self.view()
        self.assertEqual(v.gpu(), {"used_mb": 1500, "total_mb": 6141, "util_pct": 37})
        self.now += 1.9
        v.gpu()
        self.assertEqual(self.calls["gpu"], 1)
        self.now += 0.2
        v.gpu()
        self.assertEqual(self.calls["gpu"], 2)

    def test_gpu_failures_give_none(self):
        for err in (FileNotFoundError(), subprocess.TimeoutExpired("nvidia-smi", 2)):
            self.assertIsNone(self.view(gpu=err).gpu())
        self.assertIsNone(self.view(gpu="garbage\n").gpu())
        self.assertIsNone(self.view(gpu="").gpu())

    def test_ollama_model_fields(self):
        self.now = 1_000_000.0
        m = self.view().ollama()["models"][0]
        self.assertEqual((m["name"], m["size_mb"], m["gpu_pct"], m["unload_in_s"]), ("qwen3.5:4b", 4096, 75, None))

    def test_ollama_unload_countdown(self):
        from datetime import datetime, timezone
        exp = datetime.fromtimestamp(self.now + 300, timezone.utc).isoformat()
        ps = {"models": [dict(PS["models"][0], expires_at=exp)]}
        self.assertEqual(self.view(ps=ps).ollama()["models"][0]["unload_in_s"], 300)

    def test_ollama_down_and_cached(self):
        v = self.view(ps=OSError())
        self.assertEqual(v.ollama(), {"reachable": False, "models": []})
        v.ollama()
        self.assertEqual(self.calls["ps"], 1)

    def test_config_flags_and_last_warmup(self):
        EV.record(self.dir / EV.FILE, "warmup", "ready", 5000, False, now=50.0)
        EV.record(self.dir / EV.FILE, "warmup", "unreachable", 9, True, now=60.0)
        cfg = {"local_brain": {"enabled": True, "model": "m", "timeout_s": 6, "cooldown_s": 120}}
        c = self.view(cfg=cfg).config(EV.read(self.dir / EV.FILE))
        self.assertEqual((c["enabled"], c["timeout_s"], c["cooldown_s"]), (True, 6, 120))
        self.assertEqual(c["last_event"], {"text": "unreachable", "ts": 60.0})
        self.assertFalse(self.view().config([])["enabled"])

    def test_vault_missing(self):
        self.assertEqual(self.view().vault(), {"built": False})

    def test_vault_present_keeps_only_known_fields(self):
        (self.dir / "vault").mkdir()
        (self.dir / "vault" / "_stats.json").write_text(json.dumps({
            "built_at": "2026-11-23T10:00:00", "notes_total": 42, "notes_by_type": {"person": 3, "bad": "x"},
            "sources": {"gmail": 10}, "bench": {"recall_at_3": 0.8}, "secret": SECRET}), encoding="utf-8")
        v = self.view().vault()
        self.assertEqual((v["built"], v["notes_total"], v["recall_at_3"]), (True, 42, 0.8))
        self.assertEqual(v["notes_by_type"], {"person": 3})
        self.assertNotIn("SECRET", json.dumps(v))

    def test_training_missing_and_present(self):
        self.assertEqual(self.view().training(), {"started": False})
        (self.dir / "training").mkdir()
        (self.dir / "training" / "status.json").write_text(json.dumps({
            "phase": "lora", "step": 10, "total_steps": 100, "loss": [2.0, 1.5, "x", 1.0], "eval_score": 0.7,
            "note": SECRET}), encoding="utf-8")
        t = self.view().training()
        self.assertEqual((t["phase"], t["step"], t["loss"], t["eval_score"]), ("lora", 10, [2.0, 1.5, 1.0], 0.7))
        self.assertNotIn("SECRET", json.dumps(t))

    def test_reads_are_confined_to_the_brain_folder(self):
        (self.dir.parent / "outside.json").write_text('{"a": 1}', encoding="utf-8")
        self.assertIsNone(BV._safe_json(self.dir, "../outside.json"))
        self.assertIsNone(BV._safe_json(self.dir, str(self.dir.parent / "outside.json")))
        (self.dir / "big.json").write_text(" " * (BV.MAX_JSON + 1), encoding="utf-8")
        self.assertIsNone(BV._safe_json(self.dir, "big.json"))
        (self.dir / "arr.json").write_text("[1]", encoding="utf-8")
        self.assertIsNone(BV._safe_json(self.dir, "arr.json"))

    def test_snapshot_feed_is_newest_first_without_warmup(self):
        f = self.dir / EV.FILE
        EV.record(f, "warmup", "ready", 1, False, now=1.0)
        for i in range(BV.FEED + 5):
            EV.record(f, "router", "answered", i, False, now=2.0 + i)
        s = self.view().snapshot()
        self.assertEqual(len(s["events"]), BV.FEED)
        self.assertEqual(s["events"][0]["ms"], BV.FEED + 4)
        self.assertTrue(all(e["site"] != "warmup" for e in s["events"]))
        self.assertEqual(s["spark"][-1], BV.FEED + 4)
        self.assertEqual(set(s["events"][0]), {"ts", "site", "outcome", "ms", "fallback"})


class SummaryTests(unittest.TestCase):
    def test_summary_counts_only_and_today_only(self):
        d, p = tmpdir()
        try:
            now = time.time()
            f = p / EV.FILE
            EV.record(f, "router", "answered", 999, False, now=now - 3 * 86400)      # not today
            for ms, fb in ((100, False), (200, True), (300, False), (400, False)):
                EV.record(f, "router", "answered", ms, fb, now=now)
            EV.record(f, "warmup", "ready", 7000, False, now=now)
            (p / "vault").mkdir()
            (p / "vault" / "_stats.json").write_text(json.dumps({"notes_total": 12, "bench": {"recall_at_3": 0.9}}))
            s = brain_summary(p, now=now)
            self.assertEqual(s, {"calls_today": 4, "fallback_rate": 0.25, "p95_ms": 400, "vault_notes": 12,
                                 "recall_at_3": 0.9, "training": "not started"})
            self.assertEqual(brain_summary(p / "none", now=now)["calls_today"], 0)
            self.assertIsNone(brain_summary(p / "none", now=now)["vault_notes"])
        finally:
            d.cleanup()


class BrainRouteTests(PanelCase):
    def setUp(self):
        super().setUp()
        self.brain_dir = self.tmp / "brain"          # the panel reads <state dir>/../brain
        self.panel.brain = BrainView(self.brain_dir, self.panel.cfg.load, self.clock, lambda u, t: PS,
                                     lambda c, t: "100, 6000, 5\n")

    def test_unauthenticated_request_is_refused(self):
        st, body = self.c.get("brain")
        self.assertEqual(st, 401)
        self.assertNotIn("events", body)

    def test_wrong_host_is_refused(self):
        self.logged_in()
        st, _, _ = self.c.req("GET", "/api/brain", headers={"Host": "evil.example:80"})
        self.assertEqual(st, 421)

    def test_authenticated_snapshot(self):
        EV.record(self.brain_dir / EV.FILE, "router", "answered", 300, False)
        st, d = self.logged_in().get("brain")
        self.assertEqual(st, 200)
        for k in ("ollama", "config", "gpu", "events", "spark", "counters", "vault", "training"):
            self.assertIn(k, d)
        self.assertEqual(d["gpu"]["total_mb"], 6000)
        self.assertEqual(d["events"][0]["outcome"], "answered")
        self.assertEqual(d["vault"], {"built": False})
        self.assertEqual(d["training"], {"started": False})

    def test_response_never_carries_text_from_the_log_file(self):
        f = self.brain_dir / EV.FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"ts": 1, "site": "router", "outcome": "answered", "ms": 3, "fallback": False,
                                 "text": SECRET, "number": "+971501234567"}) + "\n", encoding="utf-8")
        _, d = self.logged_in().get("brain")
        self.assertNotIn("SECRET", json.dumps(d))
        self.assertNotIn("971", json.dumps(d))

    def test_nav_has_brain_tab_and_script_serves(self):
        self.logged_in()
        st, _, body = self.c.req("GET", "/")
        self.assertIn(b'data-page="brain"', body)
        st, _, js = self.c.req("GET", "/static/app.js")
        self.assertIn(b"async brain()", js)

    def test_no_new_listener_beyond_loopback(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
