"""JobStore is shared by the stream thread (intake), the job workers and the gate pass request store. Every
read and write must hold the store lock: unlocked reads on the shared sqlite connection raised InterfaceError
and returned wrong rows in the live test ('Got 0 photos'). This stress test failed before the fix."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from zevbot.gatepass.flow import RequestStore
from zevbot.jobs import JobStore


class TestJobStoreThreads(unittest.TestCase):
    def test_concurrent_reads_and_writes_are_safe_and_consistent(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = JobStore(Path(tmp.name) / "inbox.db")
        self.addCleanup(store.close)
        reqs = RequestStore(store)
        jid = None
        for i in range(2):
            eid = store.add_event(f"k{i}", "s" * 32, "dm", "media", f"m{i}", "image", "", 1.0 + i)
            jid = store.assign(eid, 30.0)
        errors, wrong, stop = [], [], threading.Event()

        def reader():
            while not stop.is_set():
                try:
                    if sum(1 for e in store.job_events(jid) if e["kind"] == "media") != 2:
                        wrong.append(1)
                    store.job(jid)
                    store.attachments(jid)
                    store.meta_get("last_alive")
                    store.was_down(5.0)
                    store.counts()
                    req = reqs.get("r" * 32)
                    if req is not None and not isinstance(req["data"].get("photos"), list):
                        wrong.append(1)
                except Exception as e:      # InterfaceError / ProgrammingError before the fix
                    errors.append(type(e).__name__)

        threads = [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        for i in range(400):
            store.heartbeat()
            eid = store.add_event(f"x{i}", "t" * 32, "dm", "text", f"x{i}", "", "hi", 10.0 + i)
            store.assign(eid, 0.0)
            reqs.put("r" * 32, "NEED_MATERIAL", {"photos": [f"p{i}.jpg"]})
        stop.set()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(wrong, [], "a reader saw the photo job without its 2 photos")


if __name__ == "__main__":
    unittest.main()
