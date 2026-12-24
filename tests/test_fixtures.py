import csv, unittest
from pathlib import Path

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "synthetic"


def rows(name):
    with open(FIX / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class FixtureTests(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(len(rows("expiry_register.csv")), 5)
        self.assertEqual(len(rows("employees.csv")), 4)
        self.assertEqual(len(rows("vehicles.csv")), 3)
        self.assertEqual(len(rows("drivers.csv")), 3)

    def test_facts_are_fake(self):
        t = (FIX / "company_facts.md").read_text(encoding="utf-8")
        self.assertIn("Example Builders LLC", t)
        self.assertIn("TRN-000000000000000", t)
