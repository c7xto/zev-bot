"""H7: nothing under a folder whose name contains "Accounts" is listed, found, copied or sent. Temp folders only."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import filereq as FR
from zevbot import transmittals as TX

EXT = frozenset({"pdf"})


class AccountsGuard(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(os.path.realpath(self._t.name))
        for rel in ("ok/SD-LAN-0001 plan.pdf", "ok/SD-LAN-0001 accounts.pdf",
                    "Accounts/SD-LAN-0001 a.pdf", "x/y/Old ACCOUNTS data/SD-LAN-0001 b.pdf"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"%PDF-1.4 test")
        self.ask = FR.FileAsk("en", "SD-LAN-0001", refs=(("SD", "LAN", 1),))

    def listed(self):
        """Run with os.scandir recorded -> the folders that were listed."""
        seen, real = [], os.scandir

        def rec(p="."):
            seen.append(str(p).lower())
            return real(p)
        return seen, mock.patch("os.scandir", rec)

    def test_find_never_lists_the_folder_and_keeps_a_file_with_the_word(self):
        seen, patch = self.listed()
        with patch:
            found = FR.find(self.ask, [self.root], [], EXT)
        self.assertEqual(sorted(f.name for f in found.items), ["SD-LAN-0001 accounts.pdf", "SD-LAN-0001 plan.pdf"])
        self.assertFalse([p for p in seen if "accounts" in p])

    def test_guard_and_copy_refuse_under_any_root(self):
        inside = self.root / "Accounts" / "SD-LAN-0001 a.pdf"
        for root in (self.root, self.root / "Accounts"):
            self.assertEqual(FR.guard(inside, [root], [], EXT)[:2], (False, "denied"))
        with self.assertRaises(OSError):
            FR.copy_for_send(inside, self.root / "out", "t")
        self.assertFalse((self.root / "out").exists())

    def test_a_root_under_the_folder_is_dropped_and_never_walked(self):
        bad = self.root / "x" / "y" / "Old ACCOUNTS data"
        cfg = {"files": {"enabled": True, "request_roots": [str(bad)]}}
        self.assertEqual(FR.settings(cfg)["roots"], [])
        seen, patch = self.listed()
        with patch:
            self.assertEqual(FR.find(self.ask, [bad], [], EXT).items, [])
            self.assertEqual(TX.ref_dirs([str(bad)], ("SD", "LAN", 1)), [])
        self.assertEqual(seen, [])

    def test_the_reference_walk_skips_it(self):
        seen, patch = self.listed()
        with patch:
            dirs = TX.ref_dirs([str(self.root)], ("SD", "LAN", 1))
        self.assertEqual([Path(d).name for d in dirs], ["ok"])
        self.assertFalse([p for p in seen if "accounts" in p])


if __name__ == "__main__":
    unittest.main()
