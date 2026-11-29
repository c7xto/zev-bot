"""style_card never ends as a bare heading + footer: when the strict house style rejects the rows (too many row icons,
a row over the line limit) the model's own lines go on as bullets. Synthetic data only."""
import unittest

from zevbot import housestyle as HS
from zevbot.responder import style_card


class StyleCardKeepsBody(unittest.TestCase):
    def test_too_many_row_icons_keep_the_rows_as_bullets(self):
        raw = ("Status: Approved as noted\nRef: HVP-TEST-0001 Rev 0\nTitle: Quillcell cover\nSubmitted: 1 Nov 2026\n"
               "Returned: 3 Nov 2026\nCode: B\nReviewer: Kestrel\nSource: log\n\nWant me to send the copy?")
        out = style_card(raw, "Has MAT-LAN-0042 been approved?")
        self.assertIn("Approved as noted", out)
        self.assertIn("Quillcell cover", out)
        self.assertEqual(HS.problems(out, 1000, strict=True), [])

    def test_a_row_over_the_line_limit_is_kept(self):
        long = ("Approved as noted, returned with comments on the cover detail, the coordination drawing and the "
                "pour sequence, resubmit within seven days of this return")
        out = style_card("Status: " + long + "\nWant me to send it?", "status of the cover?")
        self.assertIn("pour sequence", out)
        self.assertEqual(HS.problems(out, 1000, strict=True), [])


if __name__ == "__main__":
    unittest.main()
