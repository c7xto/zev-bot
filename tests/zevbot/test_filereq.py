"""Phase 5 F9 file requests (zevbot/filereq.py + the pilot): role, flag, roots, guard, size, choices, Arabic."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from zevbot import filereq as FR
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_media_support import MediaCase

EXTS = frozenset({"pdf", "xlsx", "docx", "dwg"})


class StubModel:
    def __init__(self):
        self.calls = []

    def sender_key(self, jid):
        return "k" * 32

    def answer(self, sender_jid, text, attachments=None):
        from zevbot.responder import Answer
        self.calls.append(text)
        return Answer("ok", "Model answer.")


def write(p: Path, data: bytes = b"%PDF-1.4 test", mtime: float | None = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


# ---------------------------------------------------------------- parsing
class TestParse(unittest.TestCase):
    def test_requests(self):
        a = FR.parse("send me the latest SD-LAN-0043 drawing")
        self.assertEqual((a.lang, a.query, a.latest, a.refs), ("en", "SD-LAN-0043", True, (("SD", "LAN", 43),)))
        self.assertEqual(FR.parse("send the MASTER LOGS").words, ("master", "log"))
        self.assertEqual(FR.parse("please send me HVP-PLAZA-MAT-ZLA-NGB-KES-0304").refs, (("MAT", "ZLA", 304),))
        self.assertEqual(FR.parse("can you share the planting plan drawing?").words, ("planting", "plan"))
        ar = FR.parse("ارسل لي احدث نسخة من SD-LAN-0043")
        self.assertEqual((ar.lang, ar.latest, ar.refs), ("ar", True, (("SD", "LAN", 43),)))
        self.assertEqual(FR.parse("ابعث لي الماستر لوق").words, ("master", "log"))

    def test_not_requests(self):
        for q in ("send LIST", "send me the status of SD-LAN-0043", "forward this to Ahmed", "send me the gate pass",
                  "give me a summary", "send it", "send me", "send me the photo", "what is SD-LAN-0043",
                  "SD-LAN-0043 latest", "send me your location", "ابي حالة SD-LAN-0043", "ابي اعرف الموضوع",
                  "ارسل لي تصريح البوابة", "ابعث لي الملف اللي قلت عنه"):
            self.assertIsNone(FR.parse(q), q)

    def test_ordinary_messages_are_never_taken(self):
        """Fable F9 H1: send / give / share in ordinary lookups, chat and approvals keep their old path."""
        for q in ("give me today's returns", "give me the pending submittals", "send me the rejected submittals this week",
                  "give me the open NCRs", "give me MAT-ZLA-0304 code", "send me the comments on SD-LAN-0043",
                  "share your thoughts on SD-LAN-0043", "give me a minute", "send help", "send approve",
                  "send out 2 generators tomorrow", "send it for cm approval", "send it thanks",
                  "send me the password for the dc email", "send me the report", "send the approved drawings today",
                  "give me SD-LAN-0043", "send me the planting plan", "send me SD-LAN-0043 planting",
                  "ابي تفاصيل SD-LAN-0043", "ابي كود MAT-ZLA-0304", "ابغى MAT-ZLA-0304", "send 12", "send"):
            self.assertIsNone(FR.parse(q), q)
        for q in ("send me SD-LAN-0043", "give me the SD-LAN-0043 drawing", "ابي SD-LAN-0043 pdf",
                  "send me the planting plan file", "forward me MS-ARC-0012 rev 2"):
            self.assertIsNotNone(FR.parse(q), q)

    def test_loose_references_in_file_names(self):
        """Fable F9 M5: a reference with a suffix after it is still that reference; its revision is read."""
        for name in ("SD-LAN-0043-Planting", "SD-LAN-0043-R1", "HVP-PLAZA-SD-LAN-NGB-KES-0043-01", "SD_LAN_0043",
                     "HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting"):
            self.assertIn(("SD", "LAN", 43), FR._ref_tuples(name), name)
        self.assertEqual(FR.file_rev("HVP-PLAZA-SD-LAN-NGB-KES-0043-01", (("SD", "LAN", 43),)), 1)
        self.assertEqual(FR.file_rev("SD-LAN-0043-R1"), 1)
        # Fable F9 round 2: a hyphen revision is never read as another document number; a date is not a revision
        self.assertEqual(FR._ref_tuples("SD-LAN-0050-01"), (("SD", "LAN", 50),))
        self.assertEqual(FR.file_rev("SD-LAN-0050-01", (("SD", "LAN", 50),)), 1)
        self.assertEqual(FR.file_rev("SD-LAN-0070 12 May"), -1)
        self.assertEqual(FR.file_rev("SD-LAN-0070 3 sheets"), -1)
        self.assertEqual(FR.file_rev("SD-LAN-0070 Rev 2"), 2)
        self.assertEqual(FR._ref_tuples("MAT ZLA 12 samples"), ())
        # Fable F9 round 3 M7: odd number lengths / org codes with a hyphen revision are never document 01
        for name, want in (("SD-LAN-00050-01", 50), ("SD-LAN-50-01", 50), ("HVP-PLAZA-SD-LAN-NGB2-KES-0050-01", 50),
                           ("HVP-PLAZA-SD-LAN-NGBXX-KES-0053-03", 53)):
            self.assertEqual([n for _t, _d, n in FR._ref_tuples(name)], [want], name)
        self.assertEqual(FR.file_rev("HVP-PLAZA-SD-LAN-NGBXX-KES-0053-03", (("SD", "LAN", 53),)), 3)
        self.assertEqual(FR.parse("send me SD-LAN-0050-01").query, "SD-LAN-0050")
        for q in ("share the drawings with the consultant", "can you send the docs I asked for", "send copy paper 5 boxes",
                  "send 2 CAD workstations"):
            self.assertIsNone(FR.parse(q), q)

    def test_pick_number(self):
        self.assertEqual([FR.pick_number(t) for t in ("2", " 3. ", "#1", "٤", "two", "12a", "12", "0")],
                         [2, 3, 1, 4, None, None, None, None])

    def test_bench_cases_agree_with_the_parser(self):
        path = Path(__file__).resolve().parents[2] / "bench" / "cases" / "files.jsonl"
        cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertGreaterEqual(len(cases), 12)
        for c in cases:
            got = FR.parse(c["text"])
            if "file_request" in c["tags"]:
                self.assertIsNotNone(got, c["id"])
            else:
                self.assertIsNone(got, c["id"])


# ---------------------------------------------------------------- the guard
class TestGuard(MediaCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "docs"
        self.ok = write(self.root / "SD" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_01.pdf")
        self.roots = [Path(os.path.realpath(self.root))]

    def g(self, p, cap=FR.MAX_BYTES):
        return FR.guard(p, self.roots, [], EXTS, cap)

    def test_inside_is_ok(self):
        self.assertEqual(self.g(self.ok)[:2], (True, "ok"))

    def test_escapes(self):
        outside = write(self.tmp / "secret.pdf")
        self.assertEqual(self.g(outside)[1], "outside_roots")
        self.assertEqual(self.g(str(self.root / "SD" / ".." / ".." / "secret.pdf"))[1], "bad_path")
        self.assertEqual(self.g("SD/HVP-PLAZA-SD-LAN-NGB-KES-0043_01.pdf")[1], "bad_path")
        self.assertEqual(self.g(str(self.root))[1], "outside_roots")

    def test_symlink_escape(self):
        outside = write(self.tmp / "secret.pdf")
        link = self.root / "link.pdf"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        self.assertEqual(self.g(link)[1], "link_in_path")

    def test_junction_escape_is_never_followed(self):
        try:
            import _winapi
            outside = self.tmp / "outside"
            write(outside / "HVP-PLAZA-SD-LAN-NGB-KES-0043_09.pdf")
            _winapi.CreateJunction(str(outside), str(self.root / "jn"))
        except (ImportError, AttributeError, OSError):
            self.skipTest("junctions not available")
        self.assertEqual(self.g(self.root / "jn" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_09.pdf")[1], "link_in_path")
        found = FR.find(FR.parse("send me SD-LAN-0043"), self.roots, [], EXTS)
        self.assertEqual([f.name for f in found.items], [self.ok.name])

    def test_deny_list(self):
        for rel in ("config SD-LAN-0043.pdf", "signatures/SD-LAN-0043.pdf", "bridge_data/SD-LAN-0043.pdf",
                    ".git/SD-LAN-0043.pdf", "ava_data/a.pdf", "api_token SD-LAN-0043.pdf", "server.key.pdf",
                    ".env SD.pdf"):
            p = write(self.root / rel)
            self.assertFalse(self.g(p)[0], rel)
        self.assertEqual(self.g(write(self.root / "state.json"))[1], "denied")
        self.assertEqual(self.g(write(self.root / "index.sqlite"))[1], "denied")
        self.assertEqual(self.g(write(self.root / "notes.txt"))[1], "extension_not_allowed")

    def test_deny_folder_and_file_names(self):
        """Fable F9 M2: folder names are checked too; key / login files are denied."""
        for rel in ("config/plan.pdf", "tokens/plan.pdf", "keys/plan.pdf", "secrets/plan.pdf", "credentials/plan.pdf",
                    "keys.xlsx", "api keys.docx", "private key.pdf", "logins.xlsx", "Signature Scans/a.pdf"):
            self.assertFalse(self.g(write(self.root / rel))[0], rel)

    def test_odd_names_and_hardlinks(self):
        """Fable F9 L1 / L3: aliases, streams, trailing dots and hardlinks never pass."""
        self.assertEqual(self.g(str(self.ok) + "::$DATA")[1], "odd_name")
        self.assertEqual(self.g(str(self.root / "SD" / "PLAN~1.PDF"))[1], "odd_name")
        self.assertFalse(self.g(str(self.ok) + ".")[0])          # odd_name or alias, depending on normalisation
        outside = write(self.tmp / "outside.pdf")
        try:
            os.link(outside, self.root / "hl plan.pdf")
        except (OSError, NotImplementedError):
            self.skipTest("hardlinks not available")
        self.assertEqual(self.g(self.root / "hl plan.pdf")[1], "hardlink")

    def test_copy_checks_identity_and_size(self):
        """Fable F9 L2: the copy refuses a file larger than allowed; a leading dash is dropped from the name."""
        dest = self.tmp / "outdir" / "k"
        with self.assertRaises(OSError):
            FR.copy_for_send(self.ok, dest, "t1", max_bytes=3)
        got = FR.copy_for_send(self.ok, dest, "t2")
        self.assertEqual(got.read_bytes(), self.ok.read_bytes())
        dash = write(self.root / "-plan draft.pdf")
        self.assertEqual(FR.copy_for_send(dash, dest, "t3").name, "plan draft.pdf")
        self.assertEqual(list(dest.rglob("*.part")), [])

    def test_size(self):
        self.assertEqual(self.g(self.ok, cap=4)[1], "too_large")

    def test_roots_inside_the_repo_or_state_are_dropped(self):
        from zevbot.config import REPO
        cfg = {"files": {"enabled": True, "request_roots": [str(REPO / "zevbot"), str(self.out), str(self.root),
                                                             "relative/path", str(self.tmp / "missing")]},
               "paths": {"out_dir": str(self.out)}}
        self.out.mkdir(parents=True, exist_ok=True)
        self.assertEqual(FR.settings(cfg)["roots"], self.roots)
        # Fable F9 M3: gate pass / approvals state folders, a root named like a denied folder, the pilot state folder
        gp, sig, st = self.tmp / "gp_drafts", self.tmp / "signatures", self.tmp / "pilot_state"
        for d in (gp, sig, st):
            write(d / "a.pdf")
        cfg = {"files": {"enabled": True, "request_roots": [str(gp), str(sig), str(st), str(self.root)]},
               "gatepass": {"out_dir": str(gp)}}
        self.assertEqual(FR.settings(cfg, (st,))["roots"], self.roots)
        self.assertFalse(FR.settings({"files": {"enabled": "yes"}})["enabled"])


# ---------------------------------------------------------------- the pilot
class TestPilot(MediaCase):
    def setUp(self):
        super().setUp()
        # the documents live outside the test's state folder (self.tmp holds the pilot state: never a root)
        docs = Path(tempfile.mkdtemp(prefix="zevbot-docs-"))
        self.addCleanup(shutil.rmtree, docs, True)
        self.root = docs / "docs"
        now = time.time()
        self.r0 = write(self.root / "SD" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_00 Planting.pdf", b"%PDF rev0", now - 300)
        self.r2 = write(self.root / "SD" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting.pdf", b"%PDF rev2", now - 200)
        self.r1 = write(self.root / "Old" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_01 Planting.pdf", b"%PDF rev1", now - 100)
        self.ml = write(self.root / "Logs" / "MASTER LOGS.xlsx", b"PK xlsx", now)
        self.big = write(self.root / "SD" / "HVP-PLAZA-SD-ARC-NGB-KES-0099_00.pdf", b"x" * 5000)
        self.model = StubModel()
        self.make()

    def make(self, files=None, roles=None):
        f = {"enabled": True, "request_roots": [str(self.root)], "request": {"max_bytes": 4096}}
        f.update(files or {})
        self.cfg = self.mcfg(files=f, roles=roles or {OWNER: "owner", SECOND: "dc"})
        self.p, self.ob = self.pilot(self.cfg, self.model)

    def ask(self, text, who=OWNER):
        self.clock.t += 5
        n = len(self.dry())
        self.p.intake(event(chat=who, mid=f"F{self.clock.t}", content=text, ts=self.clock.t - 1))
        self.p.run_ready()
        return self.dry()[n:]

    def test_latest_sends_one_file_and_never_touches_the_original(self):
        before = (self.r2.read_bytes(), self.r2.stat().st_mtime)
        out = self.ask("send me the latest SD-LAN-0043 drawing")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["class"], "request")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption(self.r2.name))   # caption names the file
        self.assertEqual(out[0]["payload"]["media_path"], "HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting.pdf")
        self.assertEqual((self.r2.read_bytes(), self.r2.stat().st_mtime), before)
        copies = list(self.out.rglob("*0043_02 Planting.pdf"))
        self.assertEqual(len(copies), 1)
        self.assertIn("requests", copies[0].parts)
        self.assertEqual(self.model.calls, [])

    def test_latest_never_takes_a_draft_or_old_copy_over_a_proper_one(self):
        stem = "HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting"
        for name in ("Draft", "Backup", "Superseded drawings", "old", "Archive", "WIP", "Unsigned", "Draft for review",
                     "superseded by R2", "Obsolete", "Outdated", "Archives", "Old Versions", "Do not use"):
            write(self.root / name / f"{stem} copy in {name}.pdf", b"%PDF x", time.time())
        for tail in ("DRAFT", "unsigned", "superseded", "OLD", "backup"):
            write(self.root / "SD" / f"{stem} {tail}.pdf", b"%PDF x", time.time())
        out = self.ask("send me the latest SD-LAN-0043")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption(self.r2.name))

    def test_a_higher_revision_in_an_old_copy_shows_the_list(self):
        write(self.root / "SD" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_05 DRAFT.pdf", b"%PDF x", time.time())
        out = self.ask("send me the latest SD-LAN-0043")
        self.assertNotEqual(out[0].get("class"), "request")
        text = out[0]["payload"]["message"]
        self.assertIn("higher revision", text)
        self.assertIn("0043_05 DRAFT.pdf", text)
        self.assertIn("0043_02 Planting.pdf", text)
        self.assertEqual(self.p.style_problems, [])

    def test_a_folder_that_only_mentions_backup_is_not_old(self):
        new = write(self.root / "Backup Generator" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_03.pdf", b"%PDF new", time.time())
        out = self.ask("send me the latest SD-LAN-0043")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption(new.name))

    def test_a_folder_named_old_plus_the_reference_is_an_old_copy(self):
        for name in ("OLD_SD-LAN-0043", "Old - HVP-PLAZA-SD-LAN-NGB-KES-0043", "BACKUP_SD-LAN-0043_02"):
            write(self.root / name / "HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting copy.pdf", b"%PDF x", time.time())
        out = self.ask("send me the latest SD-LAN-0043")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption(self.r2.name))
        self.assertFalse(FR.old_folder_name("Old Town planting"))
        self.assertFalse(FR.old_folder_name("Backup Generator"))

    def test_a_title_starting_with_backup_or_old_is_not_an_old_copy(self):
        ref = "HVP-PLAZA-SD-LAN-NGB-KES-0088"
        for title in ("Backup Generator", "Old Fence Removal"):
            self.assertFalse(FR.old_folder_name(f"{title} {ref}"), title)
        for name in (f"OLD_{ref}", f"02- Archive_{ref} Pumps", "OLD_SD-LAN-0043"):
            self.assertTrue(FR.old_folder_name(name), name)
        f = write(self.root / "02- Materials" / f"Backup Generator {ref}" / f"{ref}_00.pdf")
        out = self.ask("send me SD-LAN-0088")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption(f.name))
        from zevbot import transmittals as TX
        self.assertEqual(len(TX.ref_dirs([str(self.root)], ("SD", "LAN", 88))), 1)

    def test_the_old_copies_note_stays_after_more(self):
        for i in range(8):
            write(self.root / "Draft" / f"HVP-PLAZA-SD-LAN-NGB-KES-0077_0{i} Paving.pdf")
        first = self.ask("send me SD-LAN-0077")[0]["payload"]["message"]
        second = self.ask("MORE")[0]["payload"]["message"]
        for text in (first, second):
            self.assertIn("only draft, backup or old copies", text)

    def test_the_only_match_in_draft_is_never_sent_unasked(self):
        write(self.root / "Draft" / "HVP-PLAZA-SD-LAN-NGB-KES-0077_01 Paving.pdf")
        out = self.ask("send me SD-LAN-0077")
        self.assertNotEqual(out[0].get("class"), "request")
        self.assertIn("draft, backup or old", out[0]["payload"]["message"])

    def test_latest_with_only_a_draft_copy_says_so_and_sends_no_file(self):
        write(self.root / "Draft" / "HVP-PLAZA-SD-LAN-NGB-KES-0077_01 Paving.pdf")
        out = self.ask("send me the latest SD-LAN-0077")
        self.assertEqual(len(out), 1)
        self.assertNotEqual(out[0].get("class"), "request")
        text = out[0]["payload"]["message"]
        self.assertIn("draft, backup or old", text)
        self.assertIn("0077_01 Paving.pdf", text)
        self.assertEqual(self.p.style_problems, [])
        got = self.ask("1")                                          # the user may still ask for it by number
        self.assertEqual(got[0]["class"], "request")

    def test_latest_breaks_a_revision_tie_on_time(self):
        newer = write(self.root / "New" / "HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting v2.pdf", b"%PDF new", time.time())
        out = self.ask("send me the latest SD-LAN-0043")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption(newer.name))

    def test_several_matches_list_then_pick(self):
        out = self.ask("send me SD-LAN-0043")
        self.assertEqual(len(out), 1)
        text = out[0]["payload"]["message"]
        self.assertEqual(text.splitlines()[0], "\U0001F4C2 *3 files match SD-LAN-0043*")
        self.assertIn("1. *HVP-PLAZA-SD-LAN-NGB-KES-0043_02 Planting.pdf*", text)
        self.assertTrue(text.endswith("_Reply with the number._"))
        self.assertEqual(self.p.style_problems, [])
        bad = self.ask("7")
        self.assertEqual(bad[0]["payload"]["message"], FR.message("en", "pick"))
        got = self.ask("3")
        self.assertEqual((len(got), got[0]["payload"]["message"]), (1, FR.file_caption(self.r0.name)))
        self.ask("3")                                                        # the choice is used up: old path
        self.assertEqual(self.model.calls, ["3"])

    def test_a_capped_file_list_says_how_many_more_and_more_shows_them(self):
        """QA-13: the list shows five; the rest is counted, MORE shows the next page, and a number answers the newest."""
        for i in range(3, 13):
            write(self.root / "Many" / f"HVP-PLAZA-SD-LAN-NGB-KES-0043_{i:02d} Planting.pdf", b"%PDF " + str(i).encode(),
                  time.time() - 1000 - i)
        first = self.ask("send me SD-LAN-0043")[0]["payload"]["message"]           # 13 files match
        names1 = [ln.split("*")[1] for ln in first.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.", "5.")]
        self.assertEqual(len(names1), 5)
        self.assertIn("Showing 5 of 13. 8 more: reply MORE", first)
        self.assertEqual(first.splitlines()[-1], "_Reply with the number, or MORE._")
        self.assertEqual(self.p.style_problems, [])
        second = self.ask("MORE")[0]["payload"]["message"]
        names2 = [ln.split("*")[1] for ln in second.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.", "5.")]
        self.assertEqual(len(names2), 5)
        self.assertFalse(set(names1) & set(names2))
        self.assertIn("Showing 5 of 13. 3 more: reply MORE", second)
        third = self.ask("more")[0]["payload"]["message"]
        names3 = [ln.split("*")[1] for ln in third.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.", "5.")]
        self.assertEqual(len(names3), 3)
        self.assertEqual(third.splitlines()[-1], "_Reply with the number._")
        self.assertNotIn("➕", third)
        self.assertEqual(len(set(names1 + names2 + names3)), 13)
        got = self.ask("1")
        self.assertEqual(got[0]["payload"]["message"], FR.file_caption(names3[0]))
        self.assertEqual(self.model.calls, [])
        self.ask("MORE")                                             # the list is used up: the old path answers it
        self.assertEqual(self.model.calls, ["MORE"])

    def test_another_documents_revision_is_never_sent(self):
        """Fable F9 round 2 H2: asking 0001 with only SD-LAN-0050-01 present is 'no match', never that file."""
        write(self.root / "SD" / "SD-LAN-0050-01.pdf", b"%PDF 50")
        out = self.ask("send me SD-LAN-0001")
        self.assertEqual([d["payload"]["message"] for d in out], [FR.message("en", "none", q="SD-LAN-0001")])
        self.assertEqual(self.ask("send me SD-LAN-0050")[0]["payload"]["message"], FR.file_caption("SD-LAN-0050-01.pdf"))

    def test_a_date_is_not_a_revision(self):
        """Fable F9 round 2 M6."""
        write(self.root / "X" / "SD-LAN-0070 12 May.pdf", b"%PDF may", time.time() - 500)
        newer = write(self.root / "X" / "SD-LAN-0070_01.pdf", b"%PDF r1", time.time() - 900)
        self.assertEqual(self.ask("send me the latest SD-LAN-0070")[0]["payload"]["message"], FR.file_caption(newer.name))

    def test_no_match_is_said_plainly(self):
        out = self.ask("send me SD-LAN-0777")
        self.assertEqual([d["payload"]["message"] for d in out], [FR.message("en", "none", q="SD-LAN-0777")])

    def test_name_words(self):
        out = self.ask("send the MASTER LOGS")
        self.assertEqual(out[0]["payload"]["message"], FR.file_caption("MASTER LOGS.xlsx"))

    def test_too_large(self):
        out = self.ask("send me SD-ARC-0099")
        self.assertEqual(out[0]["payload"]["message"], FR.message("en", "too_large", mb=0.0, lim=0))
        self.assertNotIn("class", out[0])

    def test_role_refusal_is_one_line_and_weak_requests_keep_their_path(self):
        logs = []
        self.p.log = logs.append
        out = self.ask("send me the latest SD-LAN-0043 drawing", who=SECOND)
        self.assertEqual([d["payload"]["message"] for d in out], [FR.message("en", "refused")])
        self.assertIn("pilot: file request refused role=dc", logs)
        self.assertFalse(any("0043" in line or SECOND in line for line in logs))
        self.ask("send me the planting plan", who=SECOND)                  # not clearly a file: the model
        self.assertEqual(self.model.calls, ["send me the planting plan"])
        self.ask("give me SD-LAN-0043", who=SECOND)                          # an ordinary lookup: the model
        self.assertEqual(self.model.calls[-1], "give me SD-LAN-0043")

    def test_flag_off_is_the_old_path(self):
        self.make(files={"enabled": False})
        self.ask("send me the latest SD-LAN-0043 drawing")
        self.assertEqual(self.model.calls, ["send me the latest SD-LAN-0043 drawing"])

    def test_no_roots(self):
        self.make(files={"request_roots": []})
        out = self.ask("send me the latest SD-LAN-0043 drawing")
        self.assertEqual([d["payload"]["message"] for d in out], [FR.message("en", "not_set_up")])

    def test_an_unreachable_server_is_not_called_not_set_up(self):
        self.make(files={"request_roots": [str(self.root / "no-such-server")]})
        for q, lang in (("send me the latest SD-LAN-0043 drawing", "en"), ("ارسل لي ملف SD-LAN-0043", "ar")):
            out = self.ask(q)
            self.assertEqual([d["payload"]["message"] for d in out], [FR.message(lang, "offline")])
        self.assertIn("cannot be reached", FR.message("en", "offline"))

    def test_a_denied_root_stays_not_set_up(self):
        self.make(files={"request_roots": [str(self.root / "Accounts"), "relative/folder"]})
        out = self.ask("send me the latest SD-LAN-0043 drawing")
        self.assertEqual([d["payload"]["message"] for d in out], [FR.message("en", "not_set_up")])

    def test_arabic(self):
        out = self.ask("ارسل لي ملف SD-LAN-0777")
        self.assertEqual(out[0]["payload"]["message"], FR.message("ar", "none", q="SD-LAN-0777"))
        out = self.ask("ارسل لي SD-LAN-0043")
        self.assertTrue(out[0]["payload"]["message"].endswith("_رد بالرقم._"))
        got = self.ask("١")
        self.assertEqual(got[0]["payload"]["message"], FR.file_caption(self.r2.name, "ar"))

    def test_latest_with_name_words_lists_instead_of_guessing(self):
        """Fable F9 L7: "latest" picks only among revisions of ONE reference."""
        write(self.root / "Logs" / "MASTER LOGS old.xlsx", b"PK old", time.time() - 999)
        out = self.ask("send me the latest master logs file")
        self.assertEqual(out[0]["payload"]["message"].splitlines()[0], "\U0001F4C2 *2 files match master logs*")

    def test_incomplete_search_still_offers_what_it_found(self):
        """Fable F9 M1: a search cut short lists the matches found (never 'found no file')."""
        old = FR.WALK_MAX_FILES
        FR.WALK_MAX_FILES = 6
        self.addCleanup(setattr, FR, "WALK_MAX_FILES", old)
        out = self.ask("send me the latest SD-LAN-0043 drawing")
        text = out[0]["payload"]["message"]
        self.assertIn("*Note:* I could not search every folder in time", text)
        self.assertTrue(text.endswith("_Reply with the number._"), text)

    def test_corrupt_pick_memory_is_empty(self):
        """Fable F9 L4."""
        self.p.file_picks.path.write_text('{"x": 5, "y": {"ts": "x"}}', encoding="utf-8")
        self.assertIsNone(self.p.file_picks.get("x"))
        self.ask("send me SD-LAN-0043")
        self.assertEqual(self.ask("1")[0]["payload"]["message"], FR.file_caption(self.r2.name))

    def test_a_replayed_job_sends_no_failure_line(self):
        """Fable F9 L5: duplicate idempotency key = the file already went out; nothing more is said."""
        self.clock.t += 1
        self.p._serve_file(OWNER, self.r2, "en", FR.settings(self.cfg), "file:dup", self.clock.t)
        n = len(self.dry())
        res2 = self.p._serve_file(OWNER, self.r2, "en", FR.settings(self.cfg), "file:dup", self.clock.t)
        self.assertEqual(res2, {"action": "file", "reason": "duplicate"})
        self.assertEqual(len(self.dry()), n)

    def test_file_request_is_not_an_approval_word_at_intake(self):
        """Fable F9 M4: "send ..." with a file in it never reaches the approvals hint."""
        from types import SimpleNamespace as NS
        d = NS(role="owner", text="send me the latest SD-LAN-0043 drawing")
        self.assertTrue(self.p._file_request_at_intake(d, "text", None))
        self.assertFalse(self.p._file_request_at_intake(NS(role="owner", text="send 12"), "text", None))
        self.assertFalse(self.p._file_request_at_intake(NS(role="dc", text=d.text), "text", None))
        self.assertFalse(self.p._file_request_at_intake(d, "text", "YES"))

    def test_a_file_changed_into_a_denied_one_is_not_sent(self):
        self.ask("send me SD-LAN-0043")
        self.r2.unlink()
        out = self.ask("1")
        self.assertEqual(out[0]["payload"]["message"], FR.message("en", "gone"))



class TestDraftWords(unittest.TestCase):
    def test_a_back_draft_damper_is_no_draft(self):
        for n in ("Back Draft Dampers", "Back-draft damper", "Backdraft Dampers", "04- BACK_DRAFT dampers", "Draft Curtains"):
            self.assertFalse(FR.old_folder_name(n) or FR.old_file_name(n), n)
        for n in ("Back Draft Dampers DRAFT", "Draft", "DRAFT for review"):
            self.assertTrue(FR.old_folder_name(n) and FR.old_file_name(n), n)


if __name__ == "__main__":
    unittest.main()
