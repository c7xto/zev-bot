"""Gate pass polish, lane L3: count-aware pass lists, the 'already with the RE' note at once (not ~20 s later from
the model), one message per event for a licence-held draft that never gets a YES, plate picks range-checked in the
flow. Synthetic data only."""
from __future__ import annotations

from zevbot.approvals import engine as E
from zevbot.gatepass import flow as F
from tests.zevbot.flow_support import CM, FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.gp_texts import AR_PLATE_RANGE_3, PLATE_RANGE_3

H = 3600


class TestOnePassIsNotSeveral(FlowCase):
    def test_no_n_from_requester_who_is_cm_resolves_the_one_pass(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        mark = self.mark()
        self.say("NO 4")                         # requester AND CM (test mode): one pass, not 'several'
        got = self.texts(start=mark)
        self.assertEqual(len(got), 1)
        self.assertNotIn("Several", got[0])
        self.assertEqual(got[0], "❓ Reason for rejecting TEST-4?")

    def test_list_wording_is_count_aware(self):
        self.photo(caption="gate pass, Wood 5 logs")
        eng = self.p.approvals.engine
        rec = eng.store.get("4")
        one = eng._ap_list(OWNER, "pick", "cm", [rec, rec])["text"]
        self.assertTrue(one.startswith("❓ Gate pass 4 is waiting:"), one)
        self.assertNotIn("Several", one)
        self.assertEqual(eng._req_list(rec, "which", ["4"])["text"], "❓ TEST-4 is waiting. Reply NO 4")
        from zevbot.approvals import texts as T
        for key in ("pick_one", "which_one"):     # every singular template renders (EN / formal AR / requester)
            T.APPROVER[key].format(eng="مهندس س", first="4", lines="4: x")
            T.APPROVER_EN[key].format(first="4", lines="4: x")
            for lang in ("en", "ar"):
                T.requester(lang, key, ids="TEST-4", first="4")
        rec2 = dict(rec, id="5")
        two = eng._ap_list(OWNER, "pick", "cm", [rec, rec2])["text"]
        self.assertTrue(two.startswith("❓ Several passes waiting:"), two)


class TestAlreadyWithTheRE(FlowCase):
    mode = "live"

    def test_yes_after_cm_signed_gets_the_note_at_once_from_the_engine(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        self.say("APPROVE", who=CM)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_RE)
        mark = self.mark()
        res = self.p.intake(self.ev("YES"))       # handled inline at intake: no job, no model, no wait
        self.assertEqual(res["action"], "intercepted")
        self.assertEqual(self.texts(start=mark), ["ℹ️ TEST-4 is already with the RE"])
        self.clock.t += 30
        self.p.run_ready()
        self.assertEqual(self.texts(start=mark), ["ℹ️ TEST-4 is already with the RE"], "nothing later")
        self.assertEqual(self.model.calls, [])

    def test_note_once_per_stage_then_quiet(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        mark = self.mark()
        self.say("ok")                            # with the CM
        self.say("ok")
        self.assertEqual(self.texts(start=mark), ["ℹ️ TEST-4 is already with the CM"])
        self.say("APPROVE", who=CM)
        mark = self.mark()
        self.say("yes")                           # a new stage: the note once more
        self.assertEqual(self.texts(start=mark), ["ℹ️ TEST-4 is already with the RE"])
        self.assertEqual(self.model.calls, [])

    def test_after_the_note_a_later_yes_reaches_chat(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        self.say("ok")                            # the note
        self.clock.t += 120                       # inside the 5 min window, past the 60 s burst
        mark = self.mark()
        self.say("yes")
        self.assertEqual(self.texts(start=mark), ["Synthetic answer."])

    def test_yes_hours_later_is_not_swallowed(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("YES")
        self.clock.t += 3 * H
        mark = self.mark()
        self.say("yes")                           # long after the step: chat, not the duplicate note
        self.assertEqual(self.texts(start=mark), ["Synthetic answer."])
        self.assertEqual(len(self.model.calls), 1)

    def ev(self, text):
        from tests.zevbot.helpers import event
        self.clock.t += 2
        self._photo += 1
        return event(chat=OWNER, mid=f"X{self._photo}", content=text, ts=self.clock.t - 1)


class TestHeldDraftOneMessagePerEvent(FlowCase):
    def held(self):
        self.p.approvals.engine.is_admin = lambda jid: False   # M12: only a non-admin's own pass is held
        self.photo(plate_text=None, caption="gate pass, scrap, plate AJMAN B 90004")
        self.assertIn("licence", self.rec(4)["meta"]["expired"])
        return self.rec(4)["created"]

    def test_pc_off_past_remind_and_owners_gives_one_message(self):
        start = self.held()
        mark = self.mark()
        self.clock.t = start + 7 * H              # PC was off from before 2 h until after 6 h
        self.p.tick()
        self.p.tick()
        self.assertEqual(self.transcript(OWNER, mark), [("", "⏰ TEST-4 is waiting for your YES")])
        self.assertEqual(self.transcript(SECOND, mark), [], "owners were told at draft time")

    def test_never_a_yes_one_reminder_no_duplicate_owner_lines(self):
        start = self.held()
        told_second = self.transcript(SECOND)
        self.assertEqual(len(told_second), 1, "the one owner ping at draft time")
        mark = self.mark()
        for h in (2.1, 6.1, 12):
            self.clock.t = start + h * H
            self.p.tick()
        self.assertEqual(self.transcript(OWNER, mark), [("", "⏰ TEST-4 is waiting for your YES")])
        self.assertEqual(self.transcript(SECOND, mark), [])

    def test_ordinary_draft_still_tells_the_other_owner_at_6h(self):
        self.photo(caption="gate pass, Wood 5 logs")
        start = self.rec(4)["created"]
        self.clock.t = start + 2.1 * H
        self.p.tick()
        mark = self.mark()
        self.clock.t = start + 6.1 * H
        self.p.tick()
        self.assertEqual(self.transcript(SECOND, mark), [("", "Pass 4 has waited 6 h for the requester's YES.")])
        self.assertEqual(self.transcript(OWNER, mark), [], "the requester had the reminder already")


class TestPlatePickRange(FlowCase):
    def test_plate_choice_helper(self):
        sug = ["DUBAI M 90010", "DUBAI Z 90001"]
        self.assertEqual(F.plate_choice(sug, "2"), "DUBAI Z 90001")
        self.assertEqual(F.plate_choice(sug, "١"), "DUBAI M 90010")
        self.assertEqual(F.plate_choice(sug, "7"), F.OUT_OF_RANGE)
        self.assertEqual(F.plate_choice(sug, "0"), F.OUT_OF_RANGE)
        self.assertIsNone(F.plate_choice(sug, "DUBAI Z 90001"))
        self.assertIsNone(F.plate_choice([], "2"))

    def test_out_of_range_gets_the_range_line_then_a_valid_pick_builds(self):
        self.photo(plate_text="DUBAI 90011", caption="Wood 5 logs", plate_conf=0.6)
        mark = self.mark()
        self.say("9")
        self.assertEqual(self.texts(start=mark), [PLATE_RANGE_3])
        self.say("2")
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("DUBAI-Z-90001", cap)
        self.assertNotIn("Did you mean", cap)

    def test_arabic_range_line(self):
        self.photo(plate_text="DUBAI 90011", caption="خشب 5 قطع", plate_conf=0.6)
        mark = self.mark()
        self.say("٩")
        self.assertEqual(self.texts(start=mark), [AR_PLATE_RANGE_3])
