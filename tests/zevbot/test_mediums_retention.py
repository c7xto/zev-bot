"""Audit 23 Dec, M16: the 90-day limit, off by default. Every folder here is made by the test."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from zevbot import retention as R
from scripts import backup_private as B
from scripts import retention as CLI

NOW = time.time()
OLD = NOW - 120 * 86400


class Folders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ret_", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name).resolve()
        s = self.state = self.t / "state"
        self.cfg = {"paths": {"work_dir": str(s / "media")},
                    "gatepass": {"work_dir": str(s / "gp/work"), "out_dir": str(s / "gp/drafts"),
                                 "registry_dir": str(s / "registry"), "cards_dir": str(s / "gp/work/cards"),
                                 "ledger_path": str(s / "gp/drafts/k1/ledger.json")},
                    "approvals": {"enabled": True, "store_dir": str(s / "approvals"),
                                  "signatures_dir": str(self.t / "secure")},
                    "inbox": {"db_path": str(s / "inbox.db"), "bridge_messages_db": str(s / "bridge/messages.db")}}
        self.old = [self.file(p) for p in ("gp/work/k1/id.jpg", "gp/drafts/k1/GP-1.pdf", "gp/drafts/k1/GP-1.json",
                                           "gp/drafts/k1/GP-1__FINAL.pdf")]
        # a received photo is a gate pass file when the same bytes are in a gate pass work folder
        self.old.append(self.file("media/senders/h/2026-08-01/id.jpg", like="gp/work/k1/id.jpg"))
        others = [self.file("media/senders/h/2026-08-01/letter.pdf"), self.file("media/senders/h/2026-08-01/site.jpg"),
                  self.file("media/senders/h/2026-08-01/open.jpg", like="gp/work/k1/open.jpg")]
        self.kept = [self.file(p) for p in (
            "gp/work/k1/open.jpg", "gp/drafts/k1/GP-2.pdf", "gp/drafts/k1/GP-2.json", "gp/drafts/k1/ledger.json",
            "gp/drafts/k1/notes.txt", "gp/work/cards/DRIVER/vl_front.jpg", "gp/work/k1/Accounts/x.pdf",
            "gp/work/top.jpg", "media/capture/g/2026-08-01/c.jpg", "registry/card.jpg", "bridge/m.jpg",
            "elsewhere/id.jpg")]
        self.kept.append(self.file("gp/work/k1/new.jpg", NOW - 30 * 86400))
        self.kept += others
        self.approvals = s / "approvals/passes.json"
        self.approvals.parent.mkdir(parents=True)
        self.approvals.write_text(json.dumps({"passes": {
            "1": {"state": "DONE", "files": {"draft": str(s / "gp/drafts/k1/GP-1.pdf")}},
            "2": {"state": "AWAIT_CM", "files": {"draft": str(s / "gp/drafts/k1/GP-2.pdf")}}}}), encoding="utf-8")
        with contextlib.closing(sqlite3.connect(s / "inbox.db")) as con:
            con.execute("CREATE TABLE gp_requests (skey TEXT, data TEXT)")
            con.execute("INSERT INTO gp_requests VALUES ('k1', ?)", (json.dumps({"photos": ["open.jpg"]}),))
            con.commit()

    def file(self, rel, mtime=OLD, like=None) -> Path:
        p = self.state / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((like or rel).encode())
        os.utime(p, (mtime, mtime))
        return p

    def config(self, **retention) -> str:
        p = self.t / "config.json"
        p.write_text(json.dumps({**self.cfg, "retention": retention}), encoding="utf-8")
        return str(p)

    def run_cli(self, *args, **retention):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = CLI.main(["--config", self.config(**retention), *args])
        return rc, out.getvalue()

    def alive(self, files):
        return [p.name for p in files if p.exists()]

    def test_m16_the_dry_run_counts_per_folder_and_deletes_nothing(self):
        rc, text = self.run_cli(enabled=True)
        self.assertEqual(rc, 0)
        self.assertIn("work: 1 files", text)
        self.assertIn("drafts: 3 files", text)
        self.assertIn("media: 1 files", text)
        self.assertIn("gate pass photos only", text)
        for name in ("id.jpg", "GP-1", str(self.t)):
            self.assertNotIn(name, text)
        self.assertEqual(len(self.alive(self.old + self.kept)), len(self.old + self.kept))

    def test_m16_off_by_default_delete_changes_nothing(self):
        rc, text = self.run_cli("--delete")
        self.assertEqual(rc, 1)
        self.assertIn("retention is off", text)
        self.assertEqual(len(self.alive(self.old)), len(self.old))

    def test_m16_switched_on_it_deletes_only_what_is_past_the_limit(self):
        rc, _ = self.run_cli("--delete", enabled=True, days=1)          # under 90 is read as 90
        self.assertEqual(rc, 0)
        self.assertEqual(self.alive(self.old), [])
        self.assertEqual(len(self.alive(self.kept)), len(self.kept))
        self.assertTrue(self.approvals.exists())

    def test_m16_a_junction_is_never_followed(self):
        link = self.state / "gp/work/k1/link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.state / "elsewhere")], check=True,
                           capture_output=True)
            self.addCleanup(os.rmdir, link)
        else:
            os.symlink(self.state / "elsewhere", link)
        self.run_cli("--delete", enabled=True)
        self.assertTrue((self.state / "elsewhere/id.jpg").exists())

    def test_m16_unreadable_open_passes_stop_everything(self):
        self.approvals.write_text("{not json", encoding="utf-8")
        rc, text = self.run_cli("--delete", enabled=True)
        self.assertEqual(rc, 1)
        self.assertIn("nothing changed", text)
        self.assertEqual(len(self.alive(self.old)), len(self.old))

    def test_m16_a_missing_pass_list_stops_everything(self):
        self.approvals.unlink()
        rc, text = self.run_cli("--delete", enabled=True)
        self.assertEqual(rc, 1)
        self.assertIn("nothing changed", text)
        self.assertEqual(len(self.alive(self.old)), len(self.old))

    # ---- the USB copy
    def copy_to_usb(self, *args, **retention):
        usb = self.t / "usb"
        usb.mkdir(exist_ok=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.main(["--target", str(usb), "--source", str(self.state), "--config", self.config(**retention), *args])
        return rc, out.getvalue(), usb / B.FOLDER / "state"

    def test_m16_the_usb_copy_keeps_old_files_until_its_own_switch_is_on(self):
        rc, _, copy = self.copy_to_usb("--init", enabled=False, usb=False)
        self.assertEqual(rc, 0)
        self.assertTrue((copy / "gp/work/k1/id.jpg").exists())
        rc, text, _ = self.copy_to_usb(usb=True)
        self.assertEqual(rc, 0, text)
        self.assertFalse((copy / "gp/work/k1/id.jpg").exists())
        self.assertTrue((copy / "gp/work/k1/open.jpg").exists())
        self.assertFalse((copy / "media/senders/h/2026-08-01/id.jpg").exists())
        self.assertTrue((copy / "media/senders/h/2026-08-01/letter.pdf").exists())
        self.assertTrue((copy / "registry/card.jpg").exists())
        self.assertTrue((self.state / "gp/work/k1/id.jpg").exists(), "the source is only read")

    def test_m16_the_clean_up_on_this_pc_does_not_trip_the_copys_ten_percent_guard(self):
        self.copy_to_usb("--init", enabled=True)
        self.run_cli("--delete", enabled=True)                   # 6 of the source's files go: more than 10%
        rc, text, copy = self.copy_to_usb(enabled=True)
        self.assertEqual(rc, 0, text)
        self.assertFalse((copy / "gp/work/k1/id.jpg").exists())


if __name__ == "__main__":
    unittest.main()
