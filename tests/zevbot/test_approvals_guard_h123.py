"""Audit H1-H3: chat starting with 'No' never rejects; a yes goes to the card it belongs to; only a typed message
approves. Synthetic data only."""
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from zevbot import quotes as QU
from zevbot import router as RT
from zevbot.pilot import Pilot
from zevbot.approvals import engine as E
from tests.zevbot.test_approvals_sim import Base
from tests.zevbot.flow_support import FlowCase
from tests.fixtures.approvals_synthetic import CM, REQ2, at

CHAT_NOS = ["No thanks", "no need", "No worries", "No, show me the RFI list", "no need, I have 2 trucks", "لا شكرا"]


class Guard(Base):
    def say(self, jid, text, m, **kw):
        n = next(self._ids)
        return self.e.handle(jid, text, f"g{n}", at(m), now=at(m), **kw)

    def at_cm(self, m=0):
        n, _ = self.new(m)
        self.send(REQ2, "yes", m + 1)
        return n

    def test_chat_no_never_rejects_or_cancels(self):
        n = self.at_cm()
        d, _ = self.new(2)
        for i, t in enumerate(CHAT_NOS):
            self.say(CM, t, 3 + i)
            c, a = self.say(REQ2, t, 3 + i)
            self.assertEqual((c, a), (False, []), t)
            self.assertIsNone(RT.approval_command(t), t)
        self.assertEqual((self.state(n), self.state(d)), (E.AWAIT_CM, E.AWAIT_PROCEED))
        self.assertIsNone(self.rec(n)["awaiting_reason"])

    def test_bare_no_asks_and_does_nothing(self):
        n = self.at_cm()
        c, a = self.say(CM, "no", 3)
        self.assertTrue(c)
        self.assertEqual(len(a), 1)
        self.assertIn(f"NO {n}", a[0]["text"])
        self.assertIsNone(self.rec(n)["awaiting_reason"])
        self.say(CM, "the plate is wrong", 4)
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_reject_word_without_a_number_asks(self):
        n = self.at_cm()
        c, a = self.say(CM, "REJECT wrong truck", 3)
        self.assertEqual((c, len(a), self.state(n)), (True, 1, E.AWAIT_CM))
        self.assertIn(f"NO {n}", a[0]["text"])

    def test_number_or_swipe_rejects(self):
        n = self.at_cm()
        self.say(CM, f"no {n}", 3)
        self.assertEqual(self.rec(n)["awaiting_reason"], "cm")
        self.say(CM, "wrong plate", 4)
        self.assertEqual(self.state(n), E.REJECTED)
        n2 = self.at_cm(5)
        self.say(CM, "no wrong driver", 7, quoted=f"📄 Pass: *GP-{n2}*")
        self.assertEqual(self.state(n2), E.REJECTED)
        n3 = self.at_cm(8)
        self.say(CM, "No thanks", 10, quoted=f"📄 Pass: *GP-{n3}*")
        self.assertEqual(self.state(n3), E.AWAIT_CM)

    def test_why_window_is_short_and_skips_other_things(self):
        n = self.at_cm()
        self.say(CM, f"no {n}", 3)
        for t in ("where is the truck?", "show me the RFI list", "thanks"):
            self.say(CM, t, 4)
            self.assertEqual(self.state(n), E.AWAIT_CM, t)
        self.say(CM, "wrong plate", 9)                      # 6 minutes later: not the reason
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_yes_goes_to_the_swiped_card(self):
        n1, n2 = self.at_cm(), self.at_cm()
        self.say(CM, "ok", 5, quoted=f"📄 Pass: *GP-{n2}*")
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_RE))

    def test_yes_with_two_cards_asks_once(self):
        n1, n2 = self.at_cm(), self.at_cm()
        c, a = self.say(CM, "yes", 5)
        self.assertEqual((c, len(a)), (True, 1))
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))

    def test_yes_swiped_on_another_message_signs_nothing(self):
        n = self.at_cm()
        self.say(CM, "yes", 5, quoted="")
        self.say(CM, "ok", 6, quoted="Send this? SD-LAN-0043 Rev 1")
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_caption_forwarded_or_unknown_never_approves(self):
        n = self.at_cm()
        for source in ("caption", "forwarded", "unknown"):
            for t in ("Approved", f"no {n}", f"ok {n}"):
                c, a = self.say(CM, t, 5, source=source)
                self.assertEqual(self.state(n), E.AWAIT_CM, (source, t))
                self.assertLessEqual(len(a), 1)
        self.say(CM, "Approved", 6)
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_forwarded_state_from_the_bridge(self):
        db = self.env.tmp / "m.db"
        self.assertEqual(QU.maybe_forwarded(db, CM, "x"), "typed")             # no bridge database at all
        con = sqlite3.connect(db)
        con.execute("create table messages (id text, chat_jid text, is_from_me int, raw_proto blob, "
                    "reply_to_message_id text)")
        fwd = bytes([0x32, 6, 0x8A, 0x01, 3, 0xB0, 0x01, 1])                   # extendedText.contextInfo.isForwarded
        con.execute("insert into messages values ('f', ?, 0, ?, 'Q')", (CM, fwd))
        con.commit()
        con.close()
        self.assertEqual(QU.maybe_forwarded(db, CM, "f"), "forwarded")
        self.assertEqual(QU.maybe_forwarded(db, CM, "missing"), "unknown")
        self.assertTrue(QU.has_quote(db, CM, "f"))


class FileYes(unittest.TestCase):
    def test_a_plain_yes_to_a_file_proposal_stays_away_from_the_approvals_engine(self):
        """The branch for it could never run: every OK word is also an approval command."""
        d = SimpleNamespace(role="admin", text="yes", sender_jid="x", message_id="m")
        me = mock.Mock(**{"_tx_cache.return_value": object(), "_gatepass_role.return_value": False,
                          "_confirmed.return_value": object(), "_quote_of.return_value": None})
        self.assertTrue(Pilot._file_request_at_intake(me, d, "text", "YES"))
        d.text = "ok 4"                                         # a numbered OK is always the pass
        self.assertFalse(Pilot._file_request_at_intake(me, d, "text", "YES"))


class CaptionAtThePilot(FlowCase):
    def test_a_document_captioned_approved_signs_nothing(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        self.pdf(b"%PDF-1.4 synthetic", caption="Approved")
        self.assertEqual(self.rec(4)["state"], "AWAIT_CM")


if __name__ == "__main__":
    unittest.main()
