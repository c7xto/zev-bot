"""The brain page: counts and labels only. The redaction rule (no @, no phone-like digit run of 9+, no mail subject)
is tested on real-shaped data: a synthetic mail index whose subjects, senders and a lesson title are poisoned."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import names
from zevbot.brain import benchline, snapshot as S
from scripts import brain_page

SUBJECT = "Confidential price list for the Rashid villa project"
SUBJECT2 = "Re: pass for driver Ahmed 0501234567"


def make_index(path: Path) -> Path:
    con = sqlite3.connect(path)
    with con:
        con.execute("create table docs(id integer primary key, source text, ref_key text, title text)")
        con.execute("create table sources(path text primary key, kind text, mtime real, size integer, indexed_at text,"
                    " checked_at real, rows integer)")
        con.execute("create table gmail(message_id text primary key, subject text, from_addr text, date text, snippet text)")
        con.execute("create table sync_cursor(name text primary key, value text, updated_at text)")
        for k, t in [("SD-ARC-0001", "Secret drawing title"), ("SD-ARC-0001", "Secret drawing title R1"),
                     ("MAT-CIV-0002", "Cement")]:
            con.execute("insert into docs(source, ref_key, title) values ('master_logs', ?, ?)", (k, t))
        con.execute("insert into sources values ('C:/private/MASTER LOGS.xlsx', 'master_logs@7', 1.0, 2, "
                    "'2026-11-12T21:23:50+04:00', 1.0, 3)")
        con.execute("insert into gmail values ('m1', ?, 'ahmed@example.com', '2026-11-12T10:00:00+00:00', 'call 0501234567')",
                    (SUBJECT,))
        con.execute("insert into gmail values ('m2', ?, 'x@example.com', '2026-11-11T10:00:00+00:00', 'hi')", (SUBJECT2,))
        con.execute("insert into sync_cursor values ('gmail_last_sync', '2026-11-12T21:20:52+04:00', 'x')")
        con.execute("insert into sync_cursor values ('gmail_newest_date', '2026-11-12T16:40:13+00:00', 'x')")
    con.close()
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="brain-test-"))
        self.gi = make_index(self.tmp / "gmail_index.sqlite")
        self.cfg = {"paths": {"gmail_index": str(self.gi)}, "approvals": {"store_dir": str(self.tmp / "none")}}
        self.bdir = self.tmp / "brain"
        self.subjects = S.shingles(SUBJECT) | S.shingles(SUBJECT2)


class TestRedaction(unittest.TestCase):
    def test_unsafe_strings(self):
        for bad in ("ahmed@example.com", "name\uff20example.com", "0501234567", "+971 50 123 4567", "050-123-4567",
                    "id 123456789012"):
            self.assertTrue(S.unsafe(bad), bad)
        for ok in ("2026-11-12T21:23:50+04:00", "2026-11-12", "Gate pass from photo", "SD-ARC-0012", "L119", "98.7%"):
            self.assertIsNone(S.unsafe(ok), ok)

    def test_scrub_replaces_only_the_unsafe(self):
        clean, n = S.scrub({"a": ["x@y.com", "fine"], "b": "call 0501234567 now", "c": 5, "d": "see " + SUBJECT},
                           S.shingles(SUBJECT))
        self.assertEqual(n, 3)
        self.assertEqual(clean["a"], ["[removed]", "fine"])
        self.assertEqual(clean["c"], 5)
        self.assertEqual(S.violations(clean, S.shingles(SUBJECT)), [])


class TestRedactionGaps(unittest.TestCase):
    def test_phone_shapes_and_tricks(self):
        for bad in ("0501-23-4567", "050/123/4567", "050.123.4567", "050 123 4567", "0\u200b50\u200b123\u200b4567",
                    "\u0660\u0665\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667",
                    "\uff10\uff15\uff10\uff11\uff12\uff13\uff14\uff15\uff16\uff17",
                    "(050) 123-4567", "+971-50-123-4567"):
            self.assertEqual(S.unsafe(bad), "digit-run", repr(bad))
        for ok in ("2026-11-12T21:23:50+04:00", "2026-11-12", "1,301 tests", "refs 2,829"):
            self.assertIsNone(S.unsafe(ok), ok)

    def test_zero_width_at_sign_and_partial_subjects(self):
        self.assertTrue(S.unsafe("a\u200b@b"))
        subj = S.shingles(SUBJECT)
        self.assertTrue(S.holds_subject("see the price list for the Rashid villa", subj))       # part of the subject
        self.assertTrue(S.holds_subject("PRICE\u200b LIST for the rashid", subj))
        self.assertFalse(S.holds_subject("Gate pass from photo", subj))

    def test_lesson_categories_hide_the_text(self):
        d = Path(tempfile.mkdtemp()) / "L.md"
        d.write_text("- **Driver Ahmed Khan plate DUBAI 4533 pass was wrong.** more\n- **Arabic words missed.** x\n",
                     encoding="utf-8")
        ls = S.lessons(d)
        self.assertEqual([x["category"] for x in ls["newest"]], ["Arabic", "Gate pass"])
        self.assertNotIn("Ahmed", json.dumps(ls))
        self.assertNotIn("4533", json.dumps(ls))


class TestReviewTwo(Base):
    def test_render_never_creates_the_state_folder(self):
        from zevbot.brain import paths
        gone = self.tmp / "no_state"
        with mock.patch.object(paths, "state_root", return_value=gone):
            with self.assertRaises(FileNotFoundError):
                brain_page.render(None)
            self.assertFalse(gone.exists())
            self.assertEqual(paths.brain_dir(create=True), gone / "brain")
            self.assertFalse(gone.exists())

    def test_short_subjects_and_subjects_inside_longer_text(self):
        for subject, text in (("Invoice Mansoori", "see invoice mansoori today"),
                              ("Invoice Mansoori", "Invoice-Mansoori"),
                              ("Confidential offer", "A Confidential offer for you"),
                              ("Price list Rashid", "the price list rashid and more words here"),
                              ("Confidential", "very confidential note")):
            self.assertTrue(S.holds_subject(text, S.shingles(subject)), (subject, text))
        self.assertFalse(S.holds_subject("Invoice number five", S.shingles("Invoice Mansoori")))
        self.assertFalse(S.holds_subject("price list", S.shingles("Price list Rashid")))

    def test_short_subject_is_removed_from_the_snapshot(self):
        with mock.patch.object(S, "lessons", return_value={"count": 1, "lines": 1, "newest": [
                {"id": "L1", "category": "see Invoice Mansoori"}]}):
            con = sqlite3.connect(self.gi)
            with con:
                con.execute("insert into gmail values ('m9', 'Invoice Mansoori', 'q', '2026-11-13T10:00:00+00:00', 's')")
            con.close()
            snap = S.write(self.cfg, self.bdir, page=False)
        self.assertEqual(snap["lessons"]["newest"][0]["category"], "[removed]")

    def test_more_separators_and_format_characters(self):
        for bad in ("050\u2013123\u20134567", "050\u2014123\u20144567", "050\u2010123\u20114567", "050\u2212123\u22124567",
                    "050:123:4567", "050\u00b7123\u00b74567", "050\u2022123\u20224567", "050\u2024123\u20244567",
                    "0\u206650\u206712\u206834\u206956789", "05\u061c01234567", "050\u180e1234567", "050\u00ad1234567",
                    "050 \u2003 123 \u00a0 4567"):
            self.assertEqual(S.unsafe(bad), "digit-run", repr(bad))
        self.assertEqual(S.unsafe("a\u2066@\u2069b"), "at-sign")
        for ok in ("2026-11-12", "98.7%", "1,301 tests", "12:30", "3 of 12"):
            self.assertIsNone(S.unsafe(ok), ok)

    def test_a_subject_with_a_skill_label_keeps_the_label(self):
        con = sqlite3.connect(self.gi)
        with con:
            con.execute("insert into gmail values ('m8', 'Gate pass from photo for the site', 'q', "
                        "'2026-11-13T10:00:00+00:00', 's')")
            con.execute("insert into gmail values ('m7', 'DC lookup, English', 'q', '2026-11-13T10:00:00+00:00', 's')")
        con.close()
        snap = S.write(self.cfg, self.bdir, page=False)
        labels = {x["label"] for x in snap["skills"]}
        self.assertIn("Gate pass from photo", labels)
        self.assertIn("DC lookup, English", labels)
        self.assertEqual(snap["redacted_strings"], 0)

    def test_non_dict_f1_and_tests_json_do_not_stop_the_snapshot(self):
        self.bdir.mkdir()
        (self.bdir / "bench_history.jsonl").write_text(json.dumps({"at": "1", "f1": [1, 2], "groups": "x"}) + "\n",
                                                       encoding="utf-8")
        for bad in ("[1, 2]", "42", '"x"', "null", "\u00ff"):
            (self.bdir / "tests.json").write_text(bad, encoding="utf-8")
            snap = S.write(self.cfg, self.bdir, page=True)
            self.assertIsNone(snap["health"]["tests_last_run"])
            self.assertIsNone(snap["health"]["gatepass_f1"])
        self.assertTrue((self.bdir / "brain.html").exists())


class TestReviewThree(Base):
    def add_subjects(self, *subjects):
        con = sqlite3.connect(self.gi)
        with con:
            for i, subj in enumerate(subjects):
                con.execute("insert into gmail values (?, ?, 'q', '2026-11-13T10:00:00+00:00', 's')", (f"x{i}", subj))
        con.close()

    def test_subjects_never_rename_keys_or_blank_common_words(self):
        self.add_subjects("*** STATUS ***", "Status \U0001f600\U0001f600", "Update!!!!!!", "Hello there my friend again")
        snap = S.write(self.cfg, self.bdir, page=True)          # no KeyError from flat()
        data = json.loads((self.bdir / "brain.json").read_text(encoding="utf-8"))
        self.assertEqual(snap["redacted_strings"], 0)
        self.assertIn("status", data["skills"][0])               # the key is intact
        self.assertIn(data["skills"][0]["status"], ("live", "off"))
        self.assertNotIn("[removed]", json.dumps(data))
        self.assertTrue((self.bdir / "brain.html").exists())

    def test_keys_only_get_the_unsafe_check(self):
        clean, n = S.scrub({"status": "x", "a@b.com": 1}, S.shingles("status status status status"))
        self.assertIn("status", clean)
        self.assertEqual((n, "[removed]" in clean), (1, True))

    def test_short_subjects_are_guarded_without_blanking_words(self):
        self.add_subjects("Invoice Ali", "Confidential")
        con = sqlite3.connect(self.gi)
        subj = S._subjects(con)
        con.close()
        self.assertTrue(S.holds_subject("see invoice ali now", subj))
        self.assertTrue(S.holds_subject("so confidential", subj))
        self.assertFalse(S.holds_subject("status invoice report", subj))

    def test_one_word_subjects_that_are_common_are_skipped(self):
        self.add_subjects("Reminder!!!!!", "Submittal", "Mansoori Trading")
        con = sqlite3.connect(self.gi)
        subj = S._subjects(con)
        con.close()
        self.assertFalse(S.holds_subject("reminder submittal", subj))
        self.assertTrue(S.holds_subject("mansoori trading co", subj))


class TestSnapshot(Base):
    def test_counts_come_from_the_index(self):
        k = S.knowledge(self.cfg)
        self.assertEqual((k["refs"], k["revisions"], k["mails_indexed"], k["masterlogs_rows"]), (2, 3, 2, 3))
        self.assertEqual(k["newest_mail_date"], "2026-11-12")
        self.assertEqual(k["last_mail_sync"], "2026-11-12T21:20:52+04:00")
        self.assertIsNone(k["gate_passes_issued"])

    def test_snapshot_has_no_at_sign_phone_run_or_mail_subject(self):
        snap = S.write(self.cfg, self.bdir, page=False)
        raw = (self.bdir / "brain.json").read_text(encoding="utf-8")
        data = json.loads(raw)
        self.assertEqual(S.violations(data, self.subjects), [], "snapshot breaks the redaction rule")
        for needle in ("@", "\uff20", SUBJECT, SUBJECT2, "0501234567", "Secret drawing", "ahmed", "Rashid",
                       "MASTER LOGS.xlsx"):
            self.assertNotIn(needle, raw, needle)
        self.assertEqual(snap["redacted_strings"], 0)

    def test_a_poisoned_lesson_title_is_removed(self):
        bad = {"count": 1, "lines": 1, "newest": [{"id": "L1", "category": "Mail from ahmed@example.com"},
                                                   {"id": "L2", "category": "Re " + SUBJECT[:40] + " and 0501234567"}]}
        with mock.patch.object(S, "lessons", return_value=bad):
            snap = S.write(self.cfg, self.bdir, page=False)
        titles = [x["category"] for x in snap["lessons"]["newest"]]
        self.assertEqual(titles, ["[removed]", "[removed]"])
        self.assertEqual(snap["redacted_strings"], 2)
        data = json.loads((self.bdir / "brain.json").read_text(encoding="utf-8"))
        self.assertEqual(S.violations(data, self.subjects), [])

    def test_a_known_subject_in_any_field_is_removed(self):
        with mock.patch.object(S, "lessons", return_value={"count": 1, "lines": 1, "newest": [
                {"id": "L1", "category": "Learned from: " + SUBJECT}]}):
            snap = S.write(self.cfg, self.bdir, page=False)
        self.assertEqual(snap["lessons"]["newest"][0]["category"], "[removed]")

    def test_the_real_lessons_file_titles_are_clean(self):
        if not names.private_path("bench", "live", "LESSONS.md").is_file():
            self.skipTest("the private lessons log is not on this machine")
        ls = S.lessons()
        self.assertGreater(ls["count"], 10)
        self.assertEqual(len(ls["newest"]), 5)
        self.assertEqual(S.violations(ls), [])
        for x in ls["newest"]:
            self.assertRegex(x["id"], r"^L\d+$")
            self.assertEqual(set(x), {"id", "category"})          # id and category only: no free text
            self.assertIn(x["category"], {c for c, _ in S.CATEGORIES} | {"General"})

    def test_history_line_and_growth(self):
        S.write(self.cfg, self.bdir, page=False)
        with sqlite3.connect(self.gi) as con:
            con.execute("insert into gmail values ('m3', 'another', 'q@example.com', '2026-11-13T10:00:00+00:00', 's')")
        snap = S.write(self.cfg, self.bdir, page=False)
        lines = [json.loads(x) for x in (self.bdir / "history.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(snap["growth"]["delta"]["k_mails_indexed"], 1)
        self.assertEqual(snap["growth"]["delta"]["k_refs"], 0)
        self.assertEqual(S.violations(lines, self.subjects), [])

    def test_skills_have_status_and_bench_accuracy(self):
        bench = {"f1": {"GATEPASS": 1.0, "APPROVAL_COMMAND": 0.8},
                 "groups": {"dc_en": {"n": 10, "rate": 0.9}, "dc_ar": {"n": 5, "rate": 1.0}}}
        sk = {s["id"]: s for s in S.skills({"media": {"enabled": True}}, bench)}
        self.assertEqual(sk["dc_en"]["accuracy"], 0.9)
        self.assertEqual(sk["dc_ar"]["n"], 5)
        self.assertEqual(sk["gatepass_photo"]["status"], "live")
        self.assertEqual(S.skills({}, bench)[0]["status"], "off")            # media off in the config
        self.assertEqual({s["status"] for s in S.skills({}, None)} - {"live", "off", "building"}, set())

    def test_corrupt_history_does_not_stop_snapshots(self):
        self.bdir.mkdir()
        h = self.bdir / "history.jsonl"
        good = {"at": "2026-11-01T00:00:00+04:00", "n": {"k_refs": 1}, "skills": {"dc_en": ["live", 0.5]}}
        h.write_bytes(b"\xff\xfe not utf8\n[1, 2]\n\"str\"\n42\nnull\n" + json.dumps(good).encode() + b"\n{bad json\n")
        self.assertEqual(S.read_history(h), [good])
        snap = S.write(self.cfg, self.bdir, page=True)          # no exception, growth and page still work
        self.assertEqual(snap["growth"]["since"], good["at"])
        self.assertTrue((self.bdir / "brain.html").exists())
        (self.bdir / "bench_history.jsonl").write_bytes(b"\xff\n[1]\n")
        self.assertIsNone(S.latest_bench(self.bdir))

    def test_page_survives_odd_history_and_bad_values(self):
        snap = {"at": "x", "knowledge": {"refs": "<i id=evil>x</i>"},
                "skills": [{"id": "a", "label": "L", "status": "live", "accuracy": "9<b id=evil>",
                            "n": "<script>alert(1)</script>", "metric": ""}], "lessons": {"newest": [1, "x"]},
                "health": {"tests_failed": "<u id=evil>"}, "growth": {"delta": {"k_refs": "<b id=evil>"}}}
        page = brain_page.render_html(snap, [1, "x", None, {"n": [1], "skills": [2]}, {"skills": {"a": 5}}])
        for raw in ("<script", "<i id=evil", "<b id=evil", "<u id=evil"):
            self.assertNotIn(raw, page)

    def test_history_skips_unchanged_lines_and_is_capped(self):
        for _ in range(3):
            S.write(self.cfg, self.bdir, page=False)
        h = self.bdir / "history.jsonl"
        self.assertEqual(len(h.read_text(encoding="utf-8").splitlines()), 1)
        with mock.patch.object(S, "HISTORY_KEEP", 100):
            h.write_text("".join(json.dumps({"at": str(i), "n": {"k": i}, "skills": {}}) + "\n" for i in range(300)),
                         encoding="utf-8")
            with mock.patch.object(Path, "stat") as st:
                st.return_value.st_size = 10 ** 9
                S._append_history(h, {"at": "z", "n": {"k": -1}, "skills": {}})
        lines = h.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 100)
        self.assertEqual(json.loads(lines[-1])["n"], {"k": -1})

    def test_one_index_open_and_short_timeout(self):
        opened = []
        real = S._ro
        with mock.patch.object(S, "_ro", side_effect=lambda p: opened.append(p) or real(p)):
            S.write(self.cfg, self.bdir, page=False)
        self.assertEqual(len(opened), 1)
        import inspect
        self.assertIn("timeout=0.5", inspect.getsource(S._ro))

    def test_a_write_locked_index_does_not_hold_the_hook(self):
        import time
        lock = sqlite3.connect(self.gi, isolation_level=None)
        lock.execute("begin exclusive")
        try:
            t0 = time.monotonic()
            S.snapshot_quietly(self.cfg)
            self.assertLess(time.monotonic() - t0, 5)
        finally:
            lock.execute("rollback")
            lock.close()

    def test_hook_is_time_bounded(self):
        import time
        with mock.patch.object(S, "write", side_effect=lambda *a, **k: time.sleep(3)):
            t0 = time.monotonic()
            S.snapshot_quietly(self.cfg, seconds=0.3)
            self.assertLess(time.monotonic() - t0, 2)

    def test_heldout_and_subset_bench_lines_are_not_health(self):
        self.bdir.mkdir()
        rows = [{"at": "1", "tag": "", "subset": False, "dc_correct": 0.9},
                {"at": "2", "tag": "heldout", "subset": True, "dc_correct": 0.1},
                {"at": "3", "tag": "", "subset": True, "dc_correct": 0.2}]
        (self.bdir / "bench_history.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        self.assertEqual(S.latest_bench(self.bdir)["dc_correct"], 0.9)

    def test_no_state_folder_means_nothing_is_created(self):
        gone = self.tmp / "nostate" / "gmail_index.sqlite"
        cfg = {"paths": {"gmail_index": str(gone)}}
        d = S.brain_dir_for(cfg, create=True)
        self.assertFalse(d.exists())
        self.assertFalse(d.parent.exists())
        S.snapshot_quietly(cfg)
        self.assertFalse(d.parent.exists())
        with self.assertRaises(FileNotFoundError):
            S.write(cfg)

    def test_quietly_never_raises(self):
        S.snapshot_quietly({"paths": {"gmail_index": str(self.tmp / "missing" / "x.sqlite")}})
        with mock.patch.object(S, "write", side_effect=RuntimeError("boom")):
            S.snapshot_quietly(self.cfg)

    def test_a_test_config_writes_next_to_its_own_index(self):
        S.snapshot_quietly(self.cfg)
        self.assertTrue((self.bdir / "brain.json").exists())


class TestBenchLine(unittest.TestCase):
    def test_line_is_counts_only(self):
        s = {"meta": {"router": "v2", "cases_run": 3},
             "intent": {"accuracy": 0.9, "route_accuracy": 0.95, "per_class": {"GATEPASS": {"f1": 1.0}}},
             "dc": {"n": 2, "correct_rate": 0.5, "claims": 4, "hallucinated": 0, "hallucination_rate": 0.0}}
        out = {"resolved": [{"id": "a", "lang": "en", "tags": [], "text": "secret question"},
                            {"id": "b", "lang": "ar", "tags": ["arabic"], "text": "\u0633\u0624\u0627\u0644"}],
               "dc_rows": [{"id": "a", "ok": True}, {"id": "b", "ok": False}]}
        line = benchline.summary_line(s, out, "t", True)
        self.assertTrue(line["subset"])
        self.assertEqual(line["groups"]["dc_en"], {"n": 1, "rate": 1.0})
        self.assertEqual(line["groups"]["dc_ar"], {"n": 1, "rate": 0.0})
        self.assertNotIn("secret", json.dumps(line, ensure_ascii=False))
        self.assertEqual(S.violations(line), [])


class TestPage(Base):
    def test_page_is_self_contained_and_has_every_section(self):
        S.write(self.cfg, self.bdir, page=True)
        page = (self.bdir / "brain.html").read_text(encoding="utf-8")
        for h in ("Knowledge", "Skills", "Lessons learned", "Health", "Growth timeline"):
            self.assertIn(f"<h2>{h}</h2>", page)
        for ext in ("http://", "https://", "<script", "src=", "@import", "url("):
            self.assertNotIn(ext, page, ext)
        self.assertIn('name="viewport"', page)
        for needle in (SUBJECT, SUBJECT2, "0501234567", "ahmed@"):
            self.assertNotIn(needle, page)

    def test_page_escapes_html(self):
        snap = {"at": "x", "knowledge": {}, "skills": [{"id": "a", "label": "<b>x</b>", "status": "live", "accuracy": 1.0,
                                                          "n": 1, "metric": ""}], "lessons": {"newest": []}, "health": {}}
        page = brain_page.render_html(snap, [])
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)


if __name__ == "__main__":
    unittest.main()
