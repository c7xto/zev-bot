"""zevbot/names.py: the Zev Bot folder names."""
import tempfile
import unittest
from pathlib import Path

from zevbot import names


class Pick(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_install_gets_the_new_name(self):
        self.assertEqual(names.pick(self.d, "state"), self.d / "zevbot-state")
        self.assertEqual(names.pick_name(self.d, "secure"), "zevbot-secure")

    def test_an_empty_new_folder_is_fine_when_there_is_no_old_one(self):
        (self.d / "zevbot-state").mkdir()
        self.assertEqual(names.pick(self.d, "state"), self.d / "zevbot-state")

    def test_pick_never_creates_anything(self):
        names.pick(self.d, "state")
        names.state_dir(self.d)
        self.assertEqual(list(self.d.iterdir()), [])


class CallSites(unittest.TestCase):
    """The modules that used the old names ask names.py (so they follow the same rule)."""

    def test_the_panel_brand_is_the_product_name(self):
        from zevbot.panel import server
        page = server._auth_form("login", "pre").decode("utf-8")
        self.assertIn("<title>Zev Bot panel</title>", page)
        self.assertIn("<span>Zev Bot</span>", page)
        self.assertNotIn("zevbot", page)


if __name__ == "__main__":
    unittest.main()
