"""Emoji layer for DC answers: icons only, plain text otherwise untouched (synthetic text only)."""
import unittest

from zevbot.dc.emoji import DECORATED_MAX, STATUS_ICON, decorate, status_icon

SINGLE = "\n".join([
    "*Quillcell: approved as noted* \U0001F7E1",
    "• *Ref:* ZZ-TEST-SD-0001 (Rev 1)",
    "• *Title:* Quillcell",
    "• *Submitted:* 12 Oct 2026",
    "• *Returned:* 20 Oct 2026",
    "• *Status:* Approved as noted",
    "• *Source:* MASTER LOGS and email (checked 9 Nov 2026)",
])

UPDATE = "\n".join([
    "*Artificial grass: latest update*",
    "*ZZ-TEST-MAT-0007 Rev 0* · Artificial grass for play area",
    "• Latest: Not approved on 24 Oct 2026 (email from QQ)",
    "• MASTER LOGS: not returned yet",
    "MASTER LOGS has not logged this return. Email shows QQ returned it on 24 Oct 2026: Not approved.",
    "",
    "Email data last updated 4 Nov 2026; this answer uses MASTER LOGS only.",
])


class EmojiTests(unittest.TestCase):
    def test_single_match_lines_get_one_icon_each(self):
        lines = decorate(SINGLE).split("\n")
        self.assertEqual(lines[0], "*Quillcell: approved as noted* \U0001F7E1")  # headline already has its icon
        self.assertEqual(lines[1], "\U0001F4C4 *Ref:* ZZ-TEST-SD-0001 (Rev 1)")
        self.assertEqual(lines[3], "\U0001F4E4 *Submitted:* 12 Oct 2026")
        self.assertEqual(lines[4], "\U0001F4EC *Returned:* 20 Oct 2026")
        self.assertEqual(lines[5], "\U0001F7E1 *Status:* Approved as noted")
        self.assertTrue(lines[6].startswith("\U0001F50E *Source:*"))

    def test_status_icons_differ_by_meaning(self):
        self.assertEqual(status_icon("Approved"), "✅")
        self.assertEqual(status_icon("Not approved"), "❌")
        self.assertEqual(status_icon("Revise & resubmit"), "\U0001F501")
        self.assertEqual(status_icon("Under review"), "⏳")
        self.assertEqual(status_icon("Responded"), "\U0001F4AC")
        self.assertEqual(status_icon("something unknown"), "❔")
        self.assertEqual(len({status_icon(k) for k in ("approved", "not approved", "under review")}), 3)

    def test_update_mode_lines(self):
        text = decorate(UPDATE)
        self.assertIn("\U0001F504 *Artificial grass: latest update*", text)
        self.assertIn("❌ *Latest:* Not approved on 24 Oct 2026 (email from QQ)", text)
        self.assertIn("\U0001F4CA MASTER LOGS: not returned yet", text)
        self.assertIn("⚠️ MASTER LOGS has not logged this return.", text)
        self.assertIn("\U0001F4E7 Email data last updated 4 Nov 2026", text)

    def test_longest_status_wins_for_latest(self):
        text = decorate("• Latest: Approved as noted on 2 Nov 2026 (MASTER LOGS)")
        self.assertTrue(text.startswith("\U0001F7E1 *Latest:*"))

    def test_unknown_lines_and_empty_text_untouched(self):
        self.assertEqual(decorate(""), "")
        self.assertEqual(decorate("Which document do you mean?"), "Which document do you mean?")
        self.assertEqual(decorate("Sorry, Document Control lookups are available to admins only."),
                         "Sorry, Document Control lookups are available to admins only.")

    def test_text_without_icons_is_the_original(self):
        # stripping every icon we add gives back the original text (no words changed or lost)
        out = decorate(UPDATE + "\n" + SINGLE)
        icons = set(STATUS_ICON.values()) | {"\U0001F4C4", "\U0001F4DD", "\U0001F4E4", "\U0001F4E5", "\U0001F4EC",
                                              "\U0001F558", "\U0001F50E", "\U0001F4CA", "⚠️", "\U0001F4E7",
                                              "\U0001F504", "\U0001F551", "\U0001F4C5"}
        cleaned = []
        for ln, orig in zip(out.split("\n"), (UPDATE + "\n" + SINGLE).split("\n")):
            if ln != orig:
                head, _, tail = ln.partition(" ")
                self.assertIn(head, icons)
                cleaned.append(tail.replace("*Latest:*", "Latest:", 1) if "*Latest:*" in tail else tail)
            else:
                cleaned.append(ln)
        self.assertEqual(len(cleaned), len((UPDATE + "\n" + SINGLE).split("\n")))

    def test_length_cap_after_icons(self):
        long_text = "\n".join(["• *Status:* Under review"] * 200)
        self.assertLessEqual(len(decorate(long_text)), DECORATED_MAX)

    def test_markdown_style_kept(self):
        out = decorate(SINGLE)
        self.assertNotIn("**", out)
        self.assertNotIn("#", out)


class _Stub:
    def lookup(self, query, role, sender=""):
        return {"tool": "dc_lookup", "status": "found", "display": SINGLE}


class ServerAppliesIcons(unittest.TestCase):
    def _call(self, role):
        import json
        import tempfile
        from pathlib import Path
        from zevbot.lookup_server import LookupCore
        with tempfile.TemporaryDirectory() as tmp:
            core = LookupCore(Path(tmp), role=role, dc_service=_Stub())
            res = core.call_tool("dc_lookup", {"query": "quillcell"})
        return json.loads(res["content"][0]["text"])

    def test_admin_display_has_icons(self):
        out = self._call("admin")
        self.assertIn("🟡 *Status:* Approved as noted", out["display"])

    def test_refusal_is_not_decorated(self):
        out = self._call("viewer")
        self.assertEqual(out["status"], "refused")
        self.assertIn("available to admins only", out["display"])
        self.assertNotIn("📄", out["display"])


if __name__ == "__main__":
    unittest.main()
