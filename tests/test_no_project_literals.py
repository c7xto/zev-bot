"""Guard: project-specific literals must not come back into code that moved them to the profile (profiles/<name>/).

Scans the string constants of every zevbot/**/*.py (comments and docstrings are not scanned) for the owner's project
words. A file that is not cleaned yet may be put on ALLOWLIST (it is empty since slice 3); the list may only shrink: a file on
it that no longer holds a literal fails too, so it cannot go stale.
Synthetic data only: the patterns below are project words, not people, numbers or ids.
"""
from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

from zevbot import profile as P

ROOT = Path(__file__).resolve().parents[1]
OWNER_ID = P.owner_profile_id()                       # the owner's profile: in profiles/ or in the private folder
OWNER_DIR = P.find_profile_dir(OWNER_ID)            # None in a checkout without it (a public one)
NO_OWNER = "the owner profile is not on this machine"
SCANNED = ("zevbot", "channel")                      # package folders (relative to ROOT) whose .py files are scanned

# Words that count as project literals come from the shipped profile itself (the owner profile's profile.json), read at
# test time, so the test never hard-codes them: the consultant, the project words and reference codes, the mail domains
# (whole and by label), the example topic words, the bot's Arabic name, and `guard.words` (company, subcontractors ...).
# They are matched case-insensitively, on word boundaries, inside string constants. The bot's own English name is
# matched case-sensitively on purpose: the lower-case deployment name (folders, env vars, panel title) is a later slice.
GUARD_PROFILE = (OWNER_DIR or ROOT / "profiles" / OWNER_ID) / "profile.json"
NL = chr(10)
GENERIC = frozenset({"park"})                       # an ordinary English word that is also one of the project words


def _profile_words() -> tuple[set[str], set[str]]:
    """(case-insensitive words, case-sensitive words) of the project, read from the profile file."""
    d = json.loads(GUARD_PROFILE.read_text(encoding="utf-8"))

    def get(path):
        cur = d
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    def strs(v):
        return [v] if isinstance(v, str) else [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    ci: set[str] = set()
    for key in ("project.consultant_name", "project.consultant_words", "project.own_project_words", "mail.own_domains",
                "examples.topic_word", "refs.project_prefix", "refs.party_suffix", "refs.prefix_variants",
                "bot.name_ar", "guard.words"):
        ci.update(strs(get(key)))
    for dom in strs(get("mail.own_domains")):
        ci.update(x for x in re.split(r"[.]", dom) if len(x) >= 4 and x not in ("com", "net", "org"))
    for code in strs(get("refs.project_prefix")) + strs(get("refs.party_suffix")) + strs(get("refs.prefix_variants")):
        ci.update(x for x in code.split("-") if x)
    ci = {w.strip() for w in ci if len(w.strip()) >= 3 and w.strip().lower() not in GENERIC}
    return ci, {w for w in strs(get("bot.name_en")) if len(w) >= 4}


def _build_literals() -> re.Pattern:
    ci, cs = _profile_words()

    def alt(words, ascii_bound=True):
        out = []
        for w in sorted(words, key=len, reverse=True):
            e = re.escape(w)
            out.append(rf"(?<![A-Za-z0-9]){e}(?![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", w) else e)
        return out

    parts = [f"(?i:{x})" for x in alt(ci)] + alt(cs)
    return re.compile("|".join(parts))


LITERALS = _build_literals() if OWNER_DIR else None
PROFILE_ID = OWNER_ID

# Not yet moved to the profile : nothing. Slice 1 cleaned responder, agent, dc/display,
# dc/service, dc/arabic, voice, brain/vault; slice 2 brain/local, dc/arabic_text, dc/topic, gatepass/settings,
# lookup_server, mailfiles, pilot, router, watchdog, watcher; slice 3 coversheet, dc/submittal_ask, fileindex,
# transmittals. The list may only shrink, and it is empty now: a new project word in a string constant fails the test.
ALLOWLIST: frozenset[str] = frozenset()


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                ids.add(id(body[0].value))
    return ids


def literal_hits(source: str) -> list[tuple[int, str]]:
    """[(line, matched word)] for every project word inside a string constant (docstrings and comments excluded)."""
    tree = ast.parse(source)
    skip = _docstring_nodes(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            if node.value == PROFILE_ID:                 # the profile may be named by its own id (the default profile)
                continue
            m = LITERALS.search(node.value)
            if m:
                out.append((node.lineno, m.group(0)))
    return out


def _scanned_files() -> list[Path]:
    return sorted(p for d in SCANNED for p in (ROOT / d).rglob("*.py"))


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


@unittest.skipUnless(OWNER_DIR, NO_OWNER)
class NoProjectLiterals(unittest.TestCase):
    def test_the_words_come_from_the_profile(self):
        ci, cs = _profile_words()
        self.assertGreaterEqual(len(ci), 8)               # consultant, project words, codes, mail domains, guard.words
        d = json.loads(GUARD_PROFILE.read_text(encoding="utf-8"))
        for w in (d["project"]["consultant_name"], *d["project"]["own_project_words"][:1], *d["mail"]["own_domains"][:1],
                  *d["refs"]["prefix_variants"][:1]):
            self.assertTrue(any(w.lower() == x.lower() or w.lower().rstrip("-") in x.lower() for x in ci), w)
        self.assertEqual(cs, {d["bot"]["name_en"]})

    def test_scanner_finds_and_ignores_correctly(self):
        d = json.loads(GUARD_PROFILE.read_text(encoding="utf-8"))
        consultant, domain = d["project"]["consultant_name"], d["mail"]["own_domains"][0]
        code = next(w for w in d["project"]["own_project_words"] if w.isalnum() and w.lower() not in GENERIC)
        bot = d["bot"]["name_en"]

        def src(*lines):
            return NL.join(lines) + NL

        for text in (f'x = "{consultant}"', f'x = "{consultant.lower()} {code.upper()}"', f'x = "{code.title()}-9"',
                     f'x = "a@{domain.upper()}"', f'x = f"{{n}}-{consultant.title()}"'):
            self.assertTrue(literal_hits(src(text)), text)         # any case, mail domains, f-strings
        self.assertTrue(literal_hits(src(f'x = "{bot} is back"')))  # the bot's English name, as written
        self.assertEqual(literal_hits(src(f'x = "{bot.lower()}-state"', 'y = "a 12345 b"')), [])   # deployment name, numbers
        self.assertEqual(literal_hits(src(f'x = "{code}word"', f'y = "pre{code}"')), [])           # whole words only
        self.assertEqual(literal_hits(src(f'x = "{PROFILE_ID}"')), [])                             # the profile's own id
        self.assertEqual(literal_hits(src(f"# {consultant} comment", "def f():", f'    """{consultant} doc."""',
                                          "    return 1")), [])

    def test_channel_is_scanned_too(self):
        self.assertIn("channel/server.py", [_rel(p) for p in _scanned_files()])

    def test_cleaned_files_have_no_project_literals(self):
        bad = []
        for p in _scanned_files():
            rel = _rel(p)
            if rel in ALLOWLIST:
                continue
            for line, word in literal_hits(p.read_text(encoding="utf-8")):
                bad.append(f"{rel}:{line} {word!r}")
        self.assertEqual(bad, [], "project literal outside the allow-list: move it to profiles/<name>/ "
                                  "(zevbot/profile.py) or, if the file is not cleaned yet, add it to ALLOWLIST")

    def test_allowlist_has_no_stale_entries(self):
        stale = []
        for rel in sorted(ALLOWLIST):
            p = ROOT / rel
            self.assertTrue(p.is_file(), f"{rel} on the allow-list does not exist")
            if not literal_hits(p.read_text(encoding="utf-8")):
                stale.append(rel)
        self.assertEqual(stale, [], "these files are clean now: remove them from ALLOWLIST so they stay clean")


if __name__ == "__main__":
    unittest.main()
