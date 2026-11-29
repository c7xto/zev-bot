"""The Fable review of da764de (transmittal QA fixes): the tolerant parser must never pick a different file than the
one asked for, a shared lookup must say truthfully where it looked, and the smaller items. Synthetic refs only; no
network, no WhatsApp send."""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from zevbot import filereq as FR
from zevbot import transmittals as TX
from tests.zevbot import test_transmittals as T0

REF = "MAT-LAN-0042"
CS = T0.CS


def read(text: str):
    return TX.parse(text) or TX.parse_request(text, allow_noref=True) or TX.parse_topic(text)


def until(cond, timeout: float = 5.0) -> bool:
    """Wait for an event (a message sent, a thread finished) instead of sleeping a fixed time."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


class TestWordsThatSelectAreNeverIgnored(unittest.TestCase):
    """HIGH 1: a word that selects a kind or a revision, negates, names a recipient or gives an instruction is not an
    'extra word': the message is no request at all (so it cannot send a different file)."""

    EN = ("without comments", "uncommented", "blank", "except commented", "previous", "older", "old one", "first revision",
          "earlier version", "previous revision", "send ahmed the", "by email", "via email", "in the group", "to the client",
          "delete it after", "stop", "nothing", "who signed", "no comments", "minus drawings", "before comments",
          "superseded version", "for ahmed", "later", "kestrel version", "unstamped", "ahmed wrote", "give ahmed access",
          "again failed last time", "cancelled", "replaced", "drawings only", "from archive", "for the reply")
    AR = ("المراجعة الاولى", "السابقة", "القديمة", "بدون تعليقات", "ولا ترسل الكامل", "الى احمد", "للاستشاري", "في القروب",
          "لا ترسل", "ممنوع", "قبل التعليق", "بدل MAT-LAN-0043", "مو المعلق", "بكره مو")

    def test_english_selectors_negations_recipients_and_instructions(self):
        for w in self.EN:
            for text in (f"send cover page {REF} {w}", f"send me the commented copy of {REF} {w}",
                         f"I need the full submittal of {REF} {w}"):
                if w == "send ahmed the":
                    text = f"send ahmed the cover page {REF}"
                self.assertIsNone(read(text), text)

    def test_arabic_selectors_negations_recipients_and_instructions(self):
        for w in self.AR:
            for text in (f"ابي صفحة الغلاف {REF} {w}", f"ارسل الغلاف {REF} {w}"):
                self.assertIsNone(read(text), text)
        self.assertIsNone(read(f"لا ترسل صفحة الغلاف {REF}"))
        self.assertIsNone(read(f"ارسل لاحمد صفحة الغلاف {REF}"))

    def test_a_negation_word_is_never_a_filler(self):
        for text in (f"want no cover page {REF}", f"send cover page {REF} no", "no cover page " + REF):
            self.assertIsNone(read(text), text)
        self.assertEqual(TX.parse(f"cover page {REF} rev no. 1").rev, 1)         # "no." before a number stays a filler

    def test_no_meaning_number_before_a_reference_is_still_a_request(self):
        for text in ("send transmittal no MAT-LAN-0042", "send cover page no. MAT-LAN-0042",
                     "cover page of submittal no MAT-LAN-0042", "transmittal no. MAT-LAN-0042 rev 1",
                     "cover page MAT-LAN-0042 rev no 2"):
            self.assertIsNotNone(read(text), text)
        self.assertEqual(TX.parse("transmittal no. MAT-LAN-0042 rev 1").rev, 1)
        for text in ("send no cover page MAT-LAN-0042", "send cover page MAT-LAN-0042 with no comments",
                     "want no full submittal MAT-LAN-0042"):
            self.assertIsNone(read(text), text)

    def test_a_second_reference_beside_the_one_asked_is_never_dropped(self):
        for text in (f"send cover page {REF} WIR-LAN-0016", f"cover page WIR-LAN-0016 {REF}"):
            self.assertIsNone(read(text), text)

    def test_extra_harmless_words_are_still_read_but_flagged_loose(self):
        a = TX.parse(f"send me the commented copy of {REF} for the meeting")
        self.assertTrue(a.loose)
        self.assertFalse(TX.parse(f"pls send cover page of {REF} asap").loose)    # known politeness: nothing ignored
        self.assertFalse(TX.parse(f"send me the commented copy of {REF}").loose)
        self.assertTrue(TX.parse_request(f"send the comment sheet of {REF} for the meeting").loose)


class TestArabiziReview(unittest.TestCase):
    """MEDIUM / LOW: Arabizi verbs count only as the first word; statements are judged on the text as typed; a
    particle between a type and a number is a discipline, not a particle."""

    STATEMENTS = ("Abi sent cover page MAT-LAN-0042", "Abi has the cover page MAT-LAN-0042",
                  "abi said the cover page of MAT-LAN-0042 is wrong", "Kamil will send the full submittal MAT-LAN-0042",
                  "thanks abi, cover page MAT-LAN-0042 received", "Abi asked about the transmittal for quillcell",
                  "Abi Ahmed needs cover page MAT-LAN-0042", "abi mentioned the cover page of MAT-LAN-0042",
                  "Safha from Ahmed cover page MAT-LAN-0042", "al cover page", "the cover page li MAT-LAN-0042")

    def test_statements_and_reports_are_not_requests(self):
        for text in self.STATEMENTS:
            self.assertIsNone(read(text), text)

    def test_a_verb_is_the_first_word_only(self):
        self.assertEqual(TX.arabizi("abi cover page MAT-LAN-0042"), "need cover page MAT-LAN-0042")
        self.assertEqual(TX.arabizi("min fadlak ab3at el ghilaf MAT-LAN-0042"), "please send cover MAT-LAN-0042")
        self.assertEqual(TX.arabizi("Ahmed abi cover page"), "Ahmed abi cover page")      # not first: left as typed
        self.assertIsNotNone(read(f"law sama7t cover page {REF}"))
        self.assertIsNotNone(read(f"arsel cover page {REF}"))

    def test_a_recipient_in_arabizi_is_a_recipient(self):
        for text in ("arsel cover page MAT-LAN-0042 li ahmed", "ab3at cover MAT-LAN-0042 ila ahmed"):
            self.assertIsNone(read(text), text)
        self.assertIsNotNone(read(f"ab3at li el ghilaf {REF}"))

    def test_a_particle_between_a_type_and_a_number_is_a_discipline(self):
        for text in ("abi cover page MAT EL 42", "abi cover page SD MEN 12", "abi cover page MAT LI 42",
                     "ab3at cover page MS EL 3 rev 1", "abi cover page MAT HAT 4"):
            self.assertEqual(TX.arabizi(text).split("page", 1)[1].strip().lower(), text.split("page", 1)[1].strip().lower(),
                             text)
        self.assertEqual(TX.parse_request("abi cover page MAT EL 42").spec, ("MAT", "EL", 42))

    def test_a_particle_alone_is_no_topic(self):
        self.assertIsNone(TX.parse_topic("al cover page"))


class TestReviewPilot(T0.TestPilot):
    """HIGH 1 (a) and HIGH 2 and the LOW items on the suite's synthetic pilot."""

    def make(self, tx=None):
        super().make(tx)
        self.p.od_progress_s = 3.0

    @staticmethod
    def _media(out):
        return [o for o in out if (o["payload"] or {}).get("media_path")]

    @staticmethod
    def _texts(out):
        return [o["payload"]["message"] for o in out if not (o["payload"] or {}).get("media_path")]

    # ---- HIGH 1 (a)
    def test_a_request_with_an_ignored_word_is_confirmed_before_it_is_served(self):
        self.topic_rows_db()                                             # the bridge's message store (a yes finds the card)
        out = self.ask("send me the commented copy of MAT-LAN-0016 for the meeting")
        self.assertEqual(self._media(out), [])
        card = self._texts(out)
        self.assertEqual(len(card), 1, card)
        lines = card[0].splitlines()
        self.assertEqual(lines[0].split(" ", 1)[1], "*Send this?*")
        self.assertTrue(any("*Kind:*" in ln and "ommented" in ln for ln in lines), lines)
        self.assertTrue(any("*Ref:*" in ln and "MAT-LAN-NGB-KES-0016" in ln for ln in lines), lines)
        self.assertEqual(self.model.calls, [])
        self.bot_said(card[0], ts_back=2)                                # the bridge stores what we sent
        again = self.ask("yes")                                          # the yes serves exactly what the card said
        self.assertEqual(len(self._media(again)), 1, again)
        self.assertIn("Commented", str(self._media(again)[0]["payload"]["media_path"]))
        self.assertEqual(self._media(self.ask("yes")), [])               # used once

    def test_a_clean_request_is_still_served_directly(self):
        out = self.ask("pls send the commented copy of MAT-LAN-0016 asap")
        self.assertEqual(len(self._media(out)), 1, out)
        self.assertEqual(self._texts(out), [])

    def test_a_selector_word_gets_no_proposal_either(self):
        for text in ("send cover page of MAT-LAN-0016 without comments", "send the older cover page MAT-LAN-0016",
                     "ارسل الغلاف MAT-LAN-0016 المراجعة الاولى", "send ahmed the cover page of MAT-LAN-0016"):
            self.model.calls.clear()
            out = self.ask(text)
            self.assertEqual([o for o in out if o["payload"]["message"] != "Model answer."], [], text)
            self.assertEqual(self.model.calls, [text])                  # the chat answers it: no file, no card

    def test_a_loose_read_that_becomes_a_candidate_list_still_confirms_after_the_pick(self):
        rows = list(T0.ROWS) + [("HVP-PLAZA-MAT-STR-NGB-KES-0016", "MAT-STR-0016", "MAT", "STR", "Rebar couplers", 0,
                                 "2026-10-02", "", "UR")]
        self.index = T0.make_index(self.tmp / "two.sqlite", rows)
        self.make()
        self.topic_rows_db()
        listing = self._texts(self.ask("send MAT 16 fresh cover unmarked"))
        self.assertEqual(len(listing), 1, listing)
        self.assertIn("*MAT-LAN-0016*", listing[0])
        self.assertIn("*MAT-STR-0016*", listing[0])
        out = self.ask("1")                                              # a pick of a loose read: confirm, never serve
        self.assertEqual(self._media(out), [])
        card = self._texts(out)
        self.assertEqual(len(card), 1, card)
        self.assertEqual(card[0].splitlines()[0].split(" ", 1)[1], "*Send this?*")
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self._media(self.ask("1")), [])                # the pick is used up

    # ---- HIGH 2
    def _lookup(self, texts, langs=None, roots=None, fetcher=None):
        root = roots if roots is not None else self.server_tree()
        self.od_setup({"server_roots": [str(root)], "gmail_fetch": True})
        self.p.od_progress_s = 3.0
        self.calls = []
        self.p.tx_fetcher = fetcher or self.fake_mail(with_pdf=False, calls=self.calls)
        gate = threading.Event()
        real = TX.find_on_server

        def slow_find(*a, **k):
            gate.wait(10)
            return real(*a, **k)
        n = len(self.dry())
        with mock.patch.object(TX, "find_on_server", slow_find):
            for t in texts:
                self.ask(t)
            gate.set()
            self.p.wait_on_demand()
        return self.dry()[n:]

    def test_a_follower_that_needs_gmail_searches_it_and_only_then_says_it_did(self):
        """Fresh then full of one reference: the share holds the fresh cover (the leader never asks Gmail); the follower's
        full submittal is still missing, so it runs its own Gmail search and the card's 'Checked: Gmail' is true."""
        out = self._lookup(["fresh cover page of MAT-LAN-0050", "full submittal of MAT-LAN-0050"])
        self.assertEqual(len(self._media(out)), 1)
        card = [m for m in self._texts(out) if "Full submittal not found" in m][0]
        self.assertIn("• *Checked:* Gmail", card.splitlines())
        self.assertEqual(self.calls, [(self.FULL50, "MAT-LAN-0050", 0)])

    def test_gmail_is_not_claimed_when_it_was_not_searched(self):
        """Gmail is off for this request: no 'Checked: Gmail' row, and no Gmail call."""
        root = self.server_tree()
        self.od_setup({"server_roots": [str(root)]})
        self.p.od_progress_s = 3.0
        out = self.ask_od("full submittal of MAT-LAN-0050")
        card = self._texts(out)[0]
        self.assertNotIn("Gmail", card)

    def test_the_lookup_flags_are_rendered_in_each_askers_language(self):
        empty = Path(tempfile.mkdtemp(prefix="zevbot-share-"))
        self.addCleanup(shutil.rmtree, empty, True)
        out = self._lookup(["صفحة الغلاف الجديدة MAT-LAN-0050", "full submittal of MAT-LAN-0050"], roots=empty)
        cards = self._texts(out)
        ar = [m for m in cards if any("؀" <= ch <= "ۿ" for ch in m)]
        en = [m for m in cards if not any("؀" <= ch <= "ۿ" for ch in m)]
        self.assertTrue(ar and en, cards)
        self.assertIn("no folder for this reference", en[0])
        self.assertIn("لا يوجد مجلد لهذا المرجع", ar[0])

    # ---- MEDIUM: a failed lookup is a failure, never "not found, checked ..."
    def test_a_lookup_that_breaks_is_answered_with_the_could_not_send_card(self):
        root = self.server_tree()
        gate = threading.Event()
        self.od_setup({"server_roots": [str(root)], "gmail_fetch": True})
        self.p.od_progress_s = 3.0
        logs = []
        self.p.log = logs.append
        real = TX.find_on_server

        def slow(*a, **k):
            gate.wait(10)
            return real(*a, **k)
        with mock.patch.object(TX, "find_on_server", slow), \
                mock.patch.object(self.p, "_tx_where_server", side_effect=RuntimeError("boom with a path C:\\secret")):
            n = len(self.dry())
            self.ask("fresh cover page of MAT-LAN-0050")
            self.ask("full submittal of MAT-LAN-0050")
            gate.set()
            self.p.wait_on_demand()
        texts = self._texts(self.dry()[n:])
        self.assertEqual(len(texts), 2, texts)                           # the leader and the follower, once each
        for m in texts:
            self.assertEqual(m.splitlines()[0].split(" ", 1)[1], "*Could not send*", m)
            self.assertNotIn("Checked", m)
        self.assertTrue(any("lookup error RuntimeError" in x for x in logs))
        self.assertFalse(any("secret" in x for x in logs))                # the type name only

    # ---- LOW
    def test_other_text_ends_the_plain_number_window_even_when_the_handler_returns_early(self):
        self.topic_rows()
        self.ask("fresh cover page of quillcell")                          # a numbered list, live
        with mock.patch.object(self.p, "_tx_cache", return_value=None):
            self.ask("what is the weather")                              # an early return of the transmittal handler
        self.model.calls.clear()
        out = self.ask("1")
        self.assertEqual(self._media(out), [])
        self.assertEqual(self.model.calls, ["1"])

    def test_a_swipe_reply_more_respects_more_closed(self):
        rows = [(f"HVP-PLAZA-MAT-LAN-NGB-KES-{k:04d}", f"MAT-LAN-{k:04d}", "MAT", "LAN", "Quillcell " + T0.LONG_TITLE, 0,
                 "2026-10-01", "", "UR") for k in range(100, 112)]
        self.index = T0.make_index(self.tmp / "many.sqlite", rows)
        self.make()
        self.topic_rows_db()
        first = self._texts(self.ask("fresh cover page of quillcell"))[0]
        mid = self.bot_said(first)
        page2 = self.ask_quoting("MORE", mid)                            # a swipe-reply to the list: its next page
        self.assertEqual(len(self._texts(page2)), 1)
        self.model.calls.clear()
        again = self.ask_quoting("MORE", mid)                            # that list has been continued already
        self.assertEqual([o for o in again if o["payload"]["message"] != "Model answer."], [])
        self.assertEqual(self.model.calls, ["MORE"])
        self.p.clock = lambda: time.time() + 3 * 86400                   # and a list older than 24 hours is gone


class TestStateWriteRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-state-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_permission_error_is_retried_then_written(self):
        real = FR.os.replace
        calls = []

        def flaky(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("held")
            return real(src, dst)
        with mock.patch.object(FR.os, "replace", flaky), mock.patch.object(FR.time, "sleep"):
            self.assertTrue(FR.write_state(self.tmp / "s.json", "{}"))
        self.assertEqual(len(calls), 3)
        self.assertEqual((self.tmp / "s.json").read_text(), "{}")

    def test_a_permission_error_that_stays_is_logged_once(self):
        logs = []
        with mock.patch.object(FR.os, "replace", side_effect=PermissionError("held")), mock.patch.object(FR.time, "sleep"):
            self.assertFalse(FR.write_state(self.tmp / "s.json", "{}", logs.append))
        self.assertEqual(len(logs), 1)
        self.assertIn("PermissionError", logs[0])
        self.assertEqual([p.name for p in self.tmp.iterdir()], [])


for _name in [n for n in dir(T0.TestPilot) if n.startswith("test")]:       # keep the fixtures, drop the inherited tests
    if _name not in TestReviewPilot.__dict__:
        setattr(TestReviewPilot, _name, None)


if __name__ == "__main__":
    unittest.main()
