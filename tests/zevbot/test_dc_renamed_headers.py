"""Renamed log headers: the dates must still be read, and a header nobody knows must be noticed (audit 23 Dec, C2)."""
import unittest
from unittest import mock

from zevbot.dc import indexdb, masterlogs as M

HDR = [("ref", r"^ref$"), ("return", r"^acme.s\s+reply$|^closed\s+date$"), ("consultant_received", r"^received\s+by\s+acme$"),
       ("sent", r"^submitted\s+to\s+acme$|^contractor.s\s+response$"), ("rev", r"^rev$"), ("title", r"^title$"),
       ("status", r"^status$")]


def sheet(name, *rows):
    return (name, [(i, dict(enumerate(r))) for i, r in enumerate(rows, 1)])


def parse(*sheets):
    with mock.patch.object(M, "_HDR", HDR):
        return M.parse_masterlogs(list(sheets))


class RenamedHeaders(unittest.TestCase):
    def test_sent_and_reply_dates(self):
        r = parse(sheet("SD", ["Ref", "Rev", "Submitted to Acme", "Acme's Reply"],
                        ["SD-ELE-0001", "0", "01/12/2026", "05/12/2026"]))[0]
        self.assertEqual((r["sent"], r["returned"]), ("2026-12-01", "2026-12-05"))

    def test_received_by_the_consultant_is_the_submission_date(self):
        r = parse(sheet("RFI", ["Ref", "Rev", "Received by Acme"], ["RFI-STR-0001", "0", "01/12/2026"]))[0]
        self.assertEqual((r["sent"], r["sent_source"]), ("2026-12-01", "consultant_received"))

    def test_a_word_in_the_reply_column_is_not_a_return(self):
        h = ["Ref", "Rev", "Contractor's Response", "Acme's Reply", "Closed Date"]
        a, b = parse(sheet("NCR", h, ["NCR-CIV-0001", "0", "01/12/2026", "Closed", "09/12/2026"],
                           ["NCR-CIV-0002", "0", "02/12/2026", "Rejected", ""]))
        self.assertEqual((a["sent"], a["returned"]), ("2026-12-01", "2026-12-09"))
        self.assertEqual((b["returned"], b["returned_raw"]), ("", ""))

    def test_a_sheet_without_any_date_is_reported(self):
        rows = [[f"SD-ELE-{i:04d}", "0", "01/12/2026"] for i in range(1, 7)]
        got = parse(sheet("SD", ["Ref", "Rev", "Some New Name"], *rows), sheet("MT", ["Ref", "Rev", "Submitted to Acme"],
                    *[[r[0].replace("SD", "MT"), *r[1:]] for r in rows]))
        self.assertEqual(M.undated_sheets(got), ["SD"])

    def test_new_column_rules_rebuild_the_mirror_and_the_cache(self):
        before, ml = indexdb._parser_kind(), M.MasterLogs("x.xlsx")
        cache = ml._cache_id((1, 2))
        with mock.patch.object(M, "_COLS_ID", "other"):
            self.assertNotEqual(indexdb._parser_kind(), before)
            self.assertNotEqual(ml._cache_id((1, 2)), cache)


if __name__ == "__main__":
    unittest.main()
