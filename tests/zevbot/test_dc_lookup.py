"""DC lookup answers on SYNTHETIC fixtures: matching, display format, follow-ups, length and wording."""
from __future__ import annotations

import datetime as _dt
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import display as D
from zevbot.dc.codes import ALL_PLAIN
from zevbot.dc.service import DCService
from zevbot.dc.topic import TopicMemory
from tests.fixtures.dc_synthetic import FRESH_SYNC, NOW, STALE_SYNC, make_gmail_index, make_workbook

RAW_CODE_RE = re.compile(r"(?<![A-Za-z0-9\-])(?<!Code )(A|B|C|D|UR|W|FI|O|NR|X)(?![A-Za-z0-9\-])")   # "(Code B)" is director wording


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


class DCCase(unittest.TestCase):
    sync = FRESH_SYNC

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-dc-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.copies = self.tmp / "copies"
        self.copies.mkdir()
        self.wb = make_workbook(self.tmp / "master_logs.xlsx")
        self.gi = make_gmail_index(self.tmp / "gmail_index.sqlite", self.sync)
        self.disc = self.tmp / "state" / "discrepancies.sqlite"
        self.clock = Clock()
        self.svc = self.service()

    def service(self, dc=None, **paths):
        p = {"master_logs": str(self.wb), "gmail_index": str(self.gi), "dc_discrepancies": str(self.disc)}
        p.update(paths)
        # state (index cache, topic memory) stays in the temp dir: tests never touch the real .sessions
        return DCService({"paths": p, "dc": dc or {}}, clock=self.clock, tmp_dir=str(self.copies),
                         state_dir=self.tmp / "state" / "sessions")

    def ask(self, q, sender="s1", role="admin"):
        return self.svc.lookup(q, role, sender)

    def assert_clean(self, res):
        text = res["display"]
        self.assertLessEqual(len(text), D.MAX_CHARS, text)
        for line in text.splitlines():
            m = re.match(r"^(?:(?!•)\S{1,4} \*Status:\* |Status: )(.*)$", line)
            if m:   # the plain words; "(Code B)" and "(N days with ...)" are the director additions
                self.assertIn(re.sub(r" \((?:Code [A-D]|\d+ days with [^)]*)\)", "", m.group(1)), ALL_PLAIN, line)
            body = re.sub(r"\*?[A-Z]{2,4}-[A-Z]{2,4}-\d+\S*", "", line)  # refs may contain type letters
            self.assertIsNone(RAW_CODE_RE.search(body.replace("Rev ", "")), f"raw code in: {line!r}")
        self.assertNotIn("#", text)
        self.assertNotIn("**", text)


class TestSingleAnswers(DCCase):
    def test_submitted_and_returned(self):
        res = self.ask("is quillcell submitted?")
        self.assertEqual(res["status"], "found")
        lines = res["display"].splitlines()
        self.assertEqual(lines[0], "\U0001F7E1 *Yes, submitted 12 Oct, returned 20 Oct: approved as noted*")   # the heading is first: the verdict
        self.assertEqual(lines[1], "\U0001F4C4 *Ref:* ZZ-TEST-SD-GEO-AA-BB-0001 (Rev 1)")
        self.assertIn("\U0001F4C5 *Submitted:* 12 Oct 2026", lines)
        self.assertIn("\U0001F4C5 *Returned:* 20 Oct 2026", lines)
        self.assertIn("\U0001F4CC *Status:* Approved as noted (Code B)", lines)
        self.assertIn("_Source: MASTER LOGS and email (checked 9 Nov 2026)_", lines)
        self.assertEqual(res["matches"][0]["status"], "Approved as noted")
        self.assert_clean(res)

    def test_submitted_not_returned(self):
        svc = self.service(gmail_index=str(self.tmp / "missing.sqlite"))
        res = svc.lookup("artificial grass", "admin", "s1")
        self.assertEqual(res["status"], "found")
        self.assertIn("*Returned:* Not yet", res["display"])
        self.assertIn("*Status:* Under review", res["display"])
        self.assertIn("Email data is not available; this answer uses MASTER LOGS only.", res["display"])
        self.assert_clean(res)

    def test_ref_query_short_and_full(self):
        for q in ("SD-GEO-0001", "status of ZZ-TEST-SD-GEO-AA-BB-0001?", "sd-geo-0001"):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
            self.assertIn("(Rev 1)", res["display"])
        res = self.ask("ZZ-TEST-SD-GEO-AA-BB-0001_00")
        self.assertIn("(Rev 0)", res["display"])
        self.assertIn("Revise & resubmit", res["display"])

    def test_missing_revision_asks(self):
        res = self.ask("SD-GEO-0001 rev 5")
        self.assertEqual(res["status"], "ambiguous")
        self.assertIn("Which revision do you mean?", res["display"])
        self.assertIn("clarify", res)

    def test_hidden_rows_and_sheets_are_not_indexed(self):
        self.assertEqual(self.ask("hidden row never indexed")["status"], "not_found")
        self.assertEqual(self.ask("SD-HID-0001")["status"], "not_found")
        self.assertEqual(self.ask("SD-XXX-0001")["status"], "not_found")  # legend sheet


class TestMatching(DCCase):
    def test_multiple_one_line_each_newest_first(self):
        res = self.ask("irrigation valve")
        self.assertEqual(res["status"], "multiple")
        self.assertEqual(res["count"], 7)
        text = res["display"]
        self.assertTrue(text.startswith("\U0001F50E *Irrigation valve — 7 items*\n\U0001F4CA *Summary:* 7 submittals: 7 under review.\n\n"),
                        text)
        keys = list(D.list_blocks(text))
        self.assertEqual(keys, [f"MAT-IRR-{n:04d}" for n in range(107, 107 - len(keys), -1)])   # newest first
        self.assertTrue(keys)
        if len(keys) < 7:
            self.assertIn(f"Showing 1–{len(keys)} of 7. Reply MORE to see more ({7 - len(keys)} left).", text)
        else:
            self.assertIn("Send a reference for full details.", text)
        self.assertEqual(len(res["matches"]), len(keys))
        self.assertNotIn("\n\n\n", text)                             # one blank line between blocks, never two
        self.assert_clean(res)

    def test_multiple_caps_at_max_list(self):
        recs = [{"key": f"MAT-ZZZ-{i:04d}", "rev": "0", "title": "Valve", "sent": "2026-10-01", "returned": "",
                 "status_raw": "UR", "ref_type": "MAT"} for i in range(12)]
        text = D.multiple(recs, 12, "valve", {"fresh": False, "last_sync": None}, _dt.date(2026, 11, 12))
        self.assertTrue(text.startswith("\U0001F50E *Valve — 12 items*\n\U0001F4CA *Summary:* 12 submittals: 12 under review.\n"),
                        text)
        n = len(re.findall(r"^• \*MAT-ZZZ-\d+:\* Valve$", text, re.M))
        self.assertLessEqual(n, D.MAX_LIST)
        self.assertIn(f"Showing 1–{n} of 12. Reply MORE to see more ({12 - n} left).", text)

    def test_not_found_with_closest_titles(self):
        res = self.ask("is the irrigation pump submitted?")
        self.assertEqual(res["status"], "not_found")
        lines = res["display"].splitlines()
        self.assertEqual(lines[0], "\U0001F50E *Nothing found*")
        self.assertIn("\u2139\ufe0f *Searched:* irrigation pump", lines)
        self.assertIn("\U0001F4C2 *Closest titles:*", lines)
        self.assertEqual(len([ln for ln in lines if ln.startswith("• ")]), 3)
        self.assertNotIn("Status", res["display"])
        self.assert_clean(res)

    def test_unknown_ref_suggests_neighbours(self):
        res = self.ask("SD-GEO-0099")
        self.assertEqual(res["status"], "not_found")
        self.assertIn("SD-GEO-0001", res["display"])

    def test_same_number_other_spelling_is_the_logged_item(self):
        res = self.ask("SD-GEO-001")          # the number family rule: 001 is 0001 when only one logged key has it
        self.assertEqual(res["status"], "found")
        self.assertIn("SD-GEO-0001", res["display"])

    def test_synonyms_and_plurals(self):
        for q in ("artificial turf", "astroturf status", "synthetic grass?", "quill cells", "quillcells", "Quill-cell"):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
        self.assertIn("MAT-ZLA-AA-BB-0007", self.ask("astroturf")["display"])
        self.assertIn("SD-GEO-AA-BB-0001", self.ask("quill cells")["display"])

    def test_typo_is_only_a_suggestion(self):
        res = self.ask("quillcel")
        self.assertEqual(res["status"], "not_found")
        self.assertIn("SD-GEO-0001", res["display"])
        self.assertNotIn("Approved", res["display"])

    def test_ambiguous_query_asks_one_question(self):
        for q in ("what's the status?", "any update?", "is it submitted?", ""):
            res = self.ask(q, sender="fresh-" + q)
            self.assertEqual(res["status"], "ambiguous", q)
            self.assertEqual(res["display"], D.AMBIGUOUS)
            self.assertEqual(res["display"].count("?"), 1)

    def test_filter_query(self):
        res = self.ask("open NCRs")
        self.assertEqual(res["status"], "found")
        self.assertIn("*Status:* Open", res["display"])
        self.assertRegex(res["display"].split("\n")[0], r"^\S{1,4} \*NCR-ZCI-0003: open\*$")

    def test_write_request_refused(self):
        res = self.ask("mark SD-GEO-0001 as approved in the master logs")
        self.assertEqual(res["status"], "refused_write")
        self.assertEqual(res["display"], D.WRITE_REFUSAL)


class TestFollowUps(DCCase):
    def test_followup_reuses_topic_per_sender(self):
        self.assertEqual(self.ask("is quillcell submitted?", sender="A")["status"], "found")
        for q in ("any update?", "is it returned?", "what's the status?"):
            res = self.ask(q, sender="A")
            self.assertEqual(res["status"], "found", q)
            self.assertIn("SD-GEO-AA-BB-0001", res["display"])
        self.assertEqual(self.ask("any update?", sender="B")["status"], "ambiguous")  # never shared

    def test_followup_with_revision(self):
        self.ask("quillcell", sender="A")
        res = self.ask("what about rev 0?", sender="A")
        self.assertIn("(Rev 0)", res["display"])
        self.assertIn("(Rev 1)", self.ask("and rev 1?", sender="A")["display"])

    def test_followup_expires_after_30_minutes(self):
        self.ask("quillcell", sender="A")
        self.clock.t += 29 * 60
        self.assertEqual(self.ask("any update?", sender="A")["status"], "found")
        self.clock.t += 31 * 60
        self.assertEqual(self.ask("any update?", sender="A")["status"], "ambiguous")

    def test_memory_is_in_memory_only(self):
        mem = TopicMemory(1800, clock=self.clock)
        mem.remember("A", "quillcell")
        self.assertEqual(mem.recall("A"), "quillcell")
        self.assertIsNone(mem.recall("B"))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()),
                         sorted(["copies", "master_logs.xlsx", "gmail_index.sqlite"]
                                + (["state"] if (self.tmp / "state").exists() else [])))


class TestStaleEmail(DCCase):
    sync = STALE_SYNC

    def test_stale_index_falls_back_with_one_line(self):
        res = self.ask("MS-STR-0004")
        self.assertIn("*Submitted:* 15 Oct 2026", res["display"])  # the log value: email not used
        self.assertEqual(res["display"].splitlines()[-1], "_Source: MASTER LOGS (checked 9 Nov 2026)_")
        self.assertIn("\u2139\ufe0f *Note:* Email data last updated 4 Nov 2026; this answer uses MASTER LOGS only.",
                      res["display"].splitlines())
        self.assertEqual(res["email_data"], {"used": False, "last_updated": "4 Nov 2026"})
        self.assertFalse(self.disc.exists())  # no discrepancies from a stale index

    def test_every_answer_kind_stays_clean(self):
        queries = ["quillcell", "irrigation", "irrigation valve chamber", "artificial grass", "NCR-ZCI-0003",
                   "RFI-ZAR-0002", "PRQ-GEN-0005", "SD-ZLA-0010", "nothing like this", "open NCRs", "approved items",
                   "under review", "MAT-IRR-0101 MAT-IRR-0102 SD-GEO-0001"]
        for q in queries:
            self.assert_clean(self.ask(q, sender=q))


class TestLengthCap(unittest.TestCase):
    def test_multiple_fits_with_long_titles(self):
        recs = [{"key": f"SD-ZZZ-{i:04d}", "rev": "12", "title": "Very long synthetic title " * 6, "sent": "2026-10-01",
                 "returned": "", "returned_raw": "", "status_raw": "UR", "ref_type": "SD"} for i in range(9)]
        text = D.multiple(recs, 9, "a fairly long label for a query", {"fresh": False, "last_sync": None})
        self.assertLessEqual(len(text), D.MAX_CHARS)
        self.assertNotIn("…", text)                                           # never a cut title
        full = D.clean_title("Very long synthetic title " * 6)
        blocks = D.list_blocks(text)
        self.assertTrue(blocks)
        self.assertTrue(all(t == full for t, _ in blocks.values()))          # fewer items, each title whole
        self.assertIn(f"Reply MORE to see more ({9 - len(blocks)} left).", text)

    def test_cap_cuts_on_a_line(self):
        text = D.cap("\n".join(["x" * 100] * 20))
        self.assertLessEqual(len(text), D.MAX_CHARS)
        self.assertFalse(text.endswith("…"))                                   # a card is never cut with a mark
        foot = "_Next step._"
        text = D.cap("\n".join(["\U0001F50E *Heading*"] + ["x" * 100] * 20 + ["", foot]))
        self.assertLessEqual(len(text), D.MAX_CHARS)
        self.assertEqual(text.splitlines()[0], "\U0001F50E *Heading*")
        self.assertEqual(text.splitlines()[-1], foot)                          # heading and footer survive


if __name__ == "__main__":
    unittest.main()
