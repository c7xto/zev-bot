"""Professional message design (owner: "standards must be kept for the design"): topic lists with full, clean titles in
one block per item, one icon in the heading, relevance, MORE paging, the plain data-age note; the back-online
message. SYNTHETIC data only: every reference, title, product name and time below is invented."""
from __future__ import annotations

import datetime as _dt
import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot import watchdog as wd
from zevbot.dc import arabic_text as AT
from zevbot.dc import display as D
from zevbot.dc.emoji import decorate
from zevbot.dc.service import DCService
from zevbot.dc.topic import MorePages
from tests.zevbot.test_dc_director_a import NOW, Case, D as DATE, R

ROWS = [
    R("WIR", "GEN", 1, "0", "Inspection Request for GROUT FILLING TO BAY 7 QX PART C", DATE(2026, 10, 1),
      DATE(2026, 10, 2), "B"),
    R("WIR", "GEN", 2, "0", "Inspection Request for SEALER COAT ABOVE GROUT BAY 9", DATE(2026, 11, 1),
      DATE(2026, 11, 2), "B"),
    R("WIR", "GEN", 3, "0", "Grout filling bay 9 part K", DATE(2026, 10, 5), DATE(2026, 10, 6), "B"),
    R("WIR", "GEN", 4, "0", "Protection board on grout bay 7", DATE(2026, 11, 3), DATE(2026, 11, 4), "A"),
    R("MAT", "GEN", 5, "0", "Material Submittal of Flowable Grout (Non Shrink  Sand Cement Mix).",
      DATE(2026, 9, 1), DATE(2026, 9, 20), "B"),
] + [R("MAT", "GEN", 10 + i, "0", f"Material Submittal of Long Valve Assembly Number {i} With A Very Long Description "
       f"Of The Valve And Its Fittings For Bay {i}", DATE(2026, 10, 1 + i), "", "UR") for i in range(9)]


class DesignCase(Case):
    rows, mails = ROWS, []


class TestTopicList(DesignCase):
    def test_full_clean_titles_one_block_each_one_icon(self):
        text = self.ask("grout status")["display"]
        self.assertTrue(text.startswith("\U0001F50E *Grout — 5 items*\n"), text)
        self.assertNotIn("…", text)                                               # never a cut title
        blocks = D.list_blocks(text)
        self.assertEqual(blocks["MAT-GEN-0005"][0],
                         "Material Submittal of Flowable Grout (Non Shrink Sand Cement Mix)")   # no stop, one space
        self.assertEqual(text.count("\U0001F50E"), 1)                             # one icon, in the heading
        self.assertEqual(decorate(text), text)                                    # nothing added per row
        self.assertIn("\n\n• *MAT-GEN-0005:* Material Submittal", text)                 # a blank line before each item

    def test_one_type_asked_is_filtered_and_named_and_the_topic_comes_first(self):
        res = self.ask("WIR for grout status")
        text = res["display"]
        self.assertTrue(text.startswith("\U0001F50E *Grout inspection requests — 4 items*"), text)
        keys = list(D.list_blocks(text))
        self.assertNotIn("MAT-GEN-0005", keys)                                    # only the type asked for
        self.assertEqual(set(keys[:2]), {"WIR-GEN-0001", "WIR-GEN-0003"})         # about grout first
        self.assertEqual(set(keys[2:]), {"WIR-GEN-0002", "WIR-GEN-0004"})         # 'above / on grout' last
        self.assertIn("2 of them mention it only as a location (work above or on it); they are listed last.", text)
        self.assertEqual(D.list_blocks(text)["WIR-GEN-0001"][0],
                         "Inspection Request for Grout Filling to Bay 7 QX Part C")   # QX is a code, kept
        self.assertEqual([m["ref"][-4:] for m in res["matches"]], [k[-4:] for k in keys])   # shown, in order

    def test_heading_splits_by_type(self):
        text = self.ask("grout status")["display"]
        self.assertIn("\n📊 *Types:* 1 material submittal, 4 inspection requests (counted, not listed)\n", text)

    def test_more_pages_through_the_list_in_one_message_each(self):
        first = self.ask("valve assembly")
        text = first["display"]
        self.assertLessEqual(len(text), D.MAX_CHARS)
        n1 = len(D.list_blocks(text))
        self.assertGreater(n1, 0)
        self.assertLess(n1, 9)
        self.assertIn(f"Showing 1–{n1} of 9. Reply MORE to see more ({9 - n1} left).", text)
        self.assertIn("MORE", first["note"])
        second = self.ask("MORE")
        keys2 = list(D.list_blocks(second["display"]))
        self.assertTrue(keys2)
        self.assertFalse(set(keys2) & set(D.list_blocks(text)))                  # the NEXT items, never repeats
        self.assertIn(f"Showing {n1 + 1}–", second["display"])
        seen = set(D.list_blocks(text)) | set(keys2)
        while "Reply MORE" in second["display"]:
            second = self.ask("more")
            seen |= set(D.list_blocks(second["display"]))
        self.assertEqual(len(seen), 9)
        self.assertIn("Send a reference for full details.", second["display"])
        self.assertIn("nothing more", self.ask("MORE")["display"])               # the list is done

    def test_more_survives_a_new_service_per_message(self):
        """The lookup server is started anew for each message: the page must come from the state dir file."""
        first = self.ask("valve assembly")["display"]
        cfg = {"paths": {"master_logs": str(self.tmp / "ml.xlsx"), "gmail_index": str(self.gi),
                         "dc_discrepancies": str(self.tmp / "d.sqlite")}, "dc": {"consultant_name": "QQ"}}
        fresh = DCService(cfg, clock=lambda: NOW, tmp_dir=str(self.tmp / "c"), state_dir=self.tmp / "st")
        second = fresh.lookup("MORE", "admin", "s1")["display"]
        self.assertTrue(D.list_blocks(second))
        self.assertFalse(set(D.list_blocks(second)) & set(D.list_blocks(first)))
        self.assertIn("nothing more", fresh.lookup("MORE", "admin", "someone-else")["display"])   # per sender

    def test_more_after_a_yes_no_list_pages_too(self):
        first = self.ask("are the valve assemblies approved?")
        self.assertTrue(first["display"].splitlines()[1].startswith("💬 *Answer:* Not yet"), first["display"])
        second = self.ask("MORE")["display"]
        self.assertTrue(second.startswith("\U0001F50E *Valve assemblies — 9 items*"), second)   # no lead again
        self.assertTrue(D.list_blocks(second))
        self.assertFalse(set(D.list_blocks(second)) & set(D.list_blocks(first["display"])))

    def test_type_suffix_only_when_every_item_is_that_type(self):
        text = self.ask("material submittals for valve assembly")["display"]
        self.assertTrue(text.startswith("\U0001F50E *Valve assembly material submittals — 9 items*"), text)
        self.assertTrue(self.ask("grout status")["display"].startswith("\U0001F50E *Grout — 5 items*"))  # mixed: none

    def test_arabic_list(self):
        res = self.svc.lookup("grout status", "admin", "x")                      # English text, translated below
        ar = AT.translate(res["display"])
        self.assertIn("*Grout — 5 بنداً*", ar)
        self.assertIn("1 طلب مواد، 4 طلبات فحص (محسوبة، غير معروضة)", ar)          # one item: the singular
        lines = ar.split("\n")
        i = next(k for k, ln in enumerate(lines) if ln.startswith("• *MAT-GEN-0005:*"))
        self.assertEqual(lines[i], "• *MAT-GEN-0005:* Material Submittal of Flowable Grout (Non Shrink Sand Cement Mix)")
        self.assertTrue(lines[i + 1].startswith("• *الحالة:* عاد 20 Sep"), lines[i + 1])   # the status line in Arabic
        self.assertIn("من 27 المعروضة", AT.translate("Showing 1–5 of the 27 listed. Reply MORE to see more (22 left)."))


class TestLocationRule(DesignCase):
    def test_place_only_vs_about(self):
        recs = [{"key": k, "title": t} for k, t in [
            ("A", "Inspection Request on grout filling bay 2"),      # about grout (a document word before 'on')
            ("B", "Sealer on top of grout bay 2"),                   # place only
            ("C", "Grouting of anchors"),                            # about it (-ing form)
            ("D", "Mesh screen above slab")]]                        # never 'grout'; nor 'screen' for 'screed'
        out, loc = self.svc._topic_first(recs, "grout", {})
        self.assertEqual(loc, {"B"})
        self.assertEqual([r["key"] for r in out][-1], "B")
        self.assertIsNone(__import__("re").search(self.svc._stem_rx("screed"), "mesh screen"))


class TestNoteFits(DesignCase):
    def test_the_longest_note_always_fits_after_a_full_list(self):
        from zevbot.dc import answers as A
        longest = max(len(A.age_line(h, h, lang)) for h in (30, 999, 99999) for lang in ("en", "ar"))
        self.assertLessEqual(longest + 1, D.MAX_CHARS - D.LIST_BUDGET)
        res = {"status": "multiple", "tool": "dc_lookup", "display": "x" * D.LIST_BUDGET}
        out = self.svc._finish(res, {"lang": "en", "logs_age": 30, "mail_age": 30})["display"]
        self.assertTrue(out.endswith("so the newest changes may not show yet."), out[-80:])   # never cut
        self.assertNotIn("…", out)

    def test_abbreviation_keeps_its_stop(self):
        self.assertEqual(D.clean_title("Valves, fittings etc."), "Valves, Fittings etc.")


class TestMorePagesStore(unittest.TestCase):
    def test_file_store_ttl_and_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            t = [1000.0]
            path = Path(d) / "dc_more.json"
            store = MorePages(path, 1800, lambda: t[0])
            store.put("s", {"q": "grout", "offset": 5, "lang": "ar", "kind": "approved", "negated": False})
            again = MorePages(path, 1800, lambda: t[0])                   # a new process reads the same file
            self.assertEqual(again.get("s")["offset"], 5)
            self.assertEqual(again.get("s")["kind"], "approved")
            t[0] += 1801
            self.assertIsNone(again.get("s"))                             # expired
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(again.get("s"))                             # unreadable: empty, never an error
            store.put("s", {"q": "grout", "offset": 3})
            store.drop("s")
            self.assertIsNone(store.get("s"))


class TestCleanTitle(unittest.TestCase):
    def test_cases(self):
        vocab = D.title_vocab(["Grout filling to bay 3 as marked", "Concrete mix design for dry mix"])
        self.assertEqual(D.clean_title("Inspection Request for GROUT FILLING TO BAY 3 QXS PART B AS marked area.",
                                       vocab),
                         "Inspection Request for Grout Filling to Bay 3 QXS Part B as Marked Area")
        self.assertEqual(D.clean_title("Grout 101 ( Sand Cement  Premixed )."), "Grout 101 (Sand Cement Premixed)")
        self.assertEqual(D.clean_title("HDPE Quillcell"), "HDPE Quillcell")                  # a code stays
        self.assertEqual(D.clean_title("Roof Coating - acmeseal 220 XR"), "Roof Coating - Acmeseal 220 XR")
        self.assertEqual(D.clean_title("SURFACE PREPERATION PRIOR TO WORK", None),
                         "Surface Preperation Prior to Work")                          # 5+ letters: a word
        self.assertEqual(D.clean_title("the cable in bay 1"), "The Cable in Bay 1")     # first word capitalised
        long = "Material Submittal of Valve " * 5
        self.assertEqual(D.clean_title(long), " ".join(long.split()))                   # never cut

    def test_units_sizes_and_mixed_case_stay_as_written(self):
        for raw, want in [("Pipe 50mm dia", "Pipe 50mm dia"), ("Board 20 mm thick", "Board 20 mm Thick"),
                          ("Tank 10m3", "Tank 10m3"), ("Tile 600x600 grey", "Tile 600x600 Grey"),
                          ("2nd floor slab", "2nd Floor Slab"), ("uPVC conduit", "uPVC Conduit"),
                          ("Load test 5 kN/m2", "Load Test 5 kN/m2"), ("pH test of water", "pH Test of Water"),
                          ("Fittings e.g. elbows", "Fittings e.g. Elbows"), ("thickness in mm", "Thickness in mm"),
                          ("SLAB TO BE CAST", "Slab to Be Cast"),
                          ("Valve With A Very Long Name", "Valve with a Very Long Name"),
                          ("Gate type A", "Gate Type A"), ("Zone 1 QX Part A", "Zone 1 QX Part A")]:
            self.assertEqual(D.clean_title(raw), want, raw)


class TestBackOnline(unittest.TestCase):
    def ts(self, d, h, m):
        return _dt.datetime(2026, 11, d, h, m).timestamp()

    def test_same_day_with_count(self):
        text = wd.recovered_text(self.ts(16, 0, 18), self.ts(16, 9, 13), "pc_off", 3)
        self.assertEqual(text.splitlines(), [
            "✅ *Zev Bot is back online*",
            "Offline 00:18 – 09:13 (8 h 55 min)",
            "Cause: the PC was off or asleep.",
            "At least 3 messages came in while it was offline; they are being answered now."])

    def test_over_midnight_one_message_none_unknown(self):
        text = wd.recovered_text(self.ts(15, 23, 40), self.ts(16, 0, 5), "bridge", 1)
        self.assertIn("Offline 15 Nov 23:40 – 16 Nov 00:05 (25 min)", text)
        self.assertIn("At least 1 message came in while it was offline; it is being answered now.", text)
        self.assertNotIn("came in", wd.recovered_text(self.ts(16, 1, 0), self.ts(16, 2, 0), "pilot", None))
        # read at the first healthy round, the store may not hold them all yet: never a "no messages" that may be wrong
        self.assertNotIn("came in", wd.recovered_text(self.ts(16, 1, 0), self.ts(16, 2, 0), "pilot", 0))

    def test_arabic(self):
        text = wd.recovered_text(self.ts(16, 0, 18), self.ts(16, 9, 13), "pc_off", 3, lang="ar")
        self.assertTrue(text.startswith("✅ *عاد Zev Bot للعمل*\n"), text)
        self.assertIn("(8 س 55 د)", text)
        self.assertIn("وصلت 3 رسائل على الأقل أثناء التوقف", text)
        one = wd.recovered_text(self.ts(16, 0, 18), self.ts(16, 9, 13), "pc_off", 1, lang="ar")
        self.assertIn("وصلت رسالة واحدة على الأقل", one)                         # the singular, never '1 رسائل'

    def test_owner_language_and_count_from_the_bridge_store(self):
        self.assertEqual(wd.owner_lang({"owner_jid": "1@s.whatsapp.net",
                                        "people": {"1@s.whatsapp.net": {"language": "ar"}}}), "ar")
        self.assertEqual(wd.owner_lang({"owner_jid": "1@s.whatsapp.net"}), "en")
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "messages.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TEXT, "
                        "is_from_me INTEGER, media_type TEXT, filename TEXT)")
            rows = [("a", "971500000001@s.whatsapp.net", "971500000001", "hi", "2026-11-16 03:00:00+04:00", 0),
                    ("b", "971500000001@s.whatsapp.net", "971500000001", "x", "2026-11-16 04:00:00+04:00", 0),
                    ("c", "971500000001@s.whatsapp.net", "me", "ok", "2026-11-16 04:05:00+04:00", 1),       # ours
                    ("d", "120363000000000000@g.us", "971500000001", "g", "2026-11-16 04:00:00+04:00", 0),  # group
                    ("e", "971500000009@s.whatsapp.net", "971500000009", "z", "2026-11-16 04:00:00+04:00", 0),  # not allowed
                    ("f", "971500000001@s.whatsapp.net", "971500000001", "late", "2026-11-16 12:00:00+04:00", 0)]
            con.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,'','')", rows)
            con.commit()
            con.close()
            start = _dt.datetime(2026, 11, 16, 2, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()
            end = _dt.datetime(2026, 11, 16, 9, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()
            self.assertEqual(wd.offline_count(db, start, end, ["971500000001@s.whatsapp.net"]), 2)
        self.assertIsNone(wd.offline_count(Path(tempfile.gettempdir()) / "no-such.db", 0, 1, []))


if __name__ == "__main__":
    unittest.main()
