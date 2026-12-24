"""DC accuracy fixes (owner report 'is quillcell submitted?' was wrong), on SYNTHETIC data only.

- rows hidden by an AutoFilter (the owner filters logs by company) are real records; hand-hidden rows are not
- sheets whose only submission column is '<abbr> Received Date' (MT/MS/SD/TEC) give that date as submitted
- the list answer: one line per item, grouped by type, word-boundary titles, legend words, 'not updated yet'
"""
from __future__ import annotations

import datetime as _dt
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from zevbot.dc import display as D
from zevbot.dc import indexdb
from zevbot.dc.emoji import decorate
from zevbot.dc.masterlogs import parse_masterlogs
from zevbot.dc.service import DCService, _prefer_row
from zevbot.dc.topic import TopicMemory
from zevbot.dc.xlsx import read_workbook
from tests.fixtures.dc_synthetic import FRESH_SYNC, NOW, _sheet, make_gmail_index, make_workbook

DT = _dt.date
MT_HEADER = ["Ref", "Rev", "Description", "QQ Received Date", "Date Received", "Status"]
MT_ROWS = [  # (row, values, hidden)
    (1, ["SYNTHETIC MATERIAL LOG"], False),
    (2, MT_HEADER, False),
    (3, ["ZZ-TEST-MAT-ZGC-AA-BB-0042", "0", "Material Submittal of Supply of HDPE GEOMESH", DT(2026, 8, 21),
         DT(2026, 9, 23), "C"], True),           # hidden by the company filter: a real record
    (4, ["", "1", "", DT(2026, 10, 16), DT(2026, 10, 29), "C"], True),
    (5, ["ZZ-TEST-MS-ZGC-AA-BB-0019", "0", "Method Statement for Installation of Geomesh", DT(2026, 10, 19), "",
         "UR"], False),
    (6, ["ZZ-TEST-MS-ZGC- AA-BB-0020", "0", "Method Statement for Geomesh Edging", DT(2026, 10, 20), "", "UR"],
     False),                                      # a stray space inside the reference
    (7, ["ZZ-TEST-MAT-ZGC-AA-BB-00077", "0", "Kerb Edging Units", DT(2026, 10, 21), DT(2026, 10, 30), "B"], False),
    (8, ["ZZ-TEST-MAT-ZGC-AA-BB-088", "0", "Silt Fence Rolls", DT(2026, 10, 22), "", "UR"], False),
    (10, ["ZZ-TEST-MAT-ZGC-AA-BB-0099", "0", "Generator Set Supply", DT(2026, 10, 23), "", "UR"], False),
    (11, ["ZZ-TEST-MAT-ZGC-AA-BB-031", "0", "Twin Three Digit Item", DT(2026, 10, 24), "", "UR"], False),
    (12, ["ZZ-TEST-MAT-ZGC-AA-BB-0031", "0", "Twin Four Digit Item", DT(2026, 10, 25), "", "UR"], False),
    (13, ["ZZ-TEST-MAT-ZGC-AA-BB-00055", "0", "Pair Five Digit Item", DT(2026, 10, 26), "", "UR"], False),
    (14, ["ZZ-TEST-MAT-ZGC-AA-BB-0055", "0", "Pair Four Digit Item", DT(2026, 10, 27), "", "UR"], False),
    (15, ["ZZ-TEST-MAT-ZGC-AA-BB-0066", "0", "Panel Board Supply", DT(2026, 10, 28), "", "UR"], False),
    (16, ["ZZ-TEST-MAT-ZGC-AA-BB-0067", "0", "Contactor Relay Set", DT(2026, 10, 29), "", "UR"], False),
    (17, ["ZZ-TEST-MAT-ZGC-AA-BB-44", "0", "Exact Two Digit Item", DT(2026, 10, 30), "", "UR"], False),
    (18, ["ZZ-TEST-MAT-ZGC-AA-BB-044", "0", "Padded Three Digit Item", DT(2026, 10, 31), "", "UR"], False),
    (19, ["ZZ-TEST-MAT-ZGC-AA-BB-90", "0", "Three Key Item A", DT(2026, 11, 2), "", "UR"], False),
    (20, ["ZZ-TEST-MAT-ZGC-AA-BB-090", "0", "Three Key Item B", DT(2026, 11, 3), "", "UR"], False),
    (21, ["ZZ-TEST-MAT-ZGC-AA-BB-0090", "0", "Three Key Item C", DT(2026, 11, 4), "", "UR"], False),
    (9, ["ZZ-TEST-MAT-ZGC-AA-BB-0777", "0", "Geomesh row hidden outside the filter", DT(2026, 10, 1), "", "A"],
     True),                                       # below the filter range: hidden by hand, never read
]
FILTER = '<autoFilter ref="A2:F6"><filterColumn colId="5"><filters><filter val="UR"/></filters></filterColumn>' \
         '</autoFilter>'


def make_filtered_workbook(path: Path) -> Path:
    """The synthetic workbook plus an 'MT-ZGC' sheet with an active AutoFilter."""
    base = make_workbook(Path(str(path) + ".base.xlsx"))
    with zipfile.ZipFile(base) as z:
        files = {n: z.read(n).decode("utf-8") for n in z.namelist()}
    base.unlink()
    files["xl/workbook.xml"] = files["xl/workbook.xml"].replace(
        "</sheets>", '<sheet name="MT-ZGC" sheetId="4" r:id="rId4"/></sheets>')
    files["xl/_rels/workbook.xml.rels"] = files["xl/_rels/workbook.xml.rels"].replace(
        "</Relationships>", '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                            'relationships/worksheet" Target="worksheets/sheet4.xml"/></Relationships>')
    files["xl/worksheets/sheet4.xml"] = _sheet(MT_ROWS).replace("</sheetData>", "</sheetData>" + FILTER)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dc-accuracy-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.wb = make_filtered_workbook(self.tmp / "MASTER LOGS.xlsx")


class TestParsing(Base):
    def test_filter_hidden_rows_kept_hand_hidden_rows_skipped(self):
        sheets = dict(read_workbook(self.wb))
        rows = [rn for rn, _ in sheets["MT-ZGC"]]
        self.assertEqual(rows, [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21])  # row 9 is outside the filter range
        self.assertNotIn("Hidden row never indexed",
                         str(sheets["SUBMITTALS"]))      # no filter on that sheet: hand-hidden stays out

    def test_received_date_is_the_submitted_date_when_no_submitted_column(self):
        rows = [r for r in parse_masterlogs(read_workbook(self.wb)) if r["sheet"] == "MT-ZGC"]
        by = {(r["ref_key"], r["rev"]): r for r in rows}
        self.assertEqual(by[("MAT-ZGC-0042", "0")]["sent"], "2026-08-21")
        self.assertEqual(by[("MAT-ZGC-0042", "1")]["sent"], "2026-10-16")
        self.assertEqual(by[("MS-ZGC-0019", "0")]["sent"], "2026-10-19")
        stray = by[("MS-ZGC-0020", "0")]                     # not mis-keyed as 'AA-BB-0020'
        self.assertEqual(stray["ref"], "ZZ-TEST-MS-ZGC-AA-BB-0020")
        self.assertEqual({r["sent_source"] for r in rows}, {"consultant_received"})
        self.assertEqual({r["consultant_received"] for r in rows}, {""})
        main = [r for r in parse_masterlogs(read_workbook(self.wb)) if r["sheet"] == "SUBMITTALS"]
        self.assertEqual({r["sent_source"] for r in main}, {"submitted"})   # a real Submitted column wins


class TestLookup(Base):
    def setUp(self):
        super().setUp()
        self.gmail = make_gmail_index(self.tmp / "gmail.sqlite", FRESH_SYNC)
        self.svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gmail),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}},
                             clock=lambda: NOW, memory=TopicMemory(), tmp_dir=self.tmp, state_dir=self.tmp / "s")

    def test_topic_finds_filter_hidden_material_with_dates(self):
        one = self.svc.lookup("HDPE GEOMESH", "admin", "hdpe")   # only the material says HDPE
        self.assertEqual((one["status"], one["matches"][0]["ref"]), ("found", "ZZ-TEST-MAT-ZGC-AA-BB-0042"))
        for q in ("is geomesh submitted?", "GEOMESH", "geomesh status"):
            res = self.svc.lookup(q, "admin", q)
            self.assertEqual(res["status"], "multiple", q)
            text = res["display"]
            self.assertIn("• *MAT-ZGC-0042:* Material Submittal of Supply of HDPE Geomesh\n"
                          "• *Status:* Rev 01 returned 29 Oct, revise & resubmit (Code C)", text)      # the FULL title
            self.assertIn("• *MS-ZGC-0019:* Method Statement for Installation of Geomesh\n"
                          "• *Status:* Submitted 19 Oct, under review", text)
            self.assertLess(text.index("MAT-ZGC-0042"), text.index("MS-ZGC-0019"))   # materials first
            self.assertNotIn("not logged", text)
            self.assertNotIn("Mail checked up to", text)               # fresh mail: no line

    def test_filler_words_do_not_block_a_topic(self):
        q = "so the consultant uh did they return the geomesh thing or not yet"
        res = self.svc.lookup(q, "admin", q)
        self.assertEqual(res["status"], "multiple")
        self.assertIn("MAT-ZGC-0042", res["display"])


class TestListDisplay(unittest.TestCase):
    TODAY = DT(2026, 11, 12)

    def rec(self, **kw):
        r = {"key": "MAT-ZZZ-0001", "ref": "ZZ-TEST-MAT-ZZZ-AA-BB-0001", "ref_type": "MAT", "rev": "0", "rev_num": 0,
             "title": "Thing", "sent": "", "returned": "", "status_raw": "", "has_log": True, "has_email": False,
             "log": {"sent": "", "returned": "", "status_raw": ""}}
        r.update(kw)
        return r

    def test_short_title_and_word_clip(self):
        self.assertEqual(D.short_title("Material Submittal of Supply of HDPE QUILLCELL"), "HDPE Quillcell")
        self.assertEqual(D.short_title("Pre-Qualification for supply of HDPE Quillcell"), "HDPE Quillcell")
        self.assertEqual(D.short_title("Method Statement for Installation of Quillcell Soakaways"),
                         "Installation of Quillcell Soakaways")
        clipped = D.clip_words("Irrigation Main Line and Decoder Cable Layout", 28)
        self.assertEqual(clipped, "Irrigation Main Line and…")
        for n in range(8, 40):  # from the first word's length: a single over-long word must be cut
            out = D.clip_words("Method Statement for Installation of Quillcell Soakaways", n)
            self.assertLessEqual(len(out), n)
            self.assertTrue(out.rstrip("…") in "Method Statement for Installation of Quillcell Soakaways")
            if out.endswith("…"):
                nxt = "Method Statement for Installation of Quillcell Soakaways"[len(out) - 1]
                self.assertEqual(nxt, " ", out)                    # cut only between words

    def test_states(self):
        st = lambda **kw: D.list_state(self.rec(**kw), self.TODAY)  # noqa: E731
        self.assertEqual(st(rev="2", rev_num=2, sent="2026-11-02", returned="2026-11-12", status_raw="C"),
                         "Rev 02 returned 12 Nov, revise & resubmit (Code C)")
        self.assertEqual(st(sent="2026-10-19", status_raw="UR"), "submitted 19 Oct, under review")
        self.assertEqual(st(rev="1", rev_num=1, sent="2026-07-04", status_raw=""), "Rev 01 resubmitted 4 Jul, not returned yet")
        self.assertEqual(st(returned="2025-12-01", status_raw="B"), "returned 1 Dec 2025, approved as noted (Code B)")
        self.assertEqual(st(status_raw="W", withdrawn="2026-11-03"), "withdrawn 3 Nov")
        self.assertEqual(st(ref_type="RFI", returned="2026-11-12", status_raw="R"), "responded 12 Nov")
        self.assertEqual(st(returned="2026-11-12", code_pending=True), "returned 12 Nov, code not logged yet")
        self.assertEqual(st(), "nothing logged yet")
        # an NCR with a reply date is not closed unless its status says so
        ncr = dict(ref_type="NCR", sent="2026-11-01")
        self.assertEqual(st(**ncr, returned="2026-11-11", status_raw="O"), "Open, replied 11 Nov")
        self.assertEqual(st(**ncr, returned="2026-11-11", status_raw="C"), "Closed 11 Nov")
        self.assertEqual(st(**ncr, status_raw="O"), "Open, response submitted 1 Nov")
        self.assertEqual(st(**ncr, status_raw="UR"), "Under review, response submitted 1 Nov")
        self.assertEqual(st(**ncr, status_raw="C"), "Closed, response submitted 1 Nov")

    def test_grouped_by_type_and_mail_ahead_note(self):
        recs = [  # newest first, as the service sends them
            self.rec(key="MS-ZZZ-0023", ref_type="MS", title="Method Statement for Quillcell Soakaways",
                     sent="2026-10-30", status_raw="UR"),
            self.rec(key="MAT-ZZZ-0042", rev="2", rev_num=2, title="Material Submittal of HDPE Quillcell",
                     sent="2026-11-02", returned="2026-11-12", status_raw="", code_pending=True, has_log=False,
                     has_email=True),
            self.rec(key="MS-ZZZ-0019", ref_type="MS", title="Method Statement for Quillcell installation",
                     sent="2026-10-19", status_raw="UR"),
            self.rec(key="PRQ-ZZZ-0005", ref_type="PRQ", rev="1", rev_num=1, title="Pre-Qualification for Quillcell",
                     sent="2026-07-04", returned="2026-08-07", status_raw="C"),
        ]
        text = D.multiple(recs, 4, "quillcell", {"fresh": True, "last_sync": _dt.datetime(2026, 11, 12, 17, 30,
                                                                                         tzinfo=_dt.timezone.utc)},
                          self.TODAY)
        lines = text.split("\n")
        self.assertEqual(lines[0], "\U0001F50E *Quillcell — 4 items*")              # one icon, in the heading only
        self.assertEqual(lines[1], "📊 *Types:* 1 material submittal, 1 pre-qualification, 2 method statements")
        self.assertTrue(lines[2].startswith("📊 *Summary:* 4 submittals: "), lines[2])     # the one summary line
        blocks = D.list_blocks(text)
        self.assertEqual(list(blocks), ["MAT-ZZZ-0042", "PRQ-ZZZ-0005", "MS-ZZZ-0023", "MS-ZZZ-0019"])   # by type
        self.assertEqual(blocks["MAT-ZZZ-0042"], ("Material Submittal of HDPE Quillcell",
                                                  "Rev 02 returned 12 Nov (from email), code not logged yet"))
        self.assertEqual(blocks["MS-ZZZ-0019"], ("Method Statement for Quillcell Installation",
                                                 "Submitted 19 Oct, under review"))
        self.assertIn("\n\n• *PRQ-ZZZ-0005:*", text)                               # a blank line between items
        self.assertNotIn("MASTER LOGS not updated yet", text)                    # the item says it: (from email)
        self.assertNotIn("Mail checked up to", text)                             # fresh mail: no line
        self.assertEqual(decorate(text), text)                               # no emoji added to any row

    def test_log_behind(self):
        self.assertFalse(D.log_behind(self.rec(returned="2026-11-12")))
        self.assertTrue(D.log_behind(self.rec(has_email=True, returned="2026-11-12")))   # log has no return
        self.assertFalse(D.log_behind(self.rec(has_email=True, returned="2026-11-12",
                                               log={"returned": "2026-11-12"})))
        self.assertTrue(D.log_behind(self.rec(has_email=True, has_log=False)))


class TestMirrorParserVersion(unittest.TestCase):
    def test_older_parser_mirror_is_rebuilt(self):
        con = sqlite3.connect(":memory:")
        indexdb.ensure_docs_schema(con)
        indexdb.index_masterlogs(con, "x.xlsx", [], 1.0, 10, 5)
        self.assertEqual(indexdb.source_stamp(con, "x.xlsx"), (1.0, 10, 0))
        con.execute("update sources set kind='master_logs' where path='x.xlsx'")   # built by parser v1
        self.assertIsNone(indexdb.source_stamp(con, "x.xlsx"))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- review fixes (Fable, 2d9c171)
NSX = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _one_sheet(path: Path, sheet_xml: str) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
                   '2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return path


def _row(n, v, hidden=False):
    h = ' hidden="1"' if hidden else ""
    return f'<row r="{n}"{h}><c r="A{n}" t="inlineStr"><is><t>{v}</t></is></c></row>'


class TestFilterNeedsCriteria(unittest.TestCase):
    """Only an active filter (a sheet-level autoFilter WITH a filterColumn) explains a hidden row."""

    def read(self, tail):
        tmp = Path(tempfile.mkdtemp(prefix="dc-filter-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        body = "".join([_row(1, "h"), _row(2, "a"), _row(3, "HAND", True), _row(4, "b")])
        wb = _one_sheet(tmp / "x.xlsx", f"<worksheet {NSX}><sheetData>{body}</sheetData>{tail}</worksheet>")
        return [rn for rn, _ in dict(read_workbook(wb))["S"]]

    def test_filter_without_criteria_keeps_hand_hidden_rows_out(self):
        self.assertEqual(self.read('<autoFilter ref="A1:A4"/>'), [1, 2, 4])

    def test_filter_only_in_a_custom_view_is_ignored(self):
        view = ('<customSheetViews><customSheetView guid="{0}"><autoFilter ref="A1:A4"><filterColumn colId="0">'
                '<filters><filter val="a"/></filters></filterColumn></autoFilter></customSheetView>'
                '</customSheetViews>')
        self.assertEqual(self.read(view), [1, 2, 4])

    def test_filter_column_without_criteria_is_not_active(self):
        filt = '<autoFilter ref="A1:A4"><filterColumn colId="0" hiddenButton="1"/></autoFilter>'
        self.assertEqual(self.read(filt), [1, 2, 4])

    def test_active_filter_reads_its_hidden_rows(self):
        filt = ('<autoFilter ref="A1:A4"><filterColumn colId="0"><filters><filter val="a"/></filters>'
                '</filterColumn></autoFilter>')
        self.assertEqual(self.read(filt), [1, 2, 3, 4])


class TestRefSpaces(unittest.TestCase):
    """Only a ONE-sided stray space is closed; ' - ' separators and suffixes keep the reference."""

    def key(self, raw):
        from zevbot.dc.masterlogs import ref_parts
        ref, parsed = ref_parts(raw)
        return (parsed[0]["key"] if parsed else None), ref

    def test_stray_space_closed(self):
        self.assertEqual(self.key("P1-P2-MS-STR- NGB-KES-0002"), ("MS-STR-0002", "P1-P2-MS-STR-NGB-KES-0002"))
        self.assertEqual(self.key("P1-P2-MS-STR -NGB-KES-0002")[0], "MS-STR-0002")

    def test_separators_and_suffixes_keep_the_key(self):
        for raw in ("P1-P2-MAT-ZLA-AA-BB-0042 - 01", "P1-P2-MAT-ZLA-AA-BB-0042 - RESUBMISSION",
                    "P1-P2-MAT-ZLA-AA-BB-0042 -R1", "P1-P2-MAT-ZLA-AA-BB-0042 -superseded",
                    "P1-P2-MAT-ZLA-AA-BB-0042 - P1-P2-MAT-ZLA-AA-BB-0043",
                    # one-sided gaps after a full reference: a suffix, not a stray space
                    "P1-P2-MAT-ZLA-AA-BB-0042 -01", "P1-P2-MAT-ZLA-AA-BB-0042- 01",
                    "P1-P2-MAT-ZLA-AA-BB-0042 -P1-P2-MAT-ZLA-AA-BB-0043"):
            self.assertEqual(self.key(raw)[0], "MAT-ZLA-0042", raw)
        self.assertEqual(self.key("P1-P2-MAT-ZLA-AA-BB-0042 -01")[1], "P1-P2-MAT-ZLA-AA-BB-0042 -01")


class TestWithdrawnOrder(unittest.TestCase):
    """Owner rule 'if it is withdrawn, replace that with the latest': the LATER row wins, W or not."""

    def r(self, row, status, sent, returned=""):
        return {"sheet": "S", "row": row, "status_raw": status, "ref_type": "MAT", "sent": sent, "returned": returned}

    def test_later_reissue_replaces_withdrawn(self):
        self.assertTrue(_prefer_row(self.r(11, "UR", "2026-10-10"), self.r(10, "W", "2026-10-01", "2026-10-05")))

    def test_later_withdrawal_replaces_earlier_row(self):
        self.assertTrue(_prefer_row(self.r(11, "W", "2026-10-01", "2026-10-20"), self.r(10, "UR", "2026-10-01")))
        self.assertTrue(_prefer_row(self.r(11, "W", "2026-10-01", "2026-11-01"),
                                    self.r(10, "A", "2026-08-01", "2026-09-01")))

    def test_earlier_withdrawal_does_not_replace(self):
        self.assertFalse(_prefer_row(self.r(9, "W", "2026-10-01", "2026-10-05"), self.r(10, "UR", "2026-10-10")))

    def test_other_sheet_uses_dates(self):
        w = {**self.r(50, "W", "2026-11-01", "2026-11-03"), "sheet": "T"}
        self.assertTrue(_prefer_row(w, self.r(10, "UR", "2026-10-01")))
        self.assertFalse(_prefer_row({**w, "sent": "2026-09-01", "returned": "2026-09-02"},
                                     self.r(10, "UR", "2026-10-01")))


class TestUnderReviewNeedsEvidence(unittest.TestCase):
    TODAY = DT(2026, 11, 12)

    def st(self, status, **kw):
        rec = {"key": "MAT-ZZZ-0001", "ref_type": "MAT", "rev": "1", "rev_num": 1, "sent": "2026-10-19",
               "returned": "", "status_raw": status, "has_log": True}
        rec.update(kw)
        return D.list_state(rec, self.TODAY)

    def test_only_ur_says_under_review(self):
        self.assertEqual(self.st("UR"), "Rev 01 resubmitted 19 Oct, under review")
        self.assertEqual(self.st(""), "Rev 01 resubmitted 19 Oct, not returned yet")
        self.assertEqual(self.st("", has_log=False), "Rev 01 resubmitted 19 Oct, not returned yet")
        self.assertEqual(self.st("See remarks"), "Rev 01 resubmitted 19 Oct, not returned yet (log: See remarks)")


# ---------------------------------------------------------------- live audit fixes (whole-log sweep)
class TestTopicPrefixCompounds(unittest.TestCase):
    """A 7+ letter topic word also finds the same word with a short suffix: 'sanitary' -> 'Sanitaryware',
    'electric' -> 'Electrical'. Shorter words stay exact ('access' -> 'Accessories', 'volume' -> 'Volumetric')."""
    TITLES = [("MAT-ZZZ-0001", "Material Submittal for Sanitaryware by Acme", "MAT"),
              ("RFI-ZZZ-0002", "Alternative Sanitaryware", "RFI"),
              ("MAT-ZZZ-0003", "Material Submittal for Sanitary Pipes", "MAT"),
              ("TEC-ZZZ-0004", "Volumetric Survey Report", "TEC"),
              ("MAT-ZZZ-0005", "Ductwork Accessories", "MAT"),
              ("MAT-ZZZ-0006", "Material Submittal for Electrical Conduit", "MAT"),
              ("WIR-ZZZ-0007", "Inspection of Electric Room", "WIR"),
              ("MAT-ZZZ-0008", "Blockwork Mortar", "MAT")]

    def hits(self, q):
        from zevbot.dc.topic import TitleIndex
        return set(TitleIndex(self.TITLES).match(q)[0])

    def test_sanitary_finds_sanitaryware(self):
        self.assertEqual(self.hits("sanitary"), {"MAT-ZZZ-0001", "RFI-ZZZ-0002", "MAT-ZZZ-0003"})

    def test_electric_finds_electrical_and_electric(self):
        self.assertEqual(self.hits("electric"), {"MAT-ZZZ-0006", "WIR-ZZZ-0007"})

    def test_long_suffix_and_short_words_do_not_match(self):
        self.assertNotIn("MAT-ZZZ-0005", self.hits("access"))     # 6 letters: stays exact
        self.assertNotIn("TEC-ZZZ-0004", self.hits("volume"))
        self.assertNotIn("MAT-ZZZ-0008", self.hits("block"))      # 5-letter word: stays exact


class TestCviReplied(unittest.TestCase):
    def test_cvi_r_is_responded_like_rfi(self):
        from zevbot.dc.codes import plain_status
        self.assertEqual(plain_status("R", "CVI"), "Responded")
        self.assertEqual(plain_status("R", "RFI"), "Responded")
        self.assertEqual(plain_status("R", "MAT"), "Not clear from the log")


# ---------------------------------------------------------------- query-side references and Arabic topics
class TestQueryRefs(unittest.TestCase):
    DISC = {"HSE", "LAN", "ELE", "MEC"}

    def test_log_ref_pasted_with_its_stray_space(self):
        from zevbot.dc.refs import normalize_query_refs, parse_refs
        q = normalize_query_refs("status of ZZ-TEST-MS-ELE- NGB-KES-0004", self.DISC)
        self.assertEqual(parse_refs(q)[0]["key"], "MS-ELE-0004")
        self.assertEqual(parse_refs(normalize_query_refs("ZZ-TEST-MS-ELE -NGB-KES-0004", self.DISC))[0]["key"],
                         "MS-ELE-0004")

    def test_spaced_reference_words(self):
        from zevbot.dc.refs import normalize_query_refs
        self.assertEqual(normalize_query_refs("ncr hse 0006 status", self.DISC), "NCR-HSE-0006 status")
        self.assertEqual(normalize_query_refs("is mat lan 9 approved?", self.DISC), "is MAT-LAN-9 approved?")
        self.assertEqual(normalize_query_refs("MAT - LAN - 0009", self.DISC), "MAT-LAN-0009")
        self.assertEqual(normalize_query_refs("rev 2 of sd mec 0014_01", self.DISC), "rev 2 of SD-MEC-0014-Rev-01")

    def test_ordinary_text_is_left_alone(self):
        from zevbot.dc.refs import normalize_query_refs
        for q in ("ms word 2010 status", "ceiling - status", "is MAT-LAN-0009 approved?", "sd card 12", "rfi lan"):
            self.assertEqual(normalize_query_refs(q, self.DISC), q)

    def test_zero_led_numbers_are_not_padded(self):
        from zevbot.dc.refs import normalize_query_refs
        d = {"ZGC"}
        self.assertEqual(normalize_query_refs("mat zgc 031", d), "MAT-ZGC-031")        # typed as the 3-digit log key
        self.assertEqual(normalize_query_refs("MAT - ZGC - 031", d), "MAT-ZGC-031")
        self.assertEqual(normalize_query_refs("mat zgc 31", d), "MAT-ZGC-31")          # as typed: the lookup pads
        self.assertEqual(normalize_query_refs("mat zgc 0031", d), "MAT-ZGC-0031")

    def test_refs_keep_the_number_as_typed(self):
        from zevbot.dc.refs import parse_refs
        self.assertEqual(parse_refs("ZZ-TEST-PRQ-ARC-NGB-KES-00010")[0]["key"], "PRQ-ARC-00010")
        self.assertEqual(parse_refs("ZZ-TEST-NCR-ELE-KES-NGB-00026_00")[0]["key"], "NCR-ELE-00026")
        self.assertEqual(parse_refs("MAT-MEC-031")[0]["key"], "MAT-MEC-031")


class TestDigitLengthAndArabic(Base):
    def setUp(self):
        super().setUp()
        self.gmail = make_gmail_index(self.tmp / "gmail.sqlite", FRESH_SYNC)
        self.svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gmail),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}},
                             clock=lambda: NOW, memory=TopicMemory(), tmp_dir=self.tmp, state_dir=self.tmp / "s")

    def ask(self, q):
        return self.svc.lookup(q, "admin", q)

    def test_extra_zero_in_the_log_is_found_by_the_real_number(self):
        for q in ("MAT-ZGC-0077", "mat zgc 77", "ZZ-TEST-MAT-ZGC-AA-BB-00077", "is mat-zgc-00077 approved?"):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
            self.assertIn("ZZ-TEST-MAT-ZGC-AA-BB-00077", res["display"], q)
            self.assertIn("approved as noted", res["display"], q)

    def test_three_digit_log_number_is_found_by_the_four_digit_form(self):
        for q in ("MAT-ZGC-088", "MAT-ZGC-0088", "mat zgc 88"):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
            self.assertIn("Silt Fence", res["display"], q)

    def test_twin_keys_stay_two_documents(self):
        from zevbot.dc.masterlogs import parse_masterlogs
        from zevbot.dc.xlsx import read_workbook
        keys = {r["ref_key"] for r in parse_masterlogs(read_workbook(self.wb)) if r["sheet"] == "MT-ZGC"}
        self.assertTrue({"MAT-ZGC-031", "MAT-ZGC-0031", "MAT-ZGC-00055", "MAT-ZGC-0055", "MAT-ZGC-0077"} <= keys)
        self.assertNotIn("MAT-ZGC-00077", keys)            # no twin: the extra zero is collapsed
        for q, title in (("mat zgc 031", "Twin Three Digit"), ("MAT - ZGC - 031", "Twin Three Digit"),
                         ("MAT-ZGC-031", "Twin Three Digit"), ("MAT-ZGC-0031", "Twin Four Digit"),
                         ("MAT-ZGC-00055", "Pair Five Digit"),
                         ("MAT-ZGC-0055", "Pair Four Digit")):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
            self.assertIn(title, res["display"], q)

    def test_short_number_with_both_twins_is_ambiguous(self):
        for q in ("mat zgc 31", "MAT-ZGC-31", "is mat zgc 31 approved?"):
            res = self.ask(q)
            self.assertEqual(res["status"], "ambiguous", q)
            self.assertIn("Twin", res["display"], q)
        self.assertEqual(self.ask("mat zgc 77")["status"], "found")       # one candidate: no question
        self.assertIn("Kerb Edging", self.ask("mat zgc 77")["display"])
        self.assertEqual(self.ask("mat zgc 88")["status"], "found")       # the 3-digit key alone

    def test_a_mail_only_short_key_does_not_hide_the_logged_item(self):
        from tests.fixtures.dc_synthetic import MAILS
        mail = ("m-zgc-66", "2026-10-28T11:00:00+04:00", "ZZ-TEST-MAT-ZGC-AA-BB-66 submission", ["MAT-ZGC-66"],
                "0", None, "submission", "Please find attached.")
        gmail = make_gmail_index(self.tmp / "gmail2.sqlite", FRESH_SYNC, mails=list(MAILS) + [mail])
        svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(gmail),
                                   "dc_discrepancies": str(self.tmp / "d2.sqlite")}},
                        clock=lambda: NOW, memory=TopicMemory(), tmp_dir=self.tmp, state_dir=self.tmp / "s2")
        for q in ("mat zgc 66", "MAT-ZGC-66", "MAT-ZGC-0066", "is mat zgc 66 approved?"):
            res = svc.lookup(q, "admin", q)
            self.assertEqual(res["status"], "found", q)
            self.assertIn("Panel Board Supply", res["display"], q)          # the logged item, not a mail-only key
            self.assertIn("MASTER LOGS and email", res["display"], q)        # and the mail filed under "66" joins it

    def test_the_exact_typed_key_wins_over_padded_candidates(self):
        for q in ("MAT-ZGC-44", "mat zgc 44", "is MAT-ZGC-44 approved?"):
            res = self.ask(q)
            self.assertEqual(res["status"], "found", q)
            self.assertIn("Exact Two Digit", res["display"], q)
        self.assertIn("Padded Three Digit", self.ask("MAT-ZGC-044")["display"])
        self.assertIn("Padded Three Digit", self.ask("MAT-ZGC-0044")["display"])   # 4-digit ask, only the 3-digit exists

    def test_unmapped_arabic_word_with_latin_words(self):
        from zevbot.dc.topic import arabic_topic_query
        for q in ("لوحة التحكم status", "لوحة التحكم pls", "لوحة التحكم 2", "status لوحة التحكم"):
            self.assertEqual(arabic_topic_query(q), q, q)
            self.assertNotEqual(self.ask(q)["status"], "found", q)
            self.assertNotIn("Panel Board", self.ask(q)["display"], q)
        self.assertEqual(arabic_topic_query("لوحة التحكم MAT-ZGC-0066"), "MAT-ZGC-0066")  # a reference decides

    def test_unmapped_arabic_word_is_not_dropped(self):
        res = self.ask("لوحة التحكم")                      # control panel: only "panel" is in the table
        self.assertNotEqual(res["status"], "found")
        self.assertNotIn("Panel Board", res["display"])
        self.assertEqual(self.ask("لوحة")["status"], "found")   # all words mapped: still works

    def test_a_lone_prefix_only_hit_is_closest_not_found(self):
        res = self.ask("contact status")
        self.assertNotEqual(res["status"], "found")
        self.assertIn("Contactor", res["display"])
        from zevbot.dc.topic import TitleIndex
        two = TitleIndex([("MAT-ZZZ-0001", "Contactor Relay", "MAT"), ("MAT-ZZZ-0002", "Contactor Coil", "MAT")])
        hits, close, _ = two.match("contact")
        self.assertEqual(hits, [])                                # two prefix-only titles: suggestions, never an answer
        self.assertEqual(len(close), 2)

    def test_unknown_number_is_still_not_found(self):
        self.assertEqual(self.ask("MAT-ZGC-0555")["status"], "not_found")

    def test_log_ref_with_stray_space_gets_the_log_row(self):
        res = self.ask("ZZ-TEST-MAT-ZGC- AA-BB-0099")
        self.assertEqual(res["status"], "found")
        self.assertIn("Generator", res["display"])

    def test_arabic_topic_words_find_the_english_title(self):
        from zevbot.dc.topic import arabic_topic_query
        self.assertEqual(arabic_topic_query("ايش صار على المولد الكهربائي"), "generator")
        self.assertEqual(arabic_topic_query("حالة اعتماد العشب الصناعي"), "artificial grass")
        self.assertEqual(arabic_topic_query("is quillcell submitted?"), "is quillcell submitted?")   # no Arabic
        self.assertEqual(arabic_topic_query("ايش صار"), "ايش صار")                                  # nothing mapped
        res = self.ask("ايش صار على المولد الكهربائي")
        self.assertEqual(res["status"], "found")
        self.assertIn("Generator", res["display"])
        self.assertEqual(self.ask("وين وصلت MAT-ZGC-0099")["status"], "found")                      # Arabic + a ref



# ---------------------------------------------------------------- one rule for number spellings (families)
import itertools  # noqa: E402

HEAD = "MAT-ZGC-"
LOGGED_SETS = [set(), {"31"}, {"031"}, {"0031"}, {"31", "0031"}, {"031", "0031"}, {"31", "031"},
               {"31", "031", "0031"}]
TYPED = ["31", "031", "0031", "00031"]
MAIL = [None, "31", "031", "0031", "00031"]


def oracle_resolve(logged: set, typed: str):
    """(kind, keys) written from the rule with integers, not with the code under test."""
    L = {HEAD + n for n in logged}
    t = HEAD + typed
    if t in L:
        return "exact", [t]
    same = sorted(k for k in L if int(k.rsplit("-", 1)[1]) == int(typed))
    if len(same) == 1:
        return "one", same
    return ("ambiguous", same) if same else ("none", [])


def oracle_mail(logged: set, mail: str, key: str) -> bool:
    L = {HEAD + n for n in logged}
    m = HEAD + mail
    if m == key:
        return True
    same = [k for k in L if int(k.rsplit("-", 1)[1]) == int(mail)]
    return int(key.rsplit("-", 1)[1]) == int(mail) and len(same) == 1


class TestNumberFamilyMatrix(unittest.TestCase):
    """Every logged set x typed spelling x mail spelling: never a wrong found, never mail on the wrong twin."""

    def test_query_resolution_matrix(self):
        from zevbot.dc.refs import resolve_logged
        for logged, typed in itertools.product(LOGGED_SETS, TYPED):
            L = {HEAD + n for n in logged}
            want = oracle_resolve(logged, typed)
            got = resolve_logged(HEAD + typed, L)
            self.assertEqual((got[0], sorted(got[1])), (want[0], sorted(want[1])), (sorted(logged), typed))
            for k in got[1]:                       # never a key that is not logged, never another number
                self.assertIn(k, L)
                self.assertEqual(int(k.rsplit("-", 1)[1]), int(typed))

    def test_mail_attach_matrix(self):
        from zevbot.dc.refs import mail_belongs
        for logged, mail in itertools.product(LOGGED_SETS, MAIL):
            if mail is None:
                continue
            L = {HEAD + n for n in logged}
            for n in logged:
                key = HEAD + n
                self.assertEqual(mail_belongs(HEAD + mail, key, L), oracle_mail(logged, mail, key),
                                 (sorted(logged), mail, n))
            owners = [HEAD + n for n in logged if mail_belongs(HEAD + mail, HEAD + n, L)]
            self.assertLessEqual(len(owners), 1, (sorted(logged), mail))       # a mail never lands on two twins

    def test_spellings_cover_the_family(self):
        from zevbot.dc.refs import number_spellings
        self.assertEqual(set(number_spellings("MAT-ZGC-0066")), {"MAT-ZGC-66", "MAT-ZGC-066", "MAT-ZGC-00066"})
        self.assertEqual(set(number_spellings("MAT-ZGC-31")), {"MAT-ZGC-031", "MAT-ZGC-0031", "MAT-ZGC-00031"})


class TestFamiliesEndToEnd(Base):
    def make(self, mails):
        from tests.fixtures.dc_synthetic import MAILS
        self.n = getattr(self, "n", 0) + 1                      # a fresh index file per service
        gmail = make_gmail_index(self.tmp / f"gm{self.n}.sqlite", FRESH_SYNC, mails=list(MAILS) + mails)
        return DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(gmail),
                                    "dc_discrepancies": str(self.tmp / f"dm{self.n}.sqlite")}},
                         clock=lambda: NOW, memory=TopicMemory(), tmp_dir=self.tmp, state_dir=self.tmp / f"sm{self.n}")

    @staticmethod
    def mail(mid, key, direction, rev="0", status=None, date="2026-10-26T11:00:00+04:00"):
        st = {key: {"rev": rev, "status": status}} if status else None
        return (mid, date, f"{key} {direction}", [key], rev, st, direction, "text")

    def test_one_mail_never_approves_two_twins(self):
        for mail_key in ("MAT-ZGC-31", "MAT-ZGC-00031"):
            svc = self.make([self.mail("m-tw", mail_key, "return", status="A", date="2026-10-26T11:00:00+04:00")])
            for q in ("MAT-ZGC-031", "MAT-ZGC-0031"):
                res = svc.lookup(q, "admin", q)
                self.assertEqual(res["status"], "found", (mail_key, q))
                self.assertNotIn("approved", res["display"].lower(), (mail_key, q))
                self.assertIn("under review", res["display"].lower(), (mail_key, q))
        svc = self.make([self.mail("m-tw2", "MAT-ZGC-0044", "return", status="A")])   # 44 and 044 are twins too
        for q in ("MAT-ZGC-44", "MAT-ZGC-044"):
            self.assertNotIn("approved", svc.lookup(q, "admin", q)["display"].lower(), q)

    def test_a_mail_spelling_of_a_single_logged_key_joins_it(self):
        for mail_key in ("MAT-ZGC-66", "MAT-ZGC-066", "MAT-ZGC-00066"):
            svc = self.make([self.mail("m-66", mail_key, "submission", date="2026-10-28T11:00:00+04:00")])
            for q in ("mat zgc 066", "MAT-ZGC-66", "MAT-ZGC-0066"):
                res = svc.lookup(q, "admin", q)
                self.assertEqual(res["status"], "found", (mail_key, q))
                self.assertIn("Panel Board Supply", res["display"], (mail_key, q))
                self.assertIn("MASTER LOGS and email", res["display"], (mail_key, q))

    def test_revision_comes_from_the_reference_that_resolved(self):
        svc = self.make([])
        q = "ZZ-TEST-MAT-ZGC-AA-BB-0123_00 MAT-ZGC-0042"        # the first reference is not logged: its _00 is not 0042's
        for res in (svc.lookup(q, "admin", "r1"), svc.timeline(q, "admin", "r2")):
            self.assertEqual(res["status"], "found", q)
            self.assertIn("MAT-ZGC-0042", res["display"])
            self.assertNotIn("Rev 0)", res["display"])
        self.assertIn("(Rev 1)", svc.lookup(q, "admin", "r3")["display"])     # the latest revision of 0042
        res = svc.lookup("ZZ-TEST-MAT-ZGC-AA-BB-0123_01 ZZ-TEST-MAT-ZGC-AA-BB-0042_00", "admin", "r4")   # 0042 asked as Rev 0
        self.assertIn("(Rev 0)", res["display"])

    def test_each_rule_branch_through_the_service(self):
        svc = self.make([])
        ask = lambda q: svc.lookup(q, "admin", q)  # noqa: E731
        self.assertIn("Three Key Item A", ask("MAT-ZGC-90")["display"])             # exact
        self.assertIn("Three Key Item B", ask("MAT-ZGC-090")["display"])            # exact
        self.assertIn("Three Key Item C", ask("MAT-ZGC-0090")["display"])           # exact
        res = ask("mat zgc 00090")                                                  # not logged, three in the family
        self.assertEqual(res["status"], "ambiguous")
        for t in ("Three Key Item A", "Three Key Item B", "Three Key Item C"):
            self.assertIn(t, res["display"])
        self.assertIn("Kerb Edging", ask("mat zgc 00077")["display"])               # one logged key in the family
        self.assertEqual(ask("MAT-ZGC-0555")["status"], "not_found")                # none

    def test_an_exact_mail_joins_only_its_own_twin(self):
        svc = self.make([self.mail("m-c", "MAT-ZGC-0090", "return", status="A", date="2026-11-05T11:00:00+04:00")])
        self.assertIn("approved", svc.lookup("MAT-ZGC-0090", "admin", "e1")["display"].lower())
        for q in ("MAT-ZGC-90", "MAT-ZGC-090"):
            self.assertNotIn("approved", svc.lookup(q, "admin", q)["display"].lower(), q)

    def test_a_mail_only_key_is_never_found(self):
        svc = self.make([self.mail("m-new", "MAT-ZGC-0123", "submission", date="2026-11-08T11:00:00+04:00")])
        for q in ("MAT-ZGC-0123", "mat zgc 123", "MAT-ZGC-123", "MAT-ZGC-00123"):
            res = svc.lookup(q, "admin", q)
            self.assertEqual(res["status"], "not_found", q)
            self.assertIn("not in MASTER LOGS", res["display"], q)
