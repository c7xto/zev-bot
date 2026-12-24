"""19 Nov: one generic ask for a submittal ("send me the submittal X") sends every copy that exists in one go, each with
one short caption; a returned package that went out is never followed by a "Comment sheet not found" card.

Nothing real: the suite's synthetic MAT-LAN-0016 (rev 0 and rev 1 returned, commented cover cached), a fake Gmail
fetcher, a dry outbox. No WhatsApp send, no network, no `claude -p`."""
from __future__ import annotations

import unittest
from unittest import mock

from zevbot import filereq as FR
from zevbot import housestyle as HS
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0

CS = T0.CS
REF, FULLKEY = ("MAT", "LAN", 16), "HVP-PLAZA-MAT-LAN-NGB-KES-0016"


class TestAllCopies(T0.TestPilot):
    def make(self, tx=None):
        super().make(tx)
        self.p.od_progress_s = 3.0                                     # the real default: a quick lookup sends no card

    def put(self, rev, kind, src, pages=0):
        pdf = T0.make_form(self.tmp / f"x{rev}{kind}.pdf", FULLKEY, rev, src, extra_pages=pages)
        self.cache.put(REF, rev, kind, pdf.read_bytes(), 1 + pages, TX.RANK_LOCAL, str(pdf), pdf.stat().st_mtime)

    def put_full(self, rev=1, returned=True, fresh=True):
        if returned:
            self.put(rev, TX.FULL_RETURNED, "commented", pages=2)
        if fresh:
            self.put(rev, TX.FULL, "signed", pages=2)

    @staticmethod
    def media(out):
        return [o["payload"] for o in out if (o["payload"] or {}).get("media_path")]

    @staticmethod
    def texts(out):
        return [o["payload"]["message"] for o in out if not (o["payload"] or {}).get("media_path")]

    @staticmethod
    def caps(out):
        return [(o["payload"].get("caption") or o["payload"].get("message") or "") for o in out
                if (o["payload"] or {}).get("media_path")]

    # ---- parsing
    def test_a_generic_submittal_ask_is_the_all_kind_and_specific_asks_keep_theirs(self):
        def kind(text):
            a = TX.parse(text) or TX.parse_request(text, allow_noref=True)
            return a.kind if a else None
        for text in ("send me the submittal MAT-LAN-0016", "submittal for MAT-LAN-0016",
                     "give me the submittal of MAT-LAN-0016 rev 1", "send me all copies of MAT-LAN-0016"):
            self.assertEqual(kind(text), TX.ALL, text)
        self.assertEqual(kind("commented copy of MAT-LAN-0016"), CS.COMMENTED)
        self.assertEqual(kind("fresh copy of MAT-LAN-0016"), "fresh")
        self.assertEqual(kind("cover page of MAT-LAN-0016"), "")
        self.assertEqual(kind("full submittal of MAT-LAN-0016"), TX.FULL)
        for text in ("submittal MAT-LAN-0016", "when was the submittal MAT-LAN-0016 approved"):
            self.assertIsNone(kind(text), text)                        # a status question or a statement is not an ask

    # ---- the feature
    def test_a_generic_ask_sends_every_copy_in_one_go_with_one_short_caption_each(self):
        self.put_full()
        out = self.ask("send me the submittal MAT-LAN-0016 rev 1")
        self.assertEqual(len(self.media(out)), 3, out)                 # commented cover, returned package, fresh package
        self.assertEqual(self.texts(out), [])                          # no separate card
        caps = self.caps(out)
        heads = [c.splitlines()[0] for c in caps]
        self.assertEqual([h.split("*")[1] for h in heads],
                         ["Commented cover sheet", "Full submittal (as returned, with comments)",
                          "Full submittal (as submitted)"])
        for c in caps:
            self.assertEqual(HS.problems(c), [], c)
            self.assertIn("0016 Rev 1", c)                     # the kind and ref / rev in each
        self.assertIn("*Title:*", caps[0])                             # the one summary (title, status) rides the first
        self.assertTrue(all("*Title:*" not in c and "*Status:*" not in c for c in caps[1:]), caps)
        self.assertTrue(all("Not found" not in c for c in caps), caps)

    def test_a_generic_ask_names_a_missing_copy_in_one_row_not_a_card(self):
        out = self.ask("send me the submittal MAT-LAN-0016 rev 1")     # cached: commented + fresh covers, no packages
        self.assertEqual(len(self.media(out)), 2, out)                 # the commented cover, one fresh cover
        self.assertEqual(self.texts(out), [])
        caps = self.caps(out)
        self.assertTrue(caps[-1].startswith("🖋"), caps)         # a fresh cover stands in, and says what it is
        self.assertIn("*Not found:* Complete fresh copy (fresh cover sent)", caps[-1])   # ... the gap stays visible
        self.assertNotIn("Not found", caps[0])
        self.assertEqual([c for c in caps if HS.problems(c)], [])

    def test_a_generic_ask_never_sends_a_kind_that_does_not_exist(self):
        out = self.ask("send me the submittal MAT-LAN-0016 rev 0")     # rev 0: a commented cover only
        self.assertEqual(len(self.media(out)), 1)
        self.assertIn("*Not found:* Complete fresh copy", self.caps(out)[0])

    def test_specific_asks_get_only_what_was_asked(self):
        self.put_full()
        for text, n in (("commented copy of MAT-LAN-0016 rev 1", 1), ("cover page of MAT-LAN-0016 rev 1", 1),
                        ("fresh copy of MAT-LAN-0016 rev 1", 2)):
            out = self.ask(text)
            self.assertEqual((text, len(self.media(out)), self.texts(out)), (text, n, []))
            self.assertTrue(all("Not found" not in c for c in self.caps(out)), text)
        out = self.ask("full submittal of MAT-LAN-0016 rev 1")
        self.assertEqual(len(self.media(out)), 1)                      # the returned package, as before

    # ---- the bug
    def _od(self, text, fetch=None):
        self.od_setup({"gmail_fetch": True})
        self.put_full(fresh=False)
        self.p.tx_fetcher = fetch or self.fake_mail(raises=RuntimeError("logged out"))
        return self.ask_od(text)

    def _one_message_with_the_package(self, text, row="Not separated, see the returned package"):
        out = self._od(text)
        self.assertEqual(len(self.media(out)), 1, (text, out))
        self.assertEqual(self.texts(out), [], text)                    # no "Fetching", no "not found": one message
        cap = self.caps(out)[0]
        self.assertIn("Full submittal (as returned, with comments)", cap)
        self.assertIn(f"*Comment sheet:* {row}", cap)
        self.assertEqual(HS.problems(cap), [], cap)

    def test_a_package_with_no_separated_sheet_says_so_and_queues_one_silent_lookup(self):
        self._one_message_with_the_package("full copy with comment sheet of MAT-LAN-0016 rev 1")
        self.assertIn(("MAT-LAN-0016", 1), [(q.get("ref"), q.get("rev")) for q in TX.read_queue(self.cache.root)])

    def test_a_comment_sheet_ask_answered_by_the_returned_package_is_one_message(self):
        self._one_message_with_the_package("send me the comment sheet of MAT-LAN-0016 rev 1")

    def test_inside_the_package_is_claimed_only_when_the_scanner_found_the_sheet_there(self):
        self.od_setup({"gmail_fetch": True})
        self.put_full(fresh=False)
        pdf = T0.make_form(self.tmp / "sheet.pdf", FULLKEY, 1, "commented")
        self.cache.put_comment(REF, 1, pdf.read_bytes(), 1, TX.RANK_LOCAL, str(pdf), pdf.stat().st_mtime, basis="in_full", part="pages")
        self.p.tx_fetcher = self.fake_mail(raises=RuntimeError("logged out"))
        out = self.ask_od("full copy with comment sheet of MAT-LAN-0016 rev 1")
        self.assertEqual((len(self.media(out)), self.texts(out)), (1, []))
        self.assertIn("*Comment sheet:* Inside the full returned package", self.caps(out)[0])

    # ---- the first / last file that really goes out carries the summary / the missing row
    def _refusing(self, *kinds):
        real, bad = FR.guard, {self.cache.sheets(REF)[1][k]["path"] for k in kinds}

        def guard(path, *a, **k):
            r = real(path, *a, **k)
            return (False, "too_large", r[2]) if path in bad else r
        return mock.patch.object(FR, "guard", guard)

    def _three(self):                                   # commented cover, returned package, a fresh cover (no complete copy)
        self.put_full(fresh=False)

    def test_the_missing_row_rides_the_last_file_that_really_goes_out(self):
        self._three()
        with self._refusing(CS.FRESH_SIGNED):              # the last of the three fails the size guard
            out = self.ask("send me the submittal MAT-LAN-0016 rev 1")
        caps = self.caps(out)
        self.assertEqual(len(caps), 2, out)
        self.assertIn("*Not found:* Complete fresh copy", caps[-1])
        self.assertNotIn("(fresh cover sent)", caps[-1])    # the fresh cover did not go
        self.assertNotIn("Not found", caps[0])

    def test_the_first_file_that_really_goes_out_carries_the_summary(self):
        self._three()
        with self._refusing(CS.COMMENTED):                 # the first of the three is refused
            out = self.ask("send me the submittal MAT-LAN-0016 rev 1")
        caps = self.caps(out)
        self.assertEqual(len(caps), 2, out)
        self.assertIn("*Title:*", caps[0])
        self.assertIn("*Status:*", caps[0])
        self.assertNotIn("*Title:*", caps[1])

    def test_when_no_file_can_carry_the_missing_row_it_goes_once_alone(self):
        self._three()
        with self._refusing(CS.COMMENTED, TX.FULL_RETURNED, CS.FRESH_SIGNED):
            out = self.ask("send me the submittal MAT-LAN-0016 rev 1")
        self.assertEqual(self.caps(out), [])
        rows = [m for m in self.texts(out) if "*Not found:* Complete fresh copy" in m]
        self.assertEqual(len(rows), 1, self.texts(out))
        self.assertEqual(HS.problems(rows[0]), [], rows[0])

    # ---- a swipe-reply to one caption keeps that caption's own kind (QA-18)
    def test_each_caption_remembers_its_own_kind(self):
        self.put_full()
        out = self.ask("send me the submittal MAT-LAN-0016 rev 1")
        hkey = self.p.state.hid(T0.OWNER)
        kinds = [self.p.card_kinds.find(hkey, c)["kind"] for c in self.caps(out)]
        self.assertEqual(kinds, [CS.COMMENTED, TX.FULL, TX.FULL])
        self.assertNotIn(TX.ALL, kinds)

    # ---- parsing: Arabic, no reference (a swipe-reply), a later time
    def test_an_arabic_generic_ask_and_the_no_reference_and_later_forms(self):
        def get(text, noref=False):
            return TX.parse(text) or TX.parse_request(text, allow_noref=noref)
        for text in ("ارسل التقديم MAT-LAN-0016", "ابي التقديم MAT-LAN-0016 مراجعة 1"):
            self.assertEqual(get(text).kind, TX.ALL, text)
        self.assertEqual(get("ارسل التقديم الكامل MAT-LAN-0016").kind, TX.FULL)      # the full copy keeps its own kind
        self.assertIsNone(get("ارسل التقديم MAT-LAN-0016 بكرا بعد الاجتماع"))
        got = get("send me the submittal", noref=True)
        self.assertEqual((got.kind, got.spec), (TX.ALL, None))
        for text in ("send me the submittal MAT-LAN-0016 tomorrow", "send me the submittal MAT-LAN-0016 next week",
                     "send me the submittal list", "send me the submittal MAT-LAN-0016 and the drawings"):
            self.assertIsNone(get(text, True), text)

    def test_a_swipe_reply_send_me_the_submittal_takes_the_reference_from_the_quoted_card(self):
        self.topic_rows_db()
        first = self.ask("commented copy of MAT-LAN-0016 rev 1")
        mid = self.bot_said(self.caps(first)[0])
        out = self.ask_quoting("send me the submittal", mid)
        self.assertGreaterEqual(len(self.media(out)), 2, out)
        self.assertTrue(all("0016 Rev 1" in c for c in self.caps(out)), self.caps(out))

    def test_the_cover_only_case_keeps_its_honest_card(self):
        self.od_setup({"gmail_fetch": True})
        self.p.tx_fetcher = self.fake_mail(with_pdf=False)
        out = self.ask_od("commented copy with comment sheet of MAT-LAN-0016 rev 1")
        self.assertEqual(len(self.media(out)), 1)
        self.assertEqual(self.texts(out), [])                           # one message: the cover; its caption says the rest
        self.assertIn("• *Comment sheet:* Not in yet (checked Gmail)", self.caps(out)[0].splitlines())


for _name in [n for n in dir(T0.TestPilot) if n.startswith("test")]:       # keep the fixtures, drop the inherited tests
    if _name not in TestAllCopies.__dict__:
        setattr(TestAllCopies, _name, None)

if __name__ == "__main__":
    unittest.main()
