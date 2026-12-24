"""24 Nov live bug: "Sd mec 46 commented copy" answered "Commented cover sheet not found" although the file sits in that very
folder under the share's OLD naming: "<full ref>_000-Revise & Resubmit (C)-... - CS.pdf" (a three-digit "_000" revision),
the submitted copy a plain "<full ref>_00.pdf" directly in the ref folder (no R0 / SOFT COPY).

Cause: transmittals' loose ref / rev reading took "_000" for no revision (the reference token takes only 1-2 digits), so the
scan never matched the file; and the legacy "<ref>-B-RC.pdf" names show no revision at all. Fix: a three-digit revision straight
after the reference's own number ("_000" = rev 0), the old CS / RC names read like zevbot/fileindex.classify, legacy RC names
only when the folder or the log makes the revision unambiguous, and a scanned commented cover whose Rev box OCR missed is
accepted when the name itself vouches (ref + rev + status letter = MASTER LOGS).

Synthetic data only: invented refs, small generated PDFs, no network, no WhatsApp send."""
from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot import coversheet as CS
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0

FULL = "HVP-PLAZA-SD-MEC-NGB-KES-0046"
REF = ("SD", "MEC", 46)
CS_NAME = f"{FULL}_000-Revise & Resubmit (C)-Chiller plant - CS.pdf"
ROW = (FULL, "SD-MEC-0046", "SD", "MEC", "Chiller plant shop drawing", 0, "2026-08-10", "2026-08-31", "C")
ROW1B = (FULL, "SD-MEC-0046", "SD", "MEC", "Chiller plant shop drawing", 1, "2026-09-10", "2026-09-20", "B")
ROW2B = (FULL, "SD-MEC-0046", "SD", "MEC", "Chiller plant shop drawing", 2, "2026-10-10", "2026-10-20", "B")


def scan_like(pdf, expect=None, **kw):
    """The real classifier, but the cover reads like a scan whose OCR got the reference and not the Rev box."""
    v = CS.classify(pdf, expect=None, **kw)       # expect=None: the Rev box is "unread", so no revision is expected of it
    return dataclasses.replace(v, cues=dataclasses.replace(v.cues, text_layer=False, header_rev=None,
                                                            header_refs=(REF,)))


def no_rev_box(pdf, expect=None, **kw):
    """A text-layer form whose Rev box was not read (the revision is None)."""
    v = CS.classify(pdf, expect=None, **kw)                                  # the real classifier, nothing expected
    return dataclasses.replace(v, cues=dataclasses.replace(v.cues, header_rev=None))


def two_covers(path: Path, first_rev: int, second_rev: int) -> Path:
    """One PDF: the cover of `first_rev`, then the cover of `second_rev` (an older cover first in a package)."""
    import pymupdf
    a = T0.make_form(path.with_name("a_.pdf"), FULL, first_rev, "commented")
    b = T0.make_form(path.with_name("b_.pdf"), FULL, second_rev, "commented", extra_pages=1)
    with pymupdf.open() as out:
        for f in (a, b):
            with pymupdf.open(str(f)) as d:
                out.insert_pdf(d)
        out.save(str(path))
    a.unlink()
    b.unlink()
    return path


class TestRevThreeDigits(unittest.TestCase):
    def rr(self, name, folder=""):
        return TX.ref_rev_of(Path("x") / folder / name) if folder else TX.ref_rev_of(Path(name))

    def test_three_digit_revisions(self):
        self.assertEqual(self.rr(f"{FULL}_000-Revise & Resubmit (C)-Chiller - CS.pdf"), (REF, 0))
        self.assertEqual(self.rr(f"{FULL}_001-Approved (A)-Chiller - CS.pdf"), (REF, 1))
        self.assertEqual(self.rr(f"{FULL}-002.pdf"), (REF, 2))
        self.assertEqual(self.rr(f"{FULL}_00.pdf"), (REF, 0))                     # the plain submitted copy still reads
        self.assertEqual(TX.mail_name_ref_rev(f"{FULL}_001 Chiller.pdf"), (REF, 1))

    def test_a_name_and_an_rn_folder_that_disagree_are_still_never_guessed(self):
        self.assertIsNone(self.rr(f"{FULL}_001-Approved (A)-x - CS.pdf", "R0"))
        self.assertEqual(self.rr(f"{FULL}_001-Approved (A)-x - CS.pdf", "R1"), (REF, 1))

    def test_numbers_that_are_not_the_revision_are_never_one(self):
        """Opus (fileindex _REV3): a sheet number or a date is no revision; only the three digits straight after the
        reference's own number are."""
        for name in (f"{FULL} DWG ME-1201-002.pdf", f"{FULL} Chillers 2025-010.pdf", f"{FULL} sheet 012.pdf",
                     f"{FULL}-2025-010.pdf", f"{FULL}_100.pdf", f"{FULL} (2026-011).pdf"):
            self.assertIsNone(self.rr(name), name)
        self.assertEqual(TX._text_rev("Chillers 2025-010 ME-1201-002", REF), -1)
        self.assertEqual(TX._text_rev(f"{FULL} DWG ME-1201-002", REF), -1)
        self.assertEqual(TX._text_rev("SD-MEC-0046 plan 2025-010", REF), -1)
        self.assertEqual(TX._text_rev("SD-MEC-0046_010 plan", REF), 10)           # straight after the number: a revision
        self.assertEqual(TX._text_rev("SD-MEC-0047_000 plan", REF), -1)           # another reference's number

    def test_a_three_digit_revision_is_plausible_only_up_to_30(self):
        self.assertEqual(TX._text_rev(f"{FULL}_030 plan", REF), 30)
        for n in ("031", "045", "099"):
            self.assertEqual(TX._text_rev(f"{FULL}_{n} plan", REF), -1, n)

    def test_a_mail_subject_with_the_three_digit_form_reads_as_that_revision(self):
        self.assertEqual(TX._subject_check(f"{FULL}_001 Chiller plant", FULL, 1), "ok")
        self.assertEqual(TX._subject_check(f"{FULL}_001 Chiller plant", FULL, 0), "other_rev")


class TestOldNameKinds(unittest.TestCase):
    def test_cs_names_are_a_commented_copy_with_their_code(self):
        for name, code in ((CS_NAME, "C"), (f"{FULL}_000-Approved (A)-x - CS.pdf", "A"),
                           (f"{FULL}_000-Approved as Noted (B)-x - CS.pdf", "B"),
                           (f"{FULL}_000-Rejected (D)-x - CS.pdf", "D"), (f"{FULL}-C-CS.pdf", "C"),
                           (f"{FULL}_00-A-CS (scan).pdf", "A")):
            self.assertEqual(TX.name_kind(name), ("cs", code), name)

    def test_legacy_rc_names_are_a_candidate_with_a_letter_at_most(self):
        self.assertEqual(TX.name_kind(f"{FULL}-B-RC.pdf"), ("rc", "B"))
        self.assertEqual(TX.name_kind(f"{FULL}-RC.pdf"), ("rc", None))
        self.assertIsNone(TX.name_kind(f"{FULL}_00.pdf"))
        self.assertIsNone(TX.name_kind(f"{FULL}_00 sketch.pdf"))
        self.assertEqual(TX.legacy_rc_ref(Path(f"{FULL}-B-RC.pdf")), (REF, "B"))
        self.assertIsNone(TX.legacy_rc_ref(Path(f"{FULL}_01-B-RC.pdf")))          # it shows a revision: the normal path

    def test_a_name_that_merely_ends_in_rc_is_no_legacy_rc(self):
        for name in (f"{FULL} Precast-RC.pdf", f"{FULL} Chillers-A-RC.pdf", f"{FULL} drawings - RC.pdf", "Precast-RC.pdf",
                     f"{FULL} Retaining wall-RC (scan).pdf"):
            self.assertIsNone(TX.name_kind(name), name)
            self.assertIsNone(TX.legacy_rc_ref(Path(name)), name)
        self.assertEqual(TX.name_kind(f"{FULL}-B-RC (scan).pdf"), ("rc", "B"))
        self.assertEqual(TX.name_kind("SD-MEC-0046-RC.pdf"), ("rc", None))


def dict_row(rev: int, code: str) -> tuple:
    return (FULL, "SD-MEC-0046", "SD", "MEC", "Chiller plant shop drawing", rev, "2026-09-10", "2026-09-20", code)


class _Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-old-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "share"
        self.dir = self.root / "02- Shop Drawings" / "MEP" / "Mechanical" / FULL
        self.cache = TX.Cache(self.tmp / "cache")

    def cfg(self, *rows):
        self.n_idx = getattr(self, "n_idx", 0) + 1
        idx = T0.make_index(self.tmp / f"idx{self.n_idx}.sqlite", list(rows) or [ROW])
        return {"paths": {"gmail_index": str(idx)}, "transmittals": {"server_roots": [str(self.root)],
                                                                      "dir": str(self.tmp / "tx")}}

    def scan(self, cfg, classify=CS.classify):
        return TX.scan(self.cache, [str(self.root)], TX.EXCLUDE_DEFAULT, cfg, classify=classify)


class TestScanOldNames(_Tree):
    def test_the_old_cs_copy_and_the_plain_submitted_copy_are_both_cached(self):
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=3)
        T0.make_form(self.dir / f"{FULL}_00.pdf", FULL, 0, "signed")              # no R0 / SOFT COPY folder
        c = self.scan(self.cfg())
        self.assertEqual((c["cached_commented"], c["cached_fresh_signed"], c["no_ref_rev"]), (1, 1, 0), c)
        self.assertEqual(sorted(self.cache.sheets(REF)[0]), ["commented", "fresh_signed", "full_returned"])

    def test_find_on_server_finds_it_in_the_ref_folder(self):
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=1)
        found: list = []
        c = TX.find_on_server(self.cache, self.cfg(), REF, found=found)
        self.assertEqual(len(found), 1)
        self.assertEqual(c["cached_commented"], 1, c)

    def test_a_scanned_cover_whose_rev_box_is_unread_is_accepted_when_the_name_vouches(self):
        """The live file: a scan, the OCR read the reference but not the Rev box. The name shows ref + rev + (C) and the
        log says rev 0 is code C."""
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=1)
        c = self.scan(self.cfg(), scan_like)
        self.assertEqual((c["cached_commented"], c["header_unread"]), (1, 0), c)
        self.assertEqual(c["rev_by_name"], 1)

    def test_the_name_does_not_vouch_when_the_letter_the_log_or_the_name_rev_differs(self):
        for i, name in enumerate((f"{FULL}_000-Approved (A)-x - CS.pdf",              # the log says C
                                  f"{FULL}_000-x.pdf",                                # no CS name at all
                                  f"{FULL}-C-CS.pdf")):                               # no rev in the name itself
            shutil.rmtree(self.root, True)
            self.cache = TX.Cache(self.tmp / f"c{i}")
            T0.make_form(self.dir / name, FULL, 0, "commented")
            if i == 2:
                T0.make_form(self.dir / "R0" / name, FULL, 0, "commented")
                (self.dir / name).unlink()
            c = self.scan(self.cfg(ROW), scan_like)
            self.assertEqual((c["cached_commented"], c["header_unread"]), (0, 1), (name, c))

    def test_h1_an_older_cover_in_the_same_pdf_is_never_vouched_as_this_revision(self):
        """Opus H1: `<ref>_001-...(C)... - CS.pdf` whose first form page is the rev 0 cover (Rev box unread). Even with the
        Rn folder agreeing, a second form page for the reference means no vouch."""
        pdf = two_covers(self.dir / "R1" / f"{FULL}_001-Revise & Resubmit (C)-x - CS.pdf", 0, 1)
        v = no_rev_box(str(pdf), expect=None)                                     # the real classifier, nothing expected
        self.assertEqual(v.form_pages, [0])                                       # it read the OLDER cover
        self.assertFalse(TX.name_vouches(pdf, REF, 1, dataclasses.replace(v, cues=dataclasses.replace(
            v.cues, header_refs=(REF,))), {0: {"status": "C"}, 1: {"status": "C"}}))
        self.assertEqual(TX.other_form_pages(str(pdf), REF, v), 1)
        c = self.scan(self.cfg(ROW, dict_row(1, "C")), scan_like)
        self.assertEqual((c["cached_commented"], c["header_unread"], c["rev_by_name"]), (0, 1, 0), c)
        self.assertEqual(self.cache.sheets(REF), {})

    def test_h1_a_single_cover_in_a_long_package_is_still_vouched(self):
        T0.make_form(self.dir / "R0" / CS_NAME, FULL, 0, "commented", extra_pages=5)
        c = self.scan(self.cfg(ROW, dict_row(1, "C")), scan_like)                 # C on both revs, the Rn folder agrees
        self.assertEqual((c["cached_commented"], c["rev_by_name"]), (1, 1), c)

    def test_m1_a_misnamed_copy_of_a_revision_that_shares_its_letter_is_never_vouched(self):
        T0.make_form(self.dir / f"{FULL}_001-Revise & Resubmit (C)-x - CS.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg(ROW, dict_row(1, "C")), scan_like)                 # C is on rev 0 AND rev 1, no Rn folder
        self.assertEqual((c["cached_commented"], c["header_unread"], c["rev_by_name"]), (0, 1, 0), c)

    def test_m1_a_letter_on_one_revision_only_is_enough_and_so_is_an_agreeing_folder(self):
        T0.make_form(self.dir / f"{FULL}_001-Approved as Noted (B)-x - CS.pdf", FULL, 1, "commented")
        c = self.scan(self.cfg(ROW, dict_row(1, "B")), scan_like)                 # only rev 1 is B
        self.assertEqual((c["cached_commented"], c["rev_by_name"]), (1, 1), c)

    def test_m2_the_vouch_is_no_outcome_the_beaten_copy_waits_for_the_winner_to_change(self):
        """Opus M2: `rev_by_name` is a count only; the seen outcome of a beaten copy stays `beaten:...`."""
        a = T0.make_form(self.dir / CS_NAME, FULL, 0, "commented", extra_pages=1)
        b = T0.make_form(self.dir / "copy" / CS_NAME, FULL, 0, "commented", extra_pages=1)
        import os
        old = a.stat().st_mtime - 100
        os.utime(b, (old, old))                                                   # the second copy is the older one: beaten
        c = self.scan(self.cfg(), scan_like)
        self.assertEqual((c["cached_commented"], c["not_better"], c["rev_by_name"]), (1, 1, 2), c)
        import sqlite3
        con = sqlite3.connect(str(self.cache.db_path))
        outcomes = sorted(r[0].split(":")[0] for r in con.execute("select outcome from seen"))
        con.close()
        self.assertEqual(outcomes, ["beaten", "cached_commented"])
        self.assertEqual(self.scan(self.cfg(), scan_like)["skipped_seen"], 2)     # neither copy is judged again...
        T0.make_form(a, FULL, 0, "commented", extra_pages=7)                      # ...until the winner changes
        c = self.scan(self.cfg(), scan_like)
        self.assertEqual(c["skipped_seen"], 0, c)

    def test_a_plain_scan_with_no_vouching_name_stays_unread(self):
        T0.make_form(self.dir / f"{FULL}_00.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg(), scan_like)
        self.assertEqual((c["cached_commented"], c["header_unread"]), (0, 1), c)


class TestLegacyRc(_Tree):
    """~150 files on the share: "<ref>-A-RC.pdf" / "-B-RC" / "-C-RC" / "-RC.pdf" with no revision."""

    def test_an_rn_folder_above_decides_even_over_soft_copy(self):
        T0.make_form(self.dir / "R1" / "SOFT COPY" / f"{FULL}-B-RC.pdf", FULL, 1, "commented")
        c = self.scan(self.cfg(ROW, ROW1B))
        self.assertEqual((c["rc_rev_by_context"], c["cached_commented"], c["rc_unknown_rev"]), (1, 1, 0), c)
        self.assertEqual(sorted(self.cache.sheets(REF)), [1])

    def test_one_logged_revision_with_that_letter_decides(self):
        T0.make_form(self.dir / f"{FULL}-C-RC.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg(ROW, ROW1B))                                       # only rev 0 is code C
        self.assertEqual((c["rc_rev_by_context"], c["cached_commented"]), (1, 1), c)

    def test_a_plain_rc_with_one_logged_revision_is_that_revision(self):
        T0.make_form(self.dir / f"{FULL}-RC.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg())
        self.assertEqual((c["rc_rev_by_context"], c["cached_commented"]), (1, 1), c)

    def test_an_unclear_revision_is_an_unknown_rev_candidate_never_a_guess(self):
        T0.make_form(self.dir / f"{FULL}-RC.pdf", FULL, 0, "commented")           # three logged revisions, no letter
        T0.make_form(self.dir / f"{FULL}-B-RC.pdf", FULL, 1, "commented")         # two revisions carry B
        c = self.scan(self.cfg(ROW, ROW1B, ROW2B))
        self.assertEqual((c["rc_unknown_rev"], c["rc_rev_by_context"], c["cached_commented"]), (2, 0, 0), c)
        self.assertEqual(self.cache.sheets(REF), {})

    def test_a_log_read_rc_never_competes_with_a_named_copy(self):
        T0.make_form(self.dir / CS_NAME, FULL, 0, "commented")
        T0.make_form(self.dir / "soft copy" / f"{FULL}-RC.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg())
        self.assertEqual((c["cached_commented"], c["rc_not_needed"]), (1, 1), c)
        self.assertEqual(c["rc_rev_by_context"], 0, c)                            # L4: a skipped RC is not counted as read

    def test_h2_a_log_read_rc_needs_the_form_header_to_say_the_revision(self):
        """Opus H2: `<ref>-RC.pdf`, really rev 1, only rev 0 logged: the Rev box unread must not cache it as rev 0."""
        T0.make_form(self.dir / f"{FULL}-RC.pdf", FULL, 1, "commented")
        c = self.scan(self.cfg(), no_rev_box)                                     # header refs read, Rev box not
        self.assertEqual((c["cached_commented"], c["header_unread"]), (0, 1), c)
        self.assertEqual(self.cache.sheets(REF), {})
        # the real classifier reads rev 1 against the expected rev 0: refused too, never cached as rev 0
        shutil.rmtree(self.root, True)
        T0.make_form(self.dir / f"{FULL}-RC.pdf", FULL, 1, "commented")
        c = self.scan(self.cfg())
        self.assertEqual((c["cached_commented"], c["header_disagrees"]), (0, 1), c)
        self.assertEqual(self.cache.sheets(REF), {})

    def test_h2_a_log_read_rc_whose_header_says_that_revision_is_cached(self):
        T0.make_form(self.dir / f"{FULL}-RC.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg())
        self.assertEqual((c["cached_commented"], c["rc_rev_by_context"], c["header_unread"]), (1, 1, 0), c)
        self.assertIn("commented", self.cache.sheets(REF)[0])

    def test_h2_an_rn_folder_read_rc_keeps_the_old_behaviour(self):
        T0.make_form(self.dir / "R0" / f"{FULL}-RC.pdf", FULL, 0, "commented")
        c = self.scan(self.cfg(), no_rev_box)                                     # a text-layer form, Rev box unread
        self.assertEqual((c["cached_commented"], c["header_unread"]), (1, 0), c)

    def test_a_form_whose_header_names_another_revision_is_still_refused(self):
        T0.make_form(self.dir / f"{FULL}-C-RC.pdf", FULL, 0, "commented", form_rev=3)
        c = self.scan(self.cfg())
        self.assertEqual((c["cached_commented"], c["header_disagrees"]), (0, 1), c)


class TestPilotOldNames(T0.TestPilot):
    """"Sd mec 46 commented copy" on a synthetic share serves the old-named CS in ONE message."""

    def setUp(self):
        super().setUp()
        self.index = T0.make_index(self.tmp / "on.sqlite", list(T0.ROWS) + [ROW])
        self.root = self.tmp / "share" / "4. SUBMITTALS"
        d = self.root / "02- Shop Drawings" / "MEP" / "Mechanical" / FULL
        T0.make_form(d / CS_NAME, FULL, 0, "commented", extra_pages=2)
        T0.make_form(d / f"{FULL}_00.pdf", FULL, 0, "signed")
        self.make({"server_roots": [str(self.root)]})
        self.p.od_progress_s = 10.0                           # the real default: a quick lookup sends no interim card

    def test_the_live_request_is_one_message_the_commented_cover(self):
        n = len(self.dry())
        self.ask("Sd mec 46 commented copy")
        self.p.wait_on_demand()
        out = self.dry()[n:]
        self.assertEqual(len(out), 1, [(o["payload"].get("message") or o["payload"].get("caption")) for o in out])
        pl = out[0]["payload"]
        self.assertTrue(pl.get("media_path"), pl)
        cap = pl.get("caption") or pl.get("message") or ""
        self.assertIn(f"*Ref:* {FULL} Rev 0", cap)
        self.assertNotIn("not found", cap.lower())
        self.assertIn(CS.COMMENTED, TX.Cache(self.cache_dir).sheets(REF).get(0, {}))
        self.assertEqual(self.model.calls, [])


for _n in [n for n in dir(T0.TestPilot) if n.startswith("test_")]:        # do not re-run the inherited pilot tests
    setattr(TestPilotOldNames, _n, None)


class TestBench(unittest.TestCase):
    def test_the_live_request_is_in_the_bench_and_reads_as_a_request(self):
        path = Path(__file__).resolve().parents[2] / "bench" / "cases" / "transmittals.jsonl"
        cases = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        old = [c for c in cases if "old_names" in c["tags"]]
        self.assertGreaterEqual(len(old), 2)
        for c in old:
            self.assertIsNotNone(TX.parse_request(c["text"], allow_noref=True), c["id"])


if __name__ == "__main__":
    unittest.main()
