"""The UAE region pack (regions/ae/region.json) gives the gate pass modules exactly what was hard-coded before.

tests/fixtures/region_ae_golden.json was captured from the modules BEFORE the data moved to the pack: every prompt
text, regex (pattern and flags), word list and table. Re-capture only when a prompt or pattern is changed on
purpose: `python -m tests.zevbot.test_gatepass_region --capture`. Synthetic data only.
"""
from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path

from zevbot.gatepass import correct, docread, listread, material, ocr, pdfpages, plateread, resolve, smartread

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests" / "fixtures" / "region_ae_golden.json"

# every module-level value that holds region data, in a prompt or in a matcher
NAMES = {
    docread: ("EMIRATES", "PROMPT", "_EID"),
    ocr: ("CARD_KW", "EID_NO", "_KIND_RX", "_FACE_PHRASES", "_MRZ", "_LENIENT", "_PLATE_LABEL", "_EXP_LABEL",
          "_INS_LABEL", "_REG_LABEL", "_POLICY"),
    plateread: ("_MISREADS", "_PHONE_RX", "_AR_EMIRATES", "_PLATE_NO_LABEL", "_PLATE_LABEL", "_NOT_REG_EXP",
                "_TYPE_LABEL"),
    resolve: ("EMIRATES", "_EM_KEYS"),
    smartread: ("EMIRATES", "PLANT_WORDS", "PROMPT", "RETRY_NOTE"),
    listread: ("PROMPT", "LOAD_PROMPT", "CARD_EXTRA"),
    material: ("UNITS", "_UNIT_RX", "FILLER", "FILLER_AR", "QTY_LINE", "_TRAIL_QTY", "_LEAD_QTY", "_QTY_EDIT",
               "PROMPT", "EDIT_PROMPT"),
    pdfpages: ("_DESC_RX", "_ITEM_RX", "_QTY_RX", "_UNIT_RX", "_TOTAL_RX"),
    correct: ("_AR_EMIRATES", "_EM_ALT", "_PLATE_IN_TEXT_RX"),
}


def _plain(v):
    """A JSON form that keeps what matters: text, pattern + flags, and ORDER wherever the code reads it in order."""
    if isinstance(v, re.Pattern):
        return {"rx": v.pattern, "flags": v.flags}
    if isinstance(v, (set, frozenset)):
        return {"set": sorted(v)}
    if hasattr(v, "items"):
        return {"map": [[k, _plain(x)] for k, x in v.items()]}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def snapshot() -> dict:
    out = {f"{m.__name__.rsplit('.', 1)[1]}.{n}": _plain(getattr(m, n)) for m, names in NAMES.items() for n in names}
    got = []
    engine = smartread.ClaudeEngine(lambda *a, **k: None, lessons=lambda: "lesson line")
    got.append(engine.prompt(2, "synthetic request text"))
    docread.claude_call(lambda prompt, path, **k: got.append(prompt))(docread.PROMPT, "x.jpg")
    out["built_prompts"] = got
    out["resolve_emirate_full"] = [smartread.resolve_emirate_full(x) for x in ("RAK", "UAQ", "DUBAI", "ZZ")]
    return out


class RegionPackIsTheOldData(unittest.TestCase):
    maxDiff = None

    def test_every_prompt_pattern_and_list_is_unchanged(self):
        want = json.loads(GOLDEN.read_text(encoding="utf-8"))
        got = json.loads(json.dumps(snapshot()))
        self.assertEqual(sorted(got), sorted(want))
        for key in want:
            with self.subTest(key):
                self.assertEqual(got[key], want[key])


class RegionLoader(unittest.TestCase):
    def test_default_region_is_cached_and_read_only(self):
        from zevbot import region as R
        self.assertEqual(R.active().name, "ae")
        self.assertIs(R.active(), R.active())
        with self.assertRaises(TypeError):
            R.get_map("emirates.aliases")["X"] = "Y"

    def test_unknown_region_and_bad_keys_fail_loudly(self):
        from zevbot import profile as P
        from zevbot import region as R
        for bad in ("zz", "../ae", ""):
            with self.assertRaises(R.RegionError):
                R.load_region(bad)
        with self.assertRaises(P.ProfileKeyError):
            R.get_str("no.such.key")
        with self.assertRaises(P.ProfileKeyError):
            R.get_str("emirates.full")
        with self.assertRaises(R.RegionError):
            R.fill("a <<no_such_part>> b")

    def test_fill_replaces_once_and_leaves_other_brackets(self):
        from zevbot import region as R
        self.assertEqual(R.fill('<<country>> {"a": 1} <<<'), R.get_str("prompts.country") + ' {"a": 1} <<<')


class NoRegionDataInCode(unittest.TestCase):
    """Emirate names, the ID number prefix and the country stay in the pack, not in string constants of these modules."""

    def test_string_constants(self):
        rx = re.compile(r"DUBAI|SHARJA|AJMAN|FUJAIRA|ABU ?DHABI|\bUAE\b|784|دبي|الشارق|عجمان", re.I)
        bad = []
        for mod in NAMES:
            tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
            doc = set()
            for node in ast.walk(tree):
                body = getattr(node, "body", None)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and body and isinstance(body[0], ast.Expr):
                    doc.add(id(body[0].value))
            if mod is correct:          # its flow wording (the Claude judge prompt, card texts) moves with the catalogue
                continue
            bad += [f"{Path(mod.__file__).name}:{n.lineno}" for n in ast.walk(tree)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc and rx.search(n.value)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    if "--capture" in sys.argv:
        GOLDEN.write_text(json.dumps(snapshot(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        print("captured", len(snapshot()), "entries")
    else:
        unittest.main()
