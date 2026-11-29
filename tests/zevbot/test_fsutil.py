"""A momentary Windows file lock (PermissionError from os.replace) must not lose an approvals store or gate pass
write. Such a lock was seen failing an approvals store test; injected into a gate pass write it reproduces the exact
failures of a flaky album request and driver pick. Synthetic data only."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import fsutil
from zevbot.approvals.store import Store
from zevbot.approvals.store import atomic_write as approvals_write
from zevbot.gatepass.ledger import atomic_write_bytes


def locked(times: int):
    """An os.replace that is refused `times` times, then works."""
    real, left = os.replace, [times]

    def replace(src, dst):
        if left[0] > 0:
            left[0] -= 1
            raise PermissionError(13, "Access is denied")
        real(src, dst)

    return mock.patch.object(fsutil.os, "replace", replace)


class TestReplaceRetrying(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def files(self):
        return sorted(p.name for p in self.tmp.iterdir())

    def pair(self):
        src, dst = self.tmp / "new", self.tmp / "old"
        src.write_text("new")
        dst.write_text("old")
        return src, dst

    def test_a_momentary_lock_is_waited_out(self):
        src, dst = self.pair()
        waits = []
        with locked(3):
            fsutil.replace_retrying(src, dst, sleep=waits.append)
        self.assertEqual((dst.read_text(), len(waits)), ("new", 3))

    def test_a_lasting_lock_is_still_raised_and_nothing_is_changed(self):
        src, dst = self.pair()
        waits = []
        with locked(10 ** 6), self.assertRaises(PermissionError):
            fsutil.replace_retrying(src, dst, sleep=waits.append)
        self.assertEqual((dst.read_text(), len(waits)), ("old", fsutil.REPLACE_TRIES - 1))

    def test_other_errors_are_not_retried(self):
        waits = []
        with self.assertRaises(FileNotFoundError):
            fsutil.replace_retrying(self.tmp / "missing", self.tmp / "old", sleep=waits.append)
        self.assertEqual(waits, [])

    def test_the_approvals_store_saves_through_a_lock(self):
        store = Store(self.tmp)
        with locked(2):
            with store.tx() as db:
                db["passes"]["4"] = {"id": "4"}
        self.assertEqual(store.get(4), {"id": "4"})

    def test_a_lasting_lock_leaves_no_temp_file(self):
        for write in (approvals_write, atomic_write_bytes):
            with self.subTest(write=write.__module__), locked(10 ** 6):
                with self.assertRaises(PermissionError):
                    write(self.tmp / "f.json", b"{}")
                self.assertEqual(self.files(), [])

    def test_a_gate_pass_file_is_written_through_a_lock(self):
        with locked(2):
            atomic_write_bytes(self.tmp / "ledger.json", b"{}")
        self.assertEqual((self.files(), (self.tmp / "ledger.json").read_bytes()), (["ledger.json"], b"{}"))


if __name__ == "__main__":
    unittest.main()
