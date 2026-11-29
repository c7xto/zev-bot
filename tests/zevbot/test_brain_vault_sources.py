"""The file index and mail attachments as vault sources, and skill edits showing up. Synthetic data only."""
from __future__ import annotations

import datetime as dt
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import fileindex as FI
from zevbot.brain import recall as R, vault as V
from tests.zevbot.test_brain_vault import SKILL, write_skill_home

STAMP = dt.datetime(2026, 1, 15, 12, 0).timestamp()


def make_index(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    con = FI.connect(folder / "files.sqlite")
    con.execute("INSERT INTO roots(id,label,path,kind,active,online) VALUES(1,'s','//host/share/tree','server',1,1)")
    con.execute("INSERT INTO dirs(id,root_id,rel,rel_key,present) VALUES(1,1,'SD/ABC/SD-ABC-0042/R1','a',1)")
    con.execute("INSERT INTO dirs(id,root_id,rel,rel_key,present) VALUES(2,1,'Accounts/SD','b',1)")

    def row(i, src, name, dir_id, ref="SD-ABC-0042", sha=None, mail=None):
        con.execute("INSERT INTO files(id,source,locator,root_id,dir_id,name,sha256,mtime,mail_date,message_id,from_domain,"
                    "ref_key,rev,kind,conf,present) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,'drawing',0.9,1)",
                    (i, src, f"loc{i}", 1 if src == "server" else None, dir_id, name, sha, STAMP, mail,
                     "18abc" if mail else None, "vendor.example" if mail else None, ref))
    row(1, "server", "SD-ABC-0042 gutter detail.pdf", 1, sha="ab" * 32)
    row(2, "gmail", "SD-ABC-0042 gutter markup.pdf", None, mail="2026-01-20T09:00:00")
    row(3, "gmail", "SD-ABC-0042 gutter detail.pdf", None, sha="ab" * 32, mail="2026-01-21T09:00:00")   # same bytes
    row(4, "server", "SD-ABC-0042 secret.pdf", 2)
    row(5, "gmail", "no reference name.pdf", None, ref=None, mail="2026-01-22T09:00:00")
    con.commit()
    con.close()


class Sources(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="vaultsrc-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        make_index(self.d / "fi")
        self.home = write_skill_home(self.d / "home")
        (self.d / "log.xlsx").write_bytes(b"synthetic")
        rows = mock.patch("zevbot.dc.masterlogs.MasterLogs.rows", return_value=[])      # an empty, readable log
        rows.start()
        self.addCleanup(rows.stop)
        self.cfg = {"paths": {"master_logs": str(self.d / "log.xlsx")}, "brain": {"vault": {"files": True}}, "file_index": {"dir": str(self.d / "fi")}}
        patch = mock.patch.object(V, "SKILL_NAMES", ["demo-skill"])
        patch.start()
        self.addCleanup(patch.stop)

    def build(self):
        return V.build(self.cfg, self.d / "vault", home=self.home, today="2026-02-01")

    def test_metadata_only_for_server_files_and_mail_attachments(self):
        s = self.build()
        self.assertEqual(s["by_type"]["file"], 1)
        self.assertEqual((s["sources"]["server_files"], s["sources"]["mail_attachments"]), (1, 1))
        text = (self.d / "vault" / "file" / "file-sd-abc-0042.md").read_text(encoding="utf-8")
        self.assertIn("on the server, dated 2026-01-15, SD/ABC/SD-ABC-0042/R1/SD-ABC-0042 gutter detail.pdf", text)
        self.assertIn("mail attachment, dated 2026-01-20, SD-ABC-0042 gutter markup.pdf", text)
        for bad in ("secret", "Accounts", "host", "vendor.example", "18abc", "no reference"):
            self.assertNotIn(bad, text)
        got = R.recall("which files do we have for SD ABC 42", 3, self.d / "vault")
        self.assertEqual(got[0]["id"], "file-sd-abc-0042")
        self.assertTrue(all("(src: file-index " in l for l in got[0]["text"].splitlines()))      # the note keeps all
        self.assertTrue(R.recall("gutter markup", 3, self.d / "vault"))                           # found by file name
        line = got[0]["text"].splitlines()[0]
        self.assertNotIn("src:", R._indexed(line))
        self.assertIn("gutter", R._indexed(line))

    def test_second_build_writes_nothing_and_off_removes_the_files(self):
        self.build()
        s = self.build()
        self.assertEqual((s["written"], s["removed"], s.get("index_rebuilt")), (0, 0, None))
        self.cfg["brain"]["vault"]["files"] = False
        self.assertEqual(self.build()["by_type"]["file"], 0)

    def test_an_unreachable_drive_keeps_the_file_notes_a_gone_store_removes_them(self):
        self.build()
        note = self.d / "vault" / "file" / "file-sd-abc-0042.md"
        drive = next(c for c in "QXWVUZ" if not Path(f"{c}:/").exists())
        self.cfg["file_index"] = {"dir": f"{drive}:/fileindex"}
        s = self.build()
        self.assertEqual(("files" in s["failed_sources"], s["removed"], note.is_file()), (True, 0, True))
        self.cfg["file_index"] = {"dir": str(self.d / "gone")}
        s = self.build()
        self.assertEqual(("files" in s["failed_sources"], note.is_file()), (False, False))

    def test_a_logged_reference_gets_the_files_in_its_submittal_note(self):
        note = V.Note(id="submittal-sd-abc-0042", type="submittal", title="t", ref="SD-ABC-0042", source="x")
        files = V.files_data(self.d / "fi" / "files.sqlite")
        V.attach_files([note], files)
        self.assertEqual(len(note.facts), 2)
        self.assertEqual(V.file_notes([note], files), [])

    def test_a_failed_log_read_never_turns_every_reference_into_a_file_note(self):
        self.assertIn("file", V.protected_types({"master_logs"}))

    def test_skill_and_reference_edits_show_up_on_the_next_build(self):
        self.build()
        base = self.home / ".claude" / "skills" / "demo-skill"
        (base / "SKILL.md").write_text(SKILL.replace("one per family", "one per zebrawood family"), encoding="utf-8")
        self.assertGreater(self.build()["written"], 0)
        self.assertTrue(R.recall("zebrawood", 3, self.d / "vault"))
        (base / "references").mkdir()
        (base / "references" / "notes.md").write_text("# Ref\n\n## Colours\n- Use vermilion stamps.\n", encoding="utf-8")
        self.build()
        self.assertTrue(R.recall("vermilion", 3, self.d / "vault"))
        (base / "references" / "notes.md").write_text("# Ref\n\n## Colours\n- Use cobalt stamps.\n", encoding="utf-8")
        self.build()
        self.assertTrue(R.recall("cobalt", 3, self.d / "vault"))
        self.assertFalse(R.recall("vermilion", 3, self.d / "vault"))


if __name__ == "__main__":
    unittest.main()
