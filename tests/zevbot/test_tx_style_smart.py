"""The transmittal / file path speaks in the bot's house style (every builder), and a miss is a helpful card, not a dead
end; the lookup goes straight to a reference's folder on a slow share (owner, live 18 Nov 11:02: "Tec Gen 91" then a
swipe-reply "Send Commented Copy" got two plain lines and no file, although the commented copy was on the share).
SYNTHETIC data only: invented titles, a synthetic folder tree with the real share's shape."""
from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import coversheet as CS
from zevbot import filereq as FR
from zevbot import housestyle as HS
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0
from tests.zevbot.helpers import OWNER
from tests.zevbot.test_comment_sheets import add_page, head, house
from tests.zevbot.test_transmittals import ROWS, make_form, make_index

TEC = ("TEC", "GEN", 91)
TEC_FULL = "HVP-PLAZA-TEC-GEN-NGB-KES-0091"
TEC_TITLE = "Sample Tracker – CIVIL"
TEC_ROW = (TEC_FULL, "TEC-GEN-0091", "TEC", "GEN", TEC_TITLE, 0, "2026-09-09", "2026-09-10", "C")
SHAPES = ("HVP-PLAZA-TEC-GEN-NGB-KES 0091_00 - Sample Tracker – CIVIL (07-Sep-2026).pdf",
          "HVP-PLAZA-TEC-GEN-NGB-KES 0091_00 -Revise & Resubmit (C)- Sample Tracker - CIVIL (07-Sep-2026) - CS.pdf")


def tec_tree(root: Path, with_cs: bool = True, decoys: int = 0) -> Path:
    """4. SUBMITTALS with the real share's shape: 05- Technical Submittal / General / TEC-GEN / <ref> / files + soft copy,
    other type folders beside it (and `decoys` big ones, to show they are not walked)."""
    ref_dir = root / "05- Technical Submittal" / "General" / "TEC-GEN" / TEC_FULL
    make_form(ref_dir / SHAPES[0], TEC_FULL, 0, "signed")
    if with_cs:
        make_form(ref_dir / SHAPES[1], TEC_FULL, 0, "commented")
    (ref_dir / "soft copy").mkdir(parents=True, exist_ok=True)
    (ref_dir / "soft copy" / f"{TEC_FULL}_00.docx").write_bytes(b"PK docx")
    make_form(ref_dir / "soft copy" / "TEC-GEN-0091-RC.pdf", TEC_FULL, 0, "commented")
    for name in ("TEC-CIV", "QQQ"):
        for n in range(1, 4):
            (root / "05- Technical Submittal" / name / f"HVP-PLAZA-TEC-{name[-3:]}-NGB-KES-{n:04d}").mkdir(parents=True,
                                                                                                          exist_ok=True)
    for top in ("01- Correspondence", "02- Shop Drawings", "03- Material Submission"):
        for n in range(decoys):
            (root / top / f"folder {n}" / "sub a" / "sub b").mkdir(parents=True, exist_ok=True)
    return root


class TestServerShapes(unittest.TestCase):
    """The file names of the real folder, and the lookup that goes straight to it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-tec-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_real_file_name_shapes_read_as_the_reference_and_revision(self):
        self.assertEqual(TX.ref_rev_of(Path(SHAPES[0])), (TEC, 0))                       # "KES 0091_00": a space
        self.assertEqual(TX.ref_rev_of(Path(SHAPES[1])), (TEC, 0))                       # "- CS" comment sheet copy
        self.assertEqual(TX.ref_rev_of(Path(f"{TEC_FULL}_00.docx")), (TEC, 0))           # "KES-0091_00"
        self.assertEqual(TX.ref_rev_of(Path("HVP-PLAZA-TEC-GEN-NGB-KES 0091_01 x.pdf")), (TEC, 1))
        short = Path("TEC-GEN-0091-C-RC.pdf")
        self.assertEqual(FR._ref_tuples(short.stem), (TEC,))                             # the short form names the reference
        self.assertIsNone(TX.ref_rev_of(short))                                           # but shows no revision: never a guess
        self.assertEqual(TX.ref_rev_of(Path("R0") / "TEC-GEN-0091-C-RC.pdf"), (TEC, 0))   # its Rn folder gives it
        self.assertEqual(TX.ref_rev_of(Path("PRQ-QQQ-009-03-RC.pdf")), (("PRQ", "QQQ", 9), 3))   # 009 and -03

    def test_the_lookup_goes_to_the_type_folder_and_stops_there(self):
        root = tec_tree(self.tmp / "4. SUBMITTALS", decoys=30)
        seen = []
        real = TX.os.walk

        def walk(top, *a, **k):
            for dirpath, dirnames, filenames in real(top, *a, **k):
                seen.append(dirpath)
                yield dirpath, dirnames, filenames
        with mock.patch.object(TX.os, "walk", walk):
            dirs = TX.ref_dirs([str(root)], TEC)
        self.assertEqual([Path(d).relative_to(root).parts for d in dirs],
                         [("05- Technical Submittal", "General", "TEC-GEN", TEC_FULL)])
        self.assertFalse([d for d in seen if "01- Correspondence" in d or "02- Shop Drawings" in d], seen[:5])
        self.assertLess(len(seen), 12, seen)                                              # a few listings, not the share

    def test_the_discipline_folder_is_tried_first_and_a_prequalification_path_too(self):
        root = self.tmp / "4. SUBMITTALS"
        (root / "07- Prequalification" / "QQQ" / "HVP-PLAZA-PRQ-QQQ-NGB-KES-0009" / "R3").mkdir(parents=True)
        for d in ("Architectural", "ID", "Landscape", "PRQ-CIV", "Structural"):
            (root / "07- Prequalification" / d / "HVP-PLAZA-PRQ-QQQ-NGB-KES-0001").mkdir(parents=True)
        (root / "01- Correspondence" / "x").mkdir(parents=True)
        dirs = TX.ref_dirs([str(root)], ("PRQ", "QQQ", 9))
        self.assertEqual([Path(d).relative_to(root).parts for d in dirs],
                         [("07- Prequalification", "QQQ", "HVP-PLAZA-PRQ-QQQ-NGB-KES-0009")])

    def test_a_reference_filed_elsewhere_is_still_found_by_the_rest_of_the_share(self):
        root = self.tmp / "4. SUBMITTALS"
        (root / "05- Technical Submittal" / "General").mkdir(parents=True)
        (root / "20- Other documents" / "misc" / TEC_FULL).mkdir(parents=True)
        dirs = TX.ref_dirs([str(root)], TEC)
        self.assertEqual([Path(d).relative_to(root).parts for d in dirs], [("20- Other documents", "misc", TEC_FULL)])

    def test_the_legacy_rc_is_cached_as_rev_0_when_its_header_is_verified(self):
        """Opus L1: with no named CS beside it, `soft copy/TEC-GEN-0091-RC.pdf` (one logged revision, its form header reads
        Rev 00) is cached as the commented copy of rev 0."""
        root = tec_tree(self.tmp / "4. SUBMITTALS", with_cs=False)
        cfg = {"paths": {"gmail_index": str(make_index(self.tmp / "i.sqlite", [TEC_ROW]))},
               "transmittals": {"dir": str(self.tmp / "tx"), "server_roots": [str(root)]}}
        cache = TX.Cache(self.tmp / "tx")
        counts = TX.find_on_server(cache, cfg, TEC)
        self.assertEqual((counts["rc_rev_by_context"], counts["cached_commented"], counts["header_unread"]), (1, 1, 0), counts)
        self.assertIn(CS.COMMENTED, cache.sheets(TEC)[0])

    def test_the_scan_gets_its_own_budget_so_the_cover_is_reached(self):
        """Live 18 Nov: the folder search used the whole 40 s, the scan had 5 s and stopped after the first PDF."""
        root = tec_tree(self.tmp / "4. SUBMITTALS")
        cfg = {"paths": {"gmail_index": str(make_index(self.tmp / "i.sqlite", [TEC_ROW]))},
               "transmittals": {"dir": str(self.tmp / "tx"), "server_roots": [str(root)]}}
        cache = TX.Cache(self.tmp / "tx")
        t = {"now": 0.0}

        def clock():
            t["now"] += 6.0                                                               # every check costs six "seconds"
            return t["now"]
        found: list = []
        counts = TX.find_on_server(cache, cfg, TEC, clock=clock, budget_s=1000.0, scan_budget_s=10 ** 6, found=found)
        self.assertEqual(counts["cached_commented"], 1, counts)
        self.assertEqual([Path(d).relative_to(root).parts[:3] for d in found],
                         [("05- Technical Submittal", "General", "TEC-GEN")])
        self.assertIn(CS.COMMENTED, cache.sheets(TEC)[0])

    def test_every_root_gets_its_first_pass_and_all_hits_are_collected(self):
        """Review M2: a hit in the first root must not hide the same reference in the second."""
        a, b = self.tmp / "serverA", self.tmp / "serverB"
        (a / "05- Technical Submittal" / "General" / "TEC-GEN" / TEC_FULL).mkdir(parents=True)
        (b / "05- Technical Submittal" / "General" / "TEC-GEN" / TEC_FULL).mkdir(parents=True)
        (b / "01- Correspondence" / "x").mkdir(parents=True)
        dirs = TX.ref_dirs([str(a), str(b)], TEC)
        self.assertEqual(sorted(Path(d).relative_to(self.tmp).parts[0] for d in dirs), ["serverA", "serverB"])

    def test_a_slow_first_root_does_not_stop_the_second_roots_first_pass(self):
        a, b = self.tmp / "slowA", self.tmp / "fastB"
        for n in range(60):
            (a / "05- Technical Submittal" / f"folder {n:02d}").mkdir(parents=True)        # a big type folder, no ref
        (b / "05- Technical Submittal" / "General" / "TEC-GEN" / TEC_FULL).mkdir(parents=True)
        tick = {"t": 0.0}

        def clock():
            tick["t"] += 1.0                                                              # one second per directory read
            return tick["t"]
        dirs = TX.ref_dirs([str(a), str(b)], TEC, clock=clock, budget_s=20.0)
        self.assertEqual([Path(d).relative_to(self.tmp).parts[0] for d in dirs], ["fastB"])   # A ran out of its share, B did not

    def test_a_linked_top_level_folder_is_not_entered(self):
        root = tec_tree(self.tmp / "4. SUBMITTALS")
        real = FR._is_link
        with mock.patch.object(FR, "_is_link", lambda p: str(p).endswith("05- Technical Submittal") or real(p)):
            self.assertEqual(TX.ref_dirs([str(root)], TEC), [])

    def test_a_long_server_path_is_cut_in_the_checked_row(self):
        m = TX.miss_text("en", "fresh cover sheet", TEC_FULL, 0, None, {"server": " › ".join(["folder name"] * 40), "mail": None})
        row = next(x for x in m.splitlines() if "*Checked:*" in x)
        self.assertLessEqual(len(row), 160, row)
        self.assertTrue(row.endswith("…)"), row)
        self.assertEqual(HS.problems(m), [])


class TestHouseStyleWalk(unittest.TestCase):
    """Every user-facing builder of the transmittal and file path, in both languages: a bold heading with one emoji, then
    only labelled rows, numbered picks and an italic footer. No plain message can come back."""
    REC = {"ref": TEC_FULL, "title": TEC_TITLE, "status": "C", "returned": "2026-09-10", "sent": "2026-09-09", "type": "TEC"}
    LONG = {**REC, "title": "Long title " * 120}
    UR = {**REC, "status": "UR", "returned": ""}

    def messages(self):
        out = []
        for lang in ("en", "ar"):
            t = TX.TEXT[lang]
            out += [TX.refused_text(lang), TX.unknown_text(lang, "TEC-GEN-0999"), TX.no_log_text(lang),
                    TX.no_rev_text(lang, TEC_FULL, 5, [0, 1]), TX.failed_text(lang), TX.failed_text(lang, TEC_FULL, 0),
                    TX.too_large_text(lang, TEC_FULL, 0, 70.5), TX.rev_unread_text(lang, TEC_FULL, [0, 1]),
                    TX.all_revs_text(lang, TEC_FULL, "TEC-GEN-0091", [(0, "commented"), (1, t["all_none"])]),
                    TX.pick_again_text(lang), TX.ask_reference_text(lang)]
            for sources in (("server",), ("mail",), ("server", "mail")):
                for rec in (self.REC, self.UR, self.LONG, None):
                    out.append(TX.fetching_text(lang, t["kind_miss"][CS.COMMENTED], TEC_FULL, 0, rec, sources))
            opts = [("Fresh cover sheets", "Rev 0", {}), ("Commented copy", "Rev 1", {})]
            for where in (None, {"server": "", "mail": ""}, {"server": "no folder", "mail": "no mail", "down": False},
                          {"server": None, "mail": None, "down": True},
                          {"server": "05- Technical Submittal › General", "mail": "the lookup failed"}):
                for options in (None, [], opts):
                    for rec in (self.REC, self.LONG, None):
                        out.append(TX.miss_text(lang, t["kind_miss"][CS.COMMENTED], TEC_FULL, 0, rec, where, options))
            for refers in (False, True):
                for sent in (False, True):
                    out.append(TX.comment_missing_text(lang, TEC_FULL, 0, self.REC, {"server": ""}, refers, sent))
            for rec in (self.REC, self.LONG, None):
                out.append(TX.link_text(lang, TEC_FULL, 0, rec, t["link_large"], "https://example.sharepoint.com/x"))
                for kind in ("", "fresh", CS.COMMENTED, TX.COMMENT, TX.FULL):
                    out.append(TX.confirm_text(lang, kind, TEC_FULL, 0, "A title"))
                    out.append(TX.confirm_text(lang, kind, TEC_FULL, None, ""))
            for kind in TX.SERVED_KINDS + TX.COMMENT_KINDS:
                for rec in (self.REC, self.UR, self.LONG, None):
                    out.append(TX.caption(kind, rec, TEC, 0, lang, 1000, (1, 2, 1)))
            msg, _ = TX.topic_message({}, TX.TopicAsk(lang, "tracker", "TEC", ""), [(TEC, TEC_TITLE), (("TEC", "CIV", 3), "")])
            out += [msg, TX.topic_message({}, TX.TopicAsk(lang, "tracker", "TEC", ""), [])[0]]
            ask = FR.FileAsk(lang, "SD-LAN-0043")
            found = [FR.Found(Path(f"/x/HVP_{n}.pdf"), f"HVP_{n} Planting.pdf", 0, 1.0, 10) for n in range(8)] if hasattr(FR, "Found") else []
            for key in ("refused", "not_set_up", "none", "partial", "pick", "too_large", "failed", "gone"):
                out.append(FR.message(lang, key, q="SD-LAN-0043", mb=70, lim=64))
            out += [FR.file_caption("SD-LAN-0043_02 Planting.pdf", lang), FR.file_caption("x" * 400 + ".pdf", lang),
                    FR.too_large_text(lang, 70 << 20, 64 << 20)]
            if found:
                out += [FR.list_text(ask, found, True), FR.list_text(ask, found, False), FR.list_text(ask, found[:2], True)]
        return out

    def test_every_builder_is_in_the_house_style(self):
        msgs = self.messages()
        self.assertGreater(len(msgs), 300)
        for m in msgs:
            self.assertEqual(HS.problems(m), [], m)
            self.assertLessEqual(len(m), 1000, m[:80])

    def test_the_two_languages_have_the_same_keys(self):
        for k in TX.TEXT["en"]:
            self.assertIn(k, TX.TEXT["ar"], k)
        for k in TX.TEXT["ar"]:
            self.assertIn(k, TX.TEXT["en"], k)
        for part in ("h", "n", "f"):
            self.assertEqual(sorted(FR.TEXT["en"][part]), sorted(FR.TEXT["ar"][part]), part)

    def test_the_style_checker_rejects_a_plain_message(self):
        for bad in ("Getting the fresh cover sheet for X Rev 0…", "The fresh cover sheet isn't available yet.",
                    "\U0001F50E *Heading*\nA plain sentence in the body.", "*No emoji heading*",
                    "\U0001F50E \U0001F4C4 *Two emoji*", "\U0001F50E *Heading*\n" + "\U0001F4C4 *Ref:* x\n" * 120):
            self.assertNotEqual(HS.problems(bad), [], bad)

    def test_the_status_card_shape(self):
        m = TX.miss_text("en", "commented cover sheet", TEC_FULL, 0, self.REC,
                         {"server": "05- Technical Submittal › General › TEC-GEN", "mail": "no indexed return mail"},
                         [("Fresh cover sheets", "Rev 0", {}), ("Full submittal", "Rev 0", {})])
        self.assertEqual(m.splitlines(), [
            "\U0001F50E *Commented cover sheet not found*",
            f"\U0001F4C4 *Ref:* {TEC_FULL} Rev 0",
            f"• *Title:* {TEC_TITLE}",
            "\U0001F501 *Status:* Revise & resubmit (Code C)",
            "\U0001F4EC *Returned:* 10 Sep 2026",
            "• *Checked:* The office server (05- Technical Submittal › General › TEC-GEN)",
            "• *Checked:* Gmail (no indexed return mail)",
            "• *Available now:*", "",
            "1. *Fresh cover sheets* · Rev 0", "2. *Full submittal* · Rev 0", "",
            "_Reply with the number._"])
        f = TX.fetching_text("en", "commented cover sheet", TEC_FULL, 0, self.REC, ("server", "mail"))
        self.assertEqual(f.splitlines()[0], "⏳ *Fetching commented cover sheet*")
        self.assertEqual(f.splitlines()[-1], "_Checking the office server and Gmail…_")

    def test_the_pilot_never_sends_a_plain_literal_on_the_transmittal_or_file_path(self):
        """The guard against a plain message coming back: every send of the path is a builder's result."""
        src = (Path(__file__).resolve().parents[2] / "zevbot" / "pilot.py").read_text(encoding="utf-8")
        for m in re.finditer(r"(?:\bsay|_send_text)\(([^\n]*)", src):
            first = m.group(1).split(",")[0].strip()
            if "transmittal" in m.group(0) or "file_request" in m.group(0) or m.group(0).startswith("say("):
                self.assertFalse(re.match(r"""^f?["']""", first), m.group(0))


class TestTecGenReplay(T0.TestPilot):
    """The owner's conversation of 18 Nov 11:02, replayed with a synthetic share of the real shape."""

    def setUp(self):
        super().setUp()
        self.index = make_index(self.tmp / "tec.sqlite", list(ROWS) + [TEC_ROW])
        self.topic_rows_db()
        self.root = tec_tree(self.tmp / "share" / "4. SUBMITTALS", decoys=5)
        self.remake({"server_roots": [str(self.root)]})

    def remake(self, tx=None):
        self.make(tx)
        self.p.messages_db = self.msgdb

    def msgs(self, out):
        return [o["payload"]["message"] for o in out]

    def status_card(self):
        return self.bot_said("\U0001F4CA *Technical: revise & resubmit* \U0001F501\n"
                             f"\U0001F4C4 *Ref:* {TEC_FULL} (Rev 0)\n• *Title:* {TEC_TITLE}\n"
                             "\U0001F4EC *Returned:* 10 Sep 2026\n❔ *Status:* Revise & resubmit (Code C)")

    def run_request(self):
        n = len(self.dry())
        self.ask_quoting("Send Commented Copy", self.status_card())
        self.p.wait_on_demand()
        return self.msgs(self.dry()[n:]), self.dry()[n:]

    def test_the_commented_copy_on_the_share_is_found_and_sent_in_the_house_style(self):
        m, out = self.run_request()
        self.assertEqual(head(m[0]), "⏳ *Fetching commented cover sheet*")           # the progress card
        self.assertIn(f"\U0001F4C4 *Ref:* {TEC_FULL} Rev 0", m[0].splitlines())
        self.assertIn(f"• *Title:* {TEC_TITLE}", m[0].splitlines())
        self.assertEqual(m[0].splitlines()[-1], "_Checking the office server…_")
        self.assertEqual(out[1].get("class"), "request", m)                               # the file
        self.assertEqual(head(m[1]), "\U0001F4EC *Commented cover sheet*")
        self.assertIn("\U0001F4EC *Returned:* 10 Sep 2026", m[1].splitlines())
        self.assertIn("(Code C)", m[1])
        self.assertEqual(len(m), 2, m)                  # "Send Commented Copy" did not ask for the sheet: no card
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.model.calls, [])
        self.assertIn(CS.COMMENTED, TX.Cache(self.cache_dir).sheets(TEC)[0])             # cached for next time

    def test_when_it_truly_is_not_there_the_card_says_where_it_looked_and_offers_what_is_cached(self):
        shutil.rmtree(self.root)
        tec_tree(self.root, with_cs=False)
        (self.root / "05- Technical Submittal" / "General" / "TEC-GEN" / TEC_FULL / "soft copy" / "TEC-GEN-0091-RC.pdf").unlink()
        fresh = make_form(self.tmp / "tecf.pdf", TEC_FULL, 0, "signed")
        self.cache.put(TEC, 0, CS.FRESH_SIGNED, fresh.read_bytes(), 1, TX.RANK_LOCAL, str(fresh), fresh.stat().st_mtime)
        m, out = self.run_request()
        self.assertEqual(len(m), 2, m)                                                    # the progress card and the answer
        lines = house(self, m[1], footer="_Reply with the number._", numbered=True, rows=(
            f"\U0001F4C4 *Ref:* {TEC_FULL} Rev 0", f"• *Title:* {TEC_TITLE}",
            "\U0001F4EC *Returned:* 10 Sep 2026",                                          # MASTER LOGS context
            "• *Checked:* The office server (05- Technical Submittal › General › TEC-GEN)"))
        self.assertEqual(lines[0], "\U0001F50E *Commented cover sheet not found*")
        self.assertTrue(any("(Code C)" in x for x in lines), lines)
        self.assertIn("1. *Fresh cover sheets* · Rev 0", lines)                           # what IS available, to pick
        self.assertEqual(self.p.style_problems, [])
        out = self.ask("5")                                                               # beyond the card: asked again
        self.assertEqual(self.msgs(out), [TX.pick_again_text("en")])
        out = self.ask("1")                                                               # a bare number picks it
        self.assertEqual(len(out), 1, self.msgs(out))
        self.assertEqual(out[0]["class"], "request")
        self.assertIn("*Fresh cover sheet (signed", head(self.msgs(out)[0]))
        self.assertEqual(self.model.calls, [])
        out = self.ask("1")                                                               # used up: not sent again
        self.assertEqual([o.get("class") for o in out], [None])
        self.assertEqual(self.model.calls, ["1"])

    def test_a_swipe_reply_to_the_not_found_card_picks_its_option(self):
        shutil.rmtree(self.root)
        tec_tree(self.root, with_cs=False)
        (self.root / "05- Technical Submittal" / "General" / "TEC-GEN" / TEC_FULL / "soft copy" / "TEC-GEN-0091-RC.pdf").unlink()
        # (the legacy RC copy is read now that the log makes its revision clear: this card needs no commented copy at all)
        fresh = make_form(self.tmp / "tecf.pdf", TEC_FULL, 0, "signed")
        self.cache.put(TEC, 0, CS.FRESH_SIGNED, fresh.read_bytes(), 1, TX.RANK_LOCAL, str(fresh), fresh.stat().st_mtime)
        m, _ = self.run_request()
        card_id = self.bot_said(m[1])                                                     # the bridge stored it
        out = self.ask_quoting("1", card_id)
        self.assertEqual((len(out), out[0].get("class")), (1, "request"), self.msgs(out))

    def test_an_offline_share_is_named_in_the_card(self):
        self.remake({"server_roots": [str(self.tmp / "no" / "share")]})
        m, _ = self.run_request()
        self.assertEqual(head(m[0]), "⏳ *Fetching commented cover sheet*")
        self.assertEqual(head(m[1]), "\U0001F50E *Commented cover sheet not available yet*")
        self.assertIn("• *The office server:* not reachable", m[1].splitlines())
        self.assertEqual(self.p.style_problems, [])

    def test_the_lookup_does_not_wait_for_a_whole_share_walk(self):
        """The share is slow: the bot must not walk it (here: any listing of a decoy folder fails the test)."""
        real = TX.os.walk

        def walk(top, *a, **k):
            for dirpath, dirnames, filenames in real(top, *a, **k):
                self.assertNotIn("01- Correspondence", dirpath)
                yield dirpath, dirnames, filenames
        with mock.patch.object(TX.os, "walk", walk):
            m, out = self.run_request()
        self.assertEqual(out[1].get("class"), "request", m)

    def test_a_slow_lookup_sends_one_interim_card_and_then_the_result(self):
        """24 Nov (owner rule, one message per event): a slow lookup is told ONCE ('Fetching ...'), never a second
        'Still looking' card; the result follows."""
        import threading
        import time
        gate = threading.Event()

        def slow(full, key, rev, **kw):
            gate.wait(20)
            return {"attachments": [], "links": [], "returned": []}
        self.remake({"gmail_fetch": True})
        self.p.tx_fetcher = slow
        self.p.od_patience_s = 0.05                                                        # the old second card would fire
        n = len(self.dry())
        self.ask_quoting("Send Commented Copy", self.status_card())
        for _ in range(200):
            if len(self.dry()) - n >= 1:
                break
            time.sleep(0.05)
        time.sleep(0.4)                                                                    # well past the old patience
        m = self.msgs(self.dry()[n:])
        self.assertEqual(len(m), 1, m)
        self.assertEqual(head(m[0]), "\u23f3 *Fetching commented cover sheet*")
        gate.set()
        self.p.wait_on_demand()
        m = self.msgs(self.dry()[n:])
        self.assertEqual(len(m), 2, m)                                                     # one interim, then the result
        self.assertEqual(sum(1 for x in m if "Still looking" in head(x)), 0)
        self.assertEqual(head(m[1]), "\U0001F50E *Commented cover sheet not found*")
        self.assertEqual(self.p.style_problems, [])

    def test_a_quick_lookup_sends_no_still_looking_card(self):
        m, _ = self.run_request()
        self.assertFalse([x for x in m if "Still looking" in head(x)])


class TestOneNumberedListOwnsABareNumber(T0.TestPilot):
    """Review H1 / M1 / M3: the newest numbered list (a topic list, a "not found" card's options, an F9 file list) owns a
    bare number, whichever of the three put it last; a number it does not have is asked again; a served pick is used up."""

    def setUp(self):
        super().setUp()
        docs = Path(tempfile.mkdtemp(prefix="zevbot-docs-"))
        self.addCleanup(shutil.rmtree, docs, True)
        self.docs = docs / "docs"
        now = 1_700_000_000.0
        for n, rev in enumerate(("00", "01", "02")):
            f = self.docs / "SD" / f"HVP-PLAZA-SD-LAN-NGB-KES-0043_{rev} Planting.pdf"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"%PDF " + rev.encode())
        self.topic_rows()                                    # the topic list rows, a messages db, a pilot
        self.remake()

    def remake(self, tx=None):
        self.make(tx)
        self.p.messages_db = self.msgdb

    def make(self, tx=None):
        cfg = self.mcfg(roles={OWNER: "owner"}, files={"enabled": True, "request_roots": [str(getattr(self, "docs", self.tmp / "nodocs"))],
                                                       "request": {"max_bytes": 1 << 20}})
        cfg["paths"]["gmail_index"] = str(self.index)
        cfg["transmittals"] = {"dir": str(self.cache_dir), **(tx or {})}
        self.cfg = cfg
        self.p, self.ob = self.pilot(cfg, self.model)

    def msgs(self, out):
        return [o["payload"]["message"] for o in out]

    def option_card(self):
        out = self.ask("full submittal of MAT-LAN-0016")                                  # a miss with three options
        self.assertEqual(head(self.msgs(out)[0]), "\U0001F50E *Full submittal not available yet*")
        return out

    def file_list(self):
        out = self.ask("send me SD-LAN-0043")                                             # an F9 list of three files
        self.assertEqual(head(self.msgs(out)[0]), "\U0001F4C2 *3 files match SD-LAN-0043*")
        return out

    def topic_list(self):
        out = self.ask("commented cover page of quillcell")
        self.assertEqual(head(self.msgs(out)[0]), "\U0001F50E *Submittals matching quillcell*")
        return out

    def test_option_card_then_file_list_then_a_number_serves_the_file(self):
        self.option_card()
        self.file_list()
        out = self.ask("2")
        self.assertEqual(self.msgs(out)[0].splitlines()[0], "\U0001F4CE *File*", self.msgs(out))   # the F9 file, not an option
        self.assertEqual(self.p.style_problems, [])

    def test_file_list_then_option_card_then_a_number_serves_the_option(self):
        self.file_list()
        self.option_card()
        out = self.ask("2")
        self.assertIn("*Commented cover sheet*", head(self.msgs(out)[0]))
        self.assertEqual(out[0].get("class"), "request")

    def test_topic_list_then_file_list_then_a_number_serves_the_file(self):
        self.topic_list()
        self.file_list()
        self.assertEqual(self.msgs(self.ask("2"))[0].splitlines()[0], "\U0001F4CE *File*")

    def test_file_list_then_topic_list_then_a_number_serves_the_topic_item(self):
        self.file_list()
        self.topic_list()
        out = self.ask("2")
        self.assertIn("SD-LAN-NGB-KES-0060", " ".join(self.msgs(out)))

    def test_option_card_then_topic_list_then_a_number_serves_the_topic_item(self):
        self.option_card()
        self.topic_list()
        self.assertIn("SD-LAN-NGB-KES-0060", " ".join(self.msgs(self.ask("2"))))

    def test_topic_list_then_option_card_then_a_number_serves_the_option(self):
        self.topic_list()
        self.option_card()
        out = self.ask("2")
        self.assertIn("*Commented cover sheet*", head(self.msgs(out)[0]))

    def test_a_number_the_newest_card_does_not_have_is_asked_again_never_read_against_an_older_list(self):
        self.file_list()                                                                  # three files: "3" would fit it
        self.clock.t += 5
        self.p.option_picks.put(self.state_hkey(), "en", ("MAT", "LAN", 16), "card", [{"rev": 1, "kind": "fresh"}])
        out = self.ask("3")
        self.assertEqual(self.msgs(out), [TX.pick_again_text("en")])

    def state_hkey(self):
        return self.p.state.hid(OWNER)

    def test_a_served_option_is_used_up_so_a_repeated_number_does_not_send_again(self):
        self.option_card()
        out = self.ask("1")
        self.assertEqual(out[0].get("class"), "request")
        again = self.ask("1")
        self.assertEqual([o.get("class") for o in again], [None])                          # not resent
        self.assertEqual(self.model.calls, ["1"])
        self.assertEqual(self.p.style_problems, [])


for _cls in (TestTecGenReplay, TestOneNumberedListOwnsABareNumber):
    for _name in dir(T0.TestPilot):
        if _name.startswith("test") and _name not in _cls.__dict__:
            setattr(_cls, _name, None)


if __name__ == "__main__":
    unittest.main()
