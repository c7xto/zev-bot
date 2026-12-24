"""The review of the H1-H3 fix (items 1-9), every input through the real Pilot. Synthetic passes and people."""
from __future__ import annotations

import sqlite3
import unittest

from zevbot import agent_actions as AA
from zevbot.approvals import engine as E
from zevbot.pilot import Pilot
from tests.zevbot.flow_support import CM, OWNER, RE, FlowCase
from tests.zevbot.test_jobs_inbox import db_ts
from tests.zevbot.test_media_ingest import event

TYPED = b"\x0a\x02ok"                                  # a plain conversation: not forwarded
FORWARDED = bytes([0x32, 6, 0x8A, 0x01, 3, 0xB0, 0x01, 1])
CARD = "📄 Pass: TEST-4"


class Base(FlowCase):
    def setUp(self):
        super().setUp()
        self.mdb = self.tmp / "review_messages.db"
        con = sqlite3.connect(self.mdb)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, raw_proto BLOB)")
        con.commit()
        con.close()
        self.p.close()
        self.p = Pilot(self.cfg, self.state, self.outbox(self.cfg), self.model, clock=self.clock, stop_file=self.stop_file,
                       log=lambda m: None, jobs=self.jobstore("review.db"), messages_db=self.mdb, llm=self.llm,
                       gatepass_service=self.svc)
        self.addCleanup(self.p.close)
        self._m = 0

    def row(self, mid, who, text, from_me=False, reply_to=None, raw=TYPED):
        con = sqlite3.connect(self.mdb)
        con.execute("INSERT INTO messages VALUES (?,?,'x',?,?,?,'','',?,?)",
                    (mid, who, text, db_ts(self.clock.t - 1), int(from_me), reply_to, raw))
        con.commit()
        con.close()

    def tell(self, text, who=OWNER, swipe=None, raw=TYPED):
        """A typed message (swipe: the text of the card of ours it replies to). -> what the sender got back."""
        self._m += 1
        mid, qid = f"R{self._m}", None
        self.clock.t += 5
        if swipe is not None:
            qid = f"Q{self._m}"
            self.row(qid, who, swipe, from_me=True)
        self.row(mid, who, text, reply_to=qid, raw=raw)
        mark = self.mark()
        self.say(text, who=who, mid=mid, step=0)
        self.settle()
        return self.texts(who, mark)

    def draft(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.assertEqual(self.state_of(), E.AWAIT_PROCEED)

    def at_cm(self):
        self.draft()
        self.tell("YES")
        self.assertEqual(self.state_of(), E.AWAIT_CM)

    def state_of(self, n=4):
        return self.rec(n)["state"]

    def fresh(self):
        self.tearDown(), self.doCleanups(), self.setUp()

    def assertHowNo(self, got, msg=""):
        self.assertEqual(len(got), 1, (msg, got))
        self.assertIn("NO 4", got[0], msg)


class Admin(Base):
    """Test mode: the owner is requester, CM, RE and an admin."""

    def test_1_praise_thanks_questions_never_reject(self):
        self.at_cm()
        for t in ("No, GP-4 is fine", "No issue with GP-4, sign it", "no need to change GP-4, it is fine",
                  "no worries, GP-4 looks good", "no thanks, send me GP-4", "no 4?"):
            self.tell(t)
            self.assertEqual(self.state_of(), E.AWAIT_CM, t)
            self.assertIsNone(self.rec(4)["awaiting_reason"], t)

    def test_2_swiped_rejections_work_whatever_the_first_word(self):
        for t in ("REJECT need new licence", "REJECT, issue with the truck plate", "no, please change the driver"):
            with self.subTest(t=t):
                self.fresh()
                self.at_cm()
                self.tell(t, swipe=CARD)
                self.assertEqual(self.state_of(), E.REJECTED, t)

    def test_2_reasons_after_why_are_taken(self):
        for t in ("please correct the driver name", "does not match the delivery note", "can't read the plate",
                  "is missing the driver", "did not attach licence"):
            with self.subTest(t=t):
                self.fresh()
                self.at_cm()
                self.tell("no 4")
                self.tell(t)
                self.assertEqual(self.state_of(), E.REJECTED, t)

    def test_2_swiped_courtesy_gets_the_how_card(self):
        self.at_cm()
        self.assertHowNo(self.tell("No thanks", swipe=CARD))
        self.assertEqual(self.state_of(), E.AWAIT_CM)

    def test_3_every_card_teaches_the_number(self):
        mark = self.mark()
        self.draft()
        self.assertIn("NO 4", " ".join(m for _, m in self.transcript(OWNER, mark)))
        mark = self.mark()
        self.tell("YES")
        self.assertIn("REJECT 4", " ".join(m for _, m in self.transcript(OWNER, mark)))

    def test_4_yes_to_the_sign_card_of_the_only_pass_is_not_asked_about(self):
        self.at_cm()
        got = self.tell("sign as CM", raw=FORWARDED)
        self.assertIn("YES", got[-1])
        self.row("SIGNCARD", OWNER, got[-1].replace("*", ""), from_me=True)
        got = self.tell("yes")
        self.assertNotIn("Which one?", " ".join(got))
        self.assertEqual(self.state_of(), E.AWAIT_RE, got)

    def test_5_the_agents_send_card_is_a_second_thing_that_waits(self):
        self.at_cm()
        confirms = AA.Confirms(self.state.path.parent / "review_confirms.json", 600, self.clock)
        confirms.put(self.state.hid(OWNER), "en", [], "Send these 2? Reply YES to send them.")
        self.p.agent_actions = type("Acts", (), {"confirms": confirms, "mode": "off",
                                                 "quoted_confirm_live": lambda *a: False})()
        got = self.tell("yes")
        self.assertEqual(self.state_of(), E.AWAIT_CM, got)
        self.assertIn("Which one?", got[-1])
        self.assertNotIn(" both ", got[-1])                       # 9: there may be more than two things

    def test_7_an_admins_unnumbered_rejection_gets_the_how_card(self):
        self.at_cm()
        for t in ("no, wrong truck", "no wrong plate", "cancel it please"):
            self.assertHowNo(self.tell(t), t)
            self.assertEqual(self.state_of(), E.AWAIT_CM, t)

    def test_7_chat_stays_chat(self):
        self.at_cm()
        for t in ("No thanks", "no need", "No worries", "No, show me the RFI list"):
            got = self.tell(t)
            self.assertNotIn("NO 4", " ".join(got), t)
            self.assertEqual(self.state_of(), E.AWAIT_CM, t)

    def test_8_sign_orders_reach_the_order_path(self):
        for t, want in (("sign as CM 4", E.AWAIT_RE), ("approve CM 4", E.AWAIT_RE), ("RE sign 4", None),
                        ("approve RE", None)):
            with self.subTest(t=t):
                self.fresh()
                self.at_cm()
                got = self.tell(t)
                self.assertNotIn("reply OK", " ".join(got), t)
                if want:
                    self.assertEqual(self.state_of(), want, got)
                else:
                    self.assertTrue(self.rec(4)["approved"].get("re"), got)

    def test_9_a_no_with_another_passes_number_on_a_swiped_card_asks(self):
        self.at_cm()
        self.draft_two()
        self.tell("no 4", swipe="📄 Pass: TEST-5")
        self.assertEqual((self.state_of(4), self.state_of(5)), (E.AWAIT_CM, E.AWAIT_CM))
        self.assertIsNone(self.rec(4)["awaiting_reason"])

    def draft_two(self):
        self.photo(caption="gate pass, Steel 2 bars", plate_text="90002")
        self.tell("OK 5")
        self.assertEqual(self.state_of(5), E.AWAIT_CM)


class PureApprover(Base):
    mode = "live"

    def test_1_unaccepted_no_is_never_met_with_silence(self):
        self.at_cm()
        for t in ("No, GP-4 is fine", "no thanks, send me GP-4", "No thanks", "no 4?"):
            got = self.tell(t, who=CM)
            self.assertEqual(self.state_of(), E.AWAIT_CM, t)
            self.assertEqual(len(got), 1, (t, got))

    def test_6_a_captioned_photo_gets_not_counted_and_the_owners_note(self):
        self.at_cm()
        mark = self.mark()
        self.clock.t += 5
        self.mstub.add("CAP1", CM, b"\xff\xd8\xff", "image/jpeg", "image", "c.jpg")
        self.p.intake(event(chat=CM, mid="CAP1", media="image", content="wrong plate, see photo", ts=self.clock.t - 1))
        self.p.run_ready()
        self.assertEqual(self.state_of(), E.AWAIT_CM)
        self.assertIn("OK 4", " ".join(self.texts(CM, mark)))
        self.assertIn("wrong plate", " ".join(self.texts(OWNER, mark)))

    def test_6_a_reason_after_the_window_gets_the_how_card_once(self):
        self.at_cm()
        self.tell("no 4", who=CM)
        self.clock.t += 6 * 60
        mark = self.mark()
        got = self.tell("wrong truck", who=CM)
        self.assertHowNo(got)
        self.assertIn("wrong truck", " ".join(self.texts(OWNER, mark)))
        self.assertEqual(self.tell("still waiting", who=CM), [])
        self.assertEqual(self.state_of(), E.AWAIT_CM)


if __name__ == "__main__":
    unittest.main()
