"""M1: --status / --review only read. M30: a second bot exits at once. Temp folders, synthetic rows."""
import contextlib
import io
import json
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import onecopy, pilot, state


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = self.dir / "config.json"
        self.cfg.write_text(json.dumps({"chat": {"mode": "general"}, "bridge": {"host": "127.0.0.1",
                            "port": closed_port()}, "bridge_data_dir": str(self.dir / "bridge_data")}))
        for mod in (state, pilot):
            p = mock.patch.object(mod, "SESSIONS", self.dir / "sessions", create=True)
            p.start()
            self.addCleanup(p.stop)
        s = state.StateStore(recover=False)
        for key, status in (("a", "sending"), ("b", "deferred")):
            s.outbox_insert(key, "***0000", status)
        s.close()

    def rows(self):
        s = state.StateStore(recover=False)
        try:
            return {r[0]: r[1] for r in s._read("SELECT key, status FROM outbox").fetchall()}
        finally:
            s.close()

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = pilot.main(["--config", str(self.cfg), *args])
        return rc, out.getvalue()


class ReadOnlyCommands(Base):
    def test_status_and_review_change_no_row(self):
        for flag in ("--status", "--review"):
            rc, out = self.run_main(flag)
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.rows(), {"a": "sending", "b": "deferred"}, flag)


class Housekeeping(Base):
    """Review item 2: one failed heartbeat write must not end the heartbeat thread."""

    def test_heartbeat_goes_on_after_a_locked_database(self):
        cfg = json.loads(self.cfg.read_text())
        cfg["jobs"] = {"heartbeat_s": 1}
        self.cfg.write_text(json.dumps(cfg))
        calls = []

        def beat(store):
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.OperationalError("database is locked")

        class Stream:
            def __init__(self, *a, **k):
                pass

            def run(self, stop):
                stop.wait(3.6)
                stop.set()

        with mock.patch.object(pilot.JobStore, "heartbeat", beat), \
                mock.patch.object(pilot, "EventStream", Stream), \
                mock.patch.object(pilot.Pilot, "wait_for_bridge", lambda self, stop: True), \
                mock.patch.object(pilot.Pilot, "start", lambda self: {}), \
                mock.patch.object(pilot.Pilot, "drain_held", lambda self: None), \
                mock.patch("threading.excepthook", lambda a: None):
            rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertGreaterEqual(len(calls), 4, out)          # failed once, then twice more, then the exit beat


class OneCopy(Base):
    def test_second_start_exits_before_recovery(self):
        held = onecopy.take(self.dir / "sessions" / "pilot.lock")
        self.addCleanup(held.close)
        rc, out = self.run_main("--max-seconds", "1")
        self.assertEqual(rc, 3, out)
        self.assertIn("already running", out)
        self.assertEqual(self.rows(), {"a": "sending", "b": "deferred"})

    def test_lock_is_free_after_the_owner_closes(self):
        p = self.dir / "x.lock"
        first = onecopy.take(p)
        self.assertIsNone(onecopy.take(p))
        first.close()
        second = onecopy.take(p)
        self.assertIsNotNone(second)
        second.close()


if __name__ == "__main__":
    unittest.main()
