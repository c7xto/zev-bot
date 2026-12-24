"""Files page of the panel: auth, read-only store, Accounts filter, no full paths, lookup grouping, rate limit,
empty states, and the vault Files section (brain.vault.files). Synthetic data only."""
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot import fileindex as FI
from zevbot.brain import vault as V
from zevbot.panel import filesview as FV
from tests.zevbot.test_panel_server import PanelCase

ROOT = r"\\fileserver\Submittals"            # a full UNC path that must never appear in any answer
SHA = "ab" * 32
NOW = 1_800_000_000.0


def seed(db: Path, store: Path | None = None):
    con = FI.connect(db)
    con.execute("INSERT INTO roots(id,label,path,kind,active,online,last_ok_at,last_full_at) VALUES(1,'server1',?,'server',1,1,?,?)",
                (ROOT, NOW - 60, NOW - 3600))
    con.execute("INSERT INTO dirs(id,root_id,rel,rel_key,present,listed_at) VALUES(1,1,'SD/MEC/SD-MEC-0046/R1',?,1,?)",
                ("sd/mec/sd-mec-0046/r1", NOW))
    con.execute("INSERT INTO dirs(id,root_id,rel,rel_key,present,listed_at) VALUES(2,1,'Accounts Data/Payroll',?,1,?)",
                ("accounts data/payroll", NOW))
    con.execute("INSERT INTO meta(name,value) VALUES('last_restat_at',?)", (str(NOW - 600),))

    def row(i, src, loc, name, dir_id, rev, kind, code, sha, hs, first, flags="", mid=None, size=1000):
        con.execute("INSERT INTO files(id,source,locator,root_id,dir_id,name,name_safe,ext,size,sha256,hash_state,ref_type,disc,num,"
                    "ref_key,rev,kind,code,conf,present,first_seen,last_seen,flags,message_id,from_domain) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,'SD','MEC',46,'SD-MEC-0046',?,?,?,0.9,1,?,?,?,?,?)",
                    (i, src, loc, 1 if src == "server" else None, dir_id, name, name, name.rsplit(".", 1)[-1], size, sha, hs,
                     rev, kind, code, first, first, flags, mid, "consultant.example" if mid else None))
    row(1, "server", "a1", "SD-MEC-0046-R1.pdf", 1, 1, "submitted", None, "cd" * 32, "done", NOW - 500)
    row(2, "server", "a2", "SD-MEC-0046-R1 - C - CS.pdf", 1, 1, "cs", "C", None, "pending", NOW - 400, flags="stale")
    row(3, "server", "a3", "SD-MEC-0046-R2.pdf", 1, 2, "submitted", None, None, "pending", NOW - 300)
    row(4, "gmail", "m1/0/SD-MEC-0046-R2-comments.pdf", "SD-MEC-0046-R2-comments.pdf", None, 2, "comment_sheet", None, SHA, "done",
        NOW - 200, mid="18c0ffee", size=2 * 1048576)
    row(5, "server", "a5", "payroll Accounts SD-MEC-0046.pdf", 2, 1, "other", None, None, "pending", NOW - 100)
    row(6, "server", "a6", "Accounts-note SD-MEC-0046.pdf", 1, 1, "other", None, None, "pending", NOW - 90)
    con.execute("INSERT INTO blobs(sha256,size,pages) VALUES(?,?,?)", ("cd" * 32, 1000, 7))
    con.commit()
    con.close()
    if store is not None:
        d = store / SHA[:2]
        d.mkdir(parents=True)
        (d / f"{SHA}.pdf").write_bytes(b"x")


class FilesCase(PanelCase):
    def setUp(self):
        super().setUp()
        self.fi = self.tmp / "fileindex"
        self.store = self.tmp / "blobs"
        cfg = self.cfg()
        cfg["file_index"] = {"dir": str(self.fi), "store_dir": str(self.store)}
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    def seeded(self):
        self.fi.mkdir(exist_ok=True)
        seed(self.fi / "files.sqlite", self.store)
        return self.logged_in()


class ApiTests(FilesCase):
    def test_login_is_required(self):
        for path in ("files", "files/lookup?ref=SD-MEC-0046"):
            st, _, _ = self.c.req("GET", "/api/" + path)
            self.assertEqual(st, 401)

    def test_health_counts(self):
        c = self.seeded()
        st, d = c.get("files")
        self.assertEqual(st, 200)
        h = d["health"]
        self.assertEqual((h["server_files"], h["hashed"], h["pending"]), (3, 1, 2))      # the two Accounts rows are not counted
        self.assertEqual((h["mail_rows"], h["downloaded"], h["downloaded_bytes"]), (1, 1, 2 * 1048576))
        self.assertEqual((h["roots_total"], h["roots_online"]), (1, 1))
        self.assertEqual(h["last_full_at"], NOW - 3600)
        self.assertEqual(h["last_restat_at"], NOW - 600)
        self.assertEqual([e["count"] for e in h["errors"]], [1])                          # the one stale row

    def test_no_full_paths_or_accounts_anywhere(self):
        c = self.seeded()
        blob = json.dumps(c.get("files")[1]) + json.dumps(c.get("files/lookup?ref=SD-MEC-0046")[1])
        for bad in ("fileserver", "\\\\", "Accounts", "accounts", "payroll", "consultant.example", "@", "18c0ffee"):
            self.assertNotIn(bad, blob)
        self.assertIn("SD/MEC/SD-MEC-0046/R1", blob)                                     # a folder relative to its root is fine

    def test_recent_newest_first_and_capped(self):
        c = self.seeded()
        r = c.get("files")[1]["recent"]
        self.assertEqual([x["name"] for x in r][:2], ["SD-MEC-0046-R2-comments.pdf", "SD-MEC-0046-R2.pdf"])
        self.assertEqual({x["source"] for x in r}, {"mail", "server"})
        self.assertLessEqual(len(r), FV.RECENT_MAX)

    def test_store_is_opened_read_only_and_not_held(self):
        c = self.seeded()
        db = self.fi / "files.sqlite"
        before = db.stat().st_mtime_ns
        c.get("files")
        c.get("files/lookup?ref=SD-MEC-0046")
        self.assertEqual(db.stat().st_mtime_ns, before)
        con = sqlite3.connect(db)                                                          # not locked by the panel
        con.execute("BEGIN IMMEDIATE")
        con.rollback()
        con.close()
        v = FV.FilesView(self.panel.cfg.load)
        con, _ = v._open()
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("INSERT INTO meta(name,value) VALUES('x','y')")
        con.close()

    def test_no_write_verbs(self):
        c = self.seeded()
        st, _ = c.post("files/lookup", {"ref": "SD-MEC-0046"})
        self.assertEqual(st, 404)

    def test_lookup_input_is_checked(self):
        c = self.seeded()
        self.assertEqual(c.get("files/lookup?ref=")[0], 400)
        self.assertEqual(c.get("files/lookup?ref=" + "A" * 200)[0], 400)
        self.assertEqual(c.get("files/lookup?ref=hello%20there")[0], 400)

    def test_lookup_is_rate_limited(self):
        c = self.seeded()
        codes = [c.get("files/lookup?ref=SD-MEC-0046")[0] for _ in range(FV.RATE_MAX + 2)]
        self.assertEqual(codes[:FV.RATE_MAX], [200] * FV.RATE_MAX)
        self.assertEqual(codes[-1], 429)


class LookupTests(FilesCase):
    def test_grouped_by_rev_newest_first(self):
        c = self.seeded()
        st, d = c.get("files/lookup?ref=sd-mec-46")
        self.assertEqual(st, 200)
        self.assertEqual(d["ref"], "SD-MEC-0046")
        self.assertEqual([g["rev"] for g in d["groups"]], [2, 1])
        r2, r1 = d["groups"][0]["rows"], d["groups"][1]["rows"]
        self.assertEqual({(x["source"], x["kind"]) for x in r2}, {("server", "submitted"), ("mail", "comment_sheet")})
        mail = next(x for x in r2 if x["source"] == "mail")
        self.assertTrue(mail["local_copy"])
        self.assertEqual(next(x for x in r1 if x["kind"] == "submitted")["pages"], 7)
        cs = next(x for x in r1 if x["kind"] == "cs")
        self.assertEqual((cs["state"], cs["code"]), ("stale", "C"))
        self.assertEqual(d["count"], 4)

    def test_local_copy_false_when_file_missing(self):
        c = self.seeded()
        shutil.rmtree(self.store)
        d = c.get("files/lookup?ref=SD-MEC-0046")[1]
        mail = next(x for g in d["groups"] for x in g["rows"] if x["source"] == "mail")
        self.assertFalse(mail["local_copy"])

    def test_unknown_ref_is_empty_not_error(self):
        c = self.seeded()
        st, d = c.get("files/lookup?ref=SD-MEC-0999")
        self.assertEqual((st, d["count"], d["groups"]), (200, 0, []))


class EmptyStateTests(FilesCase):
    def test_missing_store_is_friendly(self):
        c = self.logged_in()
        st, d = c.get("files")
        self.assertEqual((st, d["exists"]), (200, False))
        st, d = c.get("files/lookup?ref=SD-MEC-0046")
        self.assertEqual((st, d["exists"]), (200, False))

    def test_empty_store_shows_zeroes(self):
        self.fi.mkdir()
        FI.connect(self.fi / "files.sqlite").close()
        c = self.logged_in()
        d = c.get("files")[1]
        self.assertTrue(d["exists"])
        self.assertEqual((d["health"]["server_files"], d["recent"], d["health"]["last_full_at"]), (0, [], None))

    def test_garbage_store_is_unreadable_not_a_500(self):
        self.fi.mkdir()
        (self.fi / "files.sqlite").write_bytes(b"not a database" * 50)
        c = self.logged_in()
        st, d = c.get("files")
        self.assertEqual(st, 200)
        self.assertNotIn("health", d)

    def test_page_script_has_no_innerhtml(self):
        js = (Path(FV.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("async files()", js)
        self.assertNotIn("innerHTML", js[js.index("async files()"):js.index("async activity()")])


class VaultFilesTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="vaultfiles-"))
        seed(self.d / "files.sqlite")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_files_data_is_capped_cited_and_clean(self):
        lines = V.files_data(self.d / "files.sqlite")["SD-MEC-0046"]
        self.assertTrue(all("(src: file-index " in x for x in lines))
        text = "\n".join(lines)
        for bad in ("fileserver", "Accounts", "payroll", "consultant.example"):
            self.assertNotIn(bad, text)
        self.assertIn("sha=" + SHA[:12], text)
        self.assertTrue(lines[0].startswith("File: Rev 2"))

    def test_cap_of_twelve(self):
        con = sqlite3.connect(self.d / "files.sqlite")
        for i in range(30):
            con.execute("INSERT INTO files(source,locator,name,ref_type,disc,num,ref_key,rev,kind,present) "
                        "VALUES('server',?,?,'SD','MEC',46,'SD-MEC-0046',3,'other',1)", (f"x{i}", f"n{i}.pdf"))
        con.commit()
        con.close()
        self.assertEqual(len(V.files_data(self.d / "files.sqlite")["SD-MEC-0046"]), V.FILES_PER_REF)

    def test_attach_only_to_submittal_notes(self):
        a = V.Note(id="s", type="submittal", title="t", ref="SD-MEC-0046", source="x")
        b = V.Note(id="l", type="letter", title="t", ref="SD-MEC-0046", source="x")
        V.attach_files([a, b], {"SD-MEC-0046": ["File: x (src: file-index sha=1)"]})
        self.assertEqual((len(a.facts), len(b.facts)), (1, 0))

    def test_missing_store_is_skipped_not_frozen(self):
        cfg = {"brain": {"vault": {"files": True}}, "file_index": {"dir": str(self.d / "nope")}}
        _notes, info = V.collect(cfg, home=self.d, log=lambda *a: None)
        self.assertTrue(any("File index: store missing" in x for x in info["skipped"]))
        self.assertNotIn("files", info["failed"])
        self.assertEqual(V.protected_types({"files"} & info["failed"]), set())     # the other sources fail here (no paths)

    def test_read_error_still_protects_submittal_notes(self):
        (self.d / "bad").mkdir()
        (self.d / "bad" / "files.sqlite").write_bytes(b"not a database" * 50)
        cfg = {"brain": {"vault": {"files": True}}, "file_index": {"dir": str(self.d / "bad")}}
        _notes, info = V.collect(cfg, home=self.d, log=lambda *a: None)
        self.assertIn("files", info["failed"])
        self.assertIn("submittal", V.protected_types(info["failed"]))

    def test_accounts_in_root_path_or_locator_is_skipped(self):
        con = sqlite3.connect(self.d / "files.sqlite")
        con.execute("UPDATE files SET locator='x/Accounts/y' WHERE id=3")
        con.execute("UPDATE roots SET path='C:/Accounts Data/root' WHERE id=1")
        con.commit()
        con.close()
        facts = V.files_data(self.d / "files.sqlite")
        self.assertEqual(facts.get("SD-MEC-0046", []), [x for x in facts.get("SD-MEC-0046", []) if "Accounts" not in x])
        self.assertTrue(all("on the server" not in x for x in facts.get("SD-MEC-0046", [])))

    def test_setting_defaults_off(self):
        from zevbot.panel import settingsdef as SD
        self.assertIs(SD.BY_KEY["brain.vault.files"].default, False)


if __name__ == "__main__":
    unittest.main()
