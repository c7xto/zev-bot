"""Gate pass polish, batch 1 (I5 plate suggestions, I7 licence consequence + owner ping at draft time, I8 STATUS wait,
I10 own override, I11 photos sent one by one, I12 send order, #8 'On it' only for slow replies).
Synthetic data only; every behaviour sends at most one message per event."""
from __future__ import annotations

import unittest

from zevbot.approvals import engine as E
from zevbot.gatepass.resolve import closest_plates
from tests.zevbot.flow_support import CM, RE, FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import CM as ACM, OWNER2, REQ2, at
from tests.zevbot.gp_texts import HEAD_DRIVER, HEAD_PICK, HEAD_PLATE_UNREAD, MATERIAL, PLATE_RANGE_3, PREPARING, head



def pick_line(texts):
    return [t for t in texts if head(t) == HEAD_PICK]


class TestClosestPlates(FlowCase):
    """I5, the resolver part: edit distance on the number, same emirate first, never a driver or contact."""

    def test_close_plates_ranked_and_capped(self):
        reg = self.svc.registry()
        got = closest_plates(reg, "DUBAI 90011")
        self.assertEqual(len(got), 3)
        self.assertEqual(got[:2], ["DUBAI M 90010", "DUBAI Z 90001"])      # one digit off, same emirate

    def test_same_number_in_another_emirate_first_then_same_emirate_neighbours(self):
        got = closest_plates(self.svc.registry(), "DUBAI 90004")
        self.assertEqual(got[0], "AJMAN B 90004")                          # the likeliest slip: wrong emirate
        self.assertTrue(all(g.startswith("DUBAI") for g in got[1:]), got)

    def test_exact_plate_is_not_a_suggestion_other_emirate_is(self):
        reg = self.svc.registry()
        self.assertNotIn("DUBAI Z 90001", closest_plates(reg, "DUBAI Z 90001"))
        self.assertIn("SHARJAH 7 90002", closest_plates(reg, "DUBAI 90002"))

    def test_far_plate_has_no_suggestion(self):
        self.assertEqual(closest_plates(self.svc.registry(), "DUBAI 77777"), [])
        self.assertEqual(closest_plates(self.svc.registry(), "no plate here"), [])

    def test_suggestions_are_plates_only(self):
        for s in closest_plates(self.svc.registry(), "DUBAI 90011"):
            self.assertRegex(s, r"^[A-Z ]+ ?[A-Z0-9]? ?\d{5}$|^[A-Z]+ (?:[A-Z0-9] )?\d{5}$")


class TestPlateSuggestionsFlow(FlowCase):
    def start(self, plate="DUBAI 90011"):
        """A faint read (0.6) of a plate one digit from registered ones: genuinely unclear, so the register may suggest."""
        self.photo(plate_text=plate, caption="Wood 5 logs", plate_conf=0.6)
        return pick_line(self.texts())

    def test_asks_numbered_choices_going_down(self):
        line = self.start()
        self.assertEqual(len(line), 1)
        self.assertIn("\n1. *DUBAI M 90010*\n2. *DUBAI Z 90001*", line[0])        # a list goes down, one per line
        self.assertIn("*Read:* DUBAI 90011", line[0])
        self.assertTrue(line[0].endswith("_Reply the number, or send the plate._"))
        self.assertEqual(len(self.texts()), 1)                  # the one question (no "Preparing": no draft is built)

    def test_the_number_picks_it(self):
        self.start()
        self.say("2")
        self.assertEqual([f for f, _ in self.transcript() if f.endswith(".pdf")][0], "TEST-4.pdf")
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("🚚 Plate: *DUBAI-Z-90001*", cap)

    def test_arabic_digit_picks_it(self):
        self.start()
        self.say("١")
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("DUBAI-M-90010", cap)

    def test_the_plate_itself_picks_it(self):
        self.start()
        self.say("DUBAI Z 90001")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_never_auto_picks_on_ok_silence_or_a_wrong_number(self):
        self.start()
        n = len(self.texts())
        self.say("ok")                                          # 'ok' is not a choice
        self.say("7")                                           # no such choice
        self.say("0")
        self.clock.t += 600
        self.p.run_ready()
        self.assertEqual([f for f, _ in self.transcript() if f.endswith(".pdf")], [])
        self.assertEqual(self.p.approvals.engine.store.read()["passes"], {})
        self.assertEqual(len(self.texts()), n + 3)              # one line per event
        self.assertEqual(len(pick_line(self.texts())), 2)       # 'ok': the same question again
        self.assertEqual(self.texts()[-2:], [PLATE_RANGE_3] * 2)  # 7, 0: the range

    def test_more_photos_while_the_question_is_open_are_silent(self):
        self.start()
        n = len(self.texts())
        self.photo(plate_text="DUBAI 90011")
        self.assertEqual(len(self.texts()), n)

    def test_a_driver_instead_of_a_choice_still_works(self):
        self.start()
        self.say("Alpha Tester")
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("👤 Driver: *ALPHA TESTER*", cap)

    def test_a_typed_plate_is_taken_as_typed_even_close_to_the_registry(self):
        """The sender typed it: no list of look-alikes (19 Nov), the one open question is the driver."""
        self.photo(plate_text=None, caption="Wood 5 logs, plate DUBAI 90011")
        self.assertEqual(len(pick_line(self.texts())), 0)
        self.assertEqual(head(self.texts()[-1]), HEAD_DRIVER)
        self.say("Alpha Tester")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_a_plate_typed_after_the_list_is_taken_as_typed_no_loop(self):
        self.start()
        mark = self.mark()
        self.say("DUBAI 90012")                                  # not registered, close to registered ones
        self.assertEqual([head(t) for t in self.texts(start=mark)], [HEAD_DRIVER])        # one card, no "preparing"
        self.assertIn("*Plate:* DUBAI 90012", self.texts()[-1])
        self.assertEqual(len(pick_line(self.texts())), 1)        # the list was offered once
        self.say("Alpha Tester")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertNotIn("90010", cap)

    def test_far_plate_keeps_the_old_question(self):
        self.photo(plate_text="DUBAI 77777", caption="Wood 5 logs", plate_conf=0.6)
        self.assertEqual(head(self.texts()[-1]), HEAD_PLATE_UNREAD)
        self.assertEqual(pick_line(self.texts()), [])

    def test_suggestions_never_reach_the_pdf_caption(self):
        self.start()
        self.say("2")
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("🚚 Plate: *DUBAI-Z-90001*", cap)             # only the plate that was picked
        self.assertNotIn("90010", cap)
        self.assertNotIn("Did you mean", cap)

    def test_choices_carry_no_driver_or_contact(self):
        self.start()
        text = self.texts()[-1]
        for who in ("ALPHA", "BRAVO", "KILO", "000 000"):
            self.assertNotIn(who, text)

    def test_arabic_requester_gets_the_arabic_line(self):
        self.photo(plate_text="DUBAI 90011", caption="خشب 5 قطع", plate_conf=0.6)
        self.assertIn("\n1. *DUBAI M 90010*", self.texts()[-1])
        self.assertIn("أرسل الرقم، أو أرسل اللوحة", self.texts()[-1])


class TestPickIsNotSwallowedByApprovals(FlowCase):
    """A bare 1 / 2 with a live plate list goes to the flow, whatever else waits on this sender."""

    def new_pass(self, caption="gate pass, Wood 5 logs"):
        self.photo(caption=caption)

    def ask_list(self):
        self.photo(plate_text="DUBAI 90011", caption="Steel 3 bars", plate_conf=0.6)
        self.assertEqual(len(pick_line(self.texts())), 1)

    def drafts(self):
        return [f for f, _ in self.transcript() if f.endswith(".pdf")]

    def test_with_one_pass_awaiting_yes(self):
        self.new_pass()
        self.ask_list()
        mark = self.mark()
        self.say("2")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(self.rec(5)["state"], E.AWAIT_PROCEED)              # the pick built the second draft
        self.assertNotIn("To send", " ".join(self.texts(start=mark)))

    def test_with_two_passes_waiting(self):
        self.new_pass()
        self.new_pass("gate pass, Steel 2 bars")
        self.ask_list()
        self.say("1")
        self.assertEqual(self.rec(6)["state"], E.AWAIT_PROCEED)
        self.assertNotIn("Several passes", self.texts()[-1])

    def test_sender_is_the_pending_cm(self):
        self.new_pass()
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)                   # the owner is also the CM in the test phase
        self.ask_list()
        self.say("1")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)                   # nothing approved by the pick
        self.assertEqual(self.rec(5)["state"], E.AWAIT_PROCEED)

    def test_ok_with_a_number_still_goes_to_approvals(self):
        self.new_pass()
        self.ask_list()
        self.say("ok 4")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)                   # approvals took it
        self.assertIsNone(self.rec(5))                                       # the list is still open, no pick
        self.say("no 4")

    def test_without_a_list_a_bare_number_is_still_the_approvals_business(self):
        self.new_pass()
        mark = self.mark()
        self.say("1")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)


class TestLicenceAtDraft(Base):
    """I7."""

    def held(self):
        return self.new(0, meta={"plate": "X", "expired": ["vehicle_registration"]})

    def test_one_requester_message_at_draft_the_caption_with_its_old_line(self):
        n, acts = self.held()
        mine = [a for a in acts if a["to"] == REQ2]
        self.assertEqual(len(mine), 1)                                                   # no separate chat line
        self.assertIn(f"⚠️ Licence expired: owner must OVERRIDE {n}", mine[0]["text"])    # the caption as it always was
        self.assertNotIn("allow it before", mine[0]["text"])

    def test_owner_is_pinged_once_at_draft_time_one_line(self):
        n, acts = self.held()
        pings = [a for a in acts if a["to"] == OWNER2]
        self.assertEqual(len(pings), 1)
        self.assertEqual(pings[0]["text"], f"Pass {n} has an expired vehicle licence and is held. "
                                           f"Reply OVERRIDE {n} to allow it.")
        self.assertNotIn("\n", pings[0]["text"])
        self.assertEqual(pings[0]["klass"], "approver")

    def test_no_second_ping_at_yes_or_on_a_repeated_yes(self):
        n, _ = self.held()
        for m in (1, 2, 3):
            c, a = self.send(REQ2, "yes", m)
            self.assertFalse([x for x in a if x["to"] == OWNER2], f"yes #{m}")
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)

    def test_requester_still_gets_the_one_held_line_at_yes(self):
        n, _ = self.held()
        c, a = self.send(REQ2, "yes", 1)
        self.assertEqual([x["text"] for x in a], [f"⚠️ GP-{n}: licence expired. An owner must OVERRIDE {n}."])

    def test_warn_policy_pings_nobody(self):
        from zevbot.approvals.engine import Engine
        from tests.fixtures.approvals_synthetic import Env
        env = Env(expired_licence_policy="warn")
        self.addCleanup(env.cleanup)
        self.env, self.e = env, Engine(env.cfg, clock=lambda: at(0))
        n, acts = self.held()
        self.assertEqual([a["to"] for a in acts], [REQ2])            # the draft only: no chat line, no owner ping
        self.assertIn("⚠️ Licence expired", acts[0]["text"])
        self.assertNotIn("OVERRIDE", acts[0]["text"])

    def test_a_valid_pass_pings_nobody(self):
        n, acts = self.new(0)
        self.assertEqual([a["to"] for a in acts], [REQ2])

    def test_owner_who_is_the_requester_is_not_pinged_about_their_own_draft(self):
        n, acts = self.new(0, req=OWNER2, meta={"plate": "X", "expired": ["vehicle_registration"]})
        mine = [a for a in acts if a["to"] == OWNER2]
        self.assertEqual(len(mine), 1)                               # the draft only, no ping to self
        self.assertFalse([a for a in mine if a["text"].startswith("Pass ")])

    def test_message_count_per_held_pass_is_not_above_4ff41cb(self):
        """create + YES + a second YES: at 4ff41cb the caption (1), then at the first YES the requester line and the
        owner ping (2), then the requester line again (1) = 3 + one ping per owner. Now the ping moved to draft time."""
        n, made = self.held()
        sent = list(made)
        for m in (1, 2):
            c, a = self.send(REQ2, "yes", m)
            sent += a
        owners = len(self.e.s["owners"])                             # 4ff41cb: 3 + one ping per owner; the same now
        self.assertEqual(len(sent), 3 + owners, [x["text"][:40] for x in sent])
        self.assertEqual(len([x for x in sent if x["to"] == OWNER2]), 1)

    def test_edit_rebuild_does_not_ping_the_owners_again(self):
        from zevbot.approvals.engine import Engine
        n1, first = self.held()
        self.assertEqual(len([a for a in first if a["to"] == OWNER2]), 1)
        n = next(self._n)
        self.env.draft(n, "req1")
        again = self.e.create_pass(n, REQ2, "req1", meta={"plate": "X", "expired": ["vehicle_registration"]},
                                   now=at(1), replaces=n1)
        self.assertEqual([a["to"] for a in again], [REQ2])           # the new draft only
        self.e.withdraw(n1, REQ2)
        c, a = self.send(REQ2, "yes", 2)
        self.assertFalse([x for x in a if x["to"] == OWNER2])        # and none at YES either

    def test_a_different_held_request_still_pings(self):
        self.held()
        n, acts = self.held()
        self.assertEqual(len([a for a in acts if a["to"] == OWNER2]), 1)

    def test_arabic_draft_caption_keeps_its_line(self):
        n, acts = self.new(0, lang="ar", meta={"plate": "X", "expired": ["vehicle_registration"]})
        self.assertIn("⚠️ الرخصة منتهية: يلزم موافقة المالك", acts[0]["text"])


class TestOverrideByRequester(Base):
    """I10: the overrider who is also the requester gets the one line that says what to do next."""

    def test_own_override_says_reply_yes_to_send_it(self):
        n, _ = self.new(0, req=OWNER2, meta={"plate": "X", "expired": ["vehicle_registration"]})
        c, a = self.send(OWNER2, f"OVERRIDE {n}", 1)
        self.assertEqual([(x["to"], x["text"]) for x in a], [(OWNER2, f"✅ GP-{n}: owner allowed it. Reply YES to send it.")])
        self.send(OWNER2, "yes", 2)
        self.assertEqual(self.state(n), E.AWAIT_CM)


class TestStatusWait(Base):
    """I8."""

    def status(self, who, m):
        c, a = self.send(who, "STATUS", m)
        return [x for x in a if x["text"].startswith("📋")][0]["text"].splitlines()[1:]

    def test_waiting_for_the_requesters_yes(self):
        n, _ = self.new(0)
        self.assertEqual(self.status(REQ2, 25), [f"GP-{n} · P{n} · D · I · waiting for your YES · 25 min"])

    def test_with_the_cm_counts_from_when_it_was_sent(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 10)
        self.assertEqual(self.status(REQ2, 40), [f"GP-{n} · P{n} · D · I · with the CM · 30 min"])

    def test_with_the_re_hours_and_minutes(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 5)
        self.send(ACM, "approve", 6)
        self.assertEqual(self.status(REQ2, 6 + 125), [f"GP-{n} · P{n} · D · I · with the RE · 2 h 5 min"])

    def test_whole_hours_and_the_first_minute(self):
        n, _ = self.new(0)
        self.assertEqual(self.status(REQ2, 0)[0].rsplit(" · ", 1)[1], "1 min")
        self.assertEqual(self.status(REQ2, 120)[0].rsplit(" · ", 1)[1], "2 h")

    def test_approver_sees_the_wait_too(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.assertEqual(self.status(ACM, 21), [f"GP-{n} · P{n} · D · I · with the CM · 20 min"])

    def test_arabic_status_uses_arabic_units(self):
        n, _ = self.new(0)
        c, a = self.send(REQ2, "الحالة", 90)
        st = [x for x in a if x["text"].startswith("📋")][0]["text"]
        self.assertTrue(st.endswith("· 1 س 30 د"), st)

    def test_status_is_still_one_message(self):
        self.new(0)
        self.new(0, key="req2")
        c, a = self.send(REQ2, "STATUS", 5)
        self.assertEqual(len(a), 1)


class TestSendOrder(FlowCase):
    """I12: after YES the one line goes first, the PDF after (same two messages as before)."""

    def test_yes_sends_the_line_before_the_cm_pdf(self):
        self.photo(caption="gate pass, Wood 5 logs")
        mark = self.mark()
        self.say("YES")
        order = [(b["recipient"], bool(b.get("media_path"))) for b in self.sends(mark)]
        self.assertEqual(order, [(OWNER, False), (OWNER, True)])        # test phase: the owner is requester and CM
        self.assertEqual(len(order), 2)


class TestSendOrderLive(FlowCase):
    mode = "live"

    def test_requester_line_first_then_the_pdf_to_the_cm(self):
        self.photo(caption="gate pass, Wood 5 logs")
        mark = self.mark()
        self.say("YES")
        got = [(b["recipient"], bool(b.get("media_path"))) for b in self.sends(mark)]
        self.assertEqual(got, [(OWNER, False), (CM, True)])


class TestPhotosOneByOne(FlowCase):
    """I11: a first photo without a caption waits ~9 s after the last photo before the material is asked for."""

    def intake_photo(self, caption="", gap=0):
        self.clock.t += gap
        return self.photo(caption=caption, run=False)

    def run_ready(self, secs):
        self.clock.t += secs
        self.p.run_ready()

    def test_caption_on_a_later_photo_means_no_material_question(self):
        self.intake_photo()
        self.run_ready(5)                       # the old 3 s batch would have closed and asked by now
        self.assertEqual(self.texts(), [])
        self.intake_photo()
        self.run_ready(5)
        self.assertEqual(self.texts(), [])
        self.intake_photo(caption="Wood, 5 logs")
        self.run_ready(10)
        self.assertEqual(self.texts(), [PREPARING])
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_no_caption_at_all_asks_once_after_the_wait(self):
        self.intake_photo()
        self.run_ready(7)                       # 8 s after the photo
        self.assertEqual(self.texts(), [])
        self.run_ready(2)                       # 10 s
        self.assertEqual(self.texts(), [MATERIAL])

    def test_a_captioned_first_photo_is_not_slowed(self):
        self.intake_photo(caption="Wood, 5 logs")
        self.run_ready(4)
        self.assertEqual(self.texts(), [PREPARING])

    def test_a_text_closes_the_wait_at_once(self):
        self.intake_photo()
        self.say("Wood, 5 logs", step=1)
        self.p.run_ready()
        self.assertEqual(self.texts(), [PREPARING])

    def test_never_re_asked_once_the_caption_arrives(self):
        self.intake_photo()
        self.run_ready(10)
        self.assertEqual(self.texts(), [MATERIAL])
        self.intake_photo(caption="Wood, 5 logs")
        self.run_ready(10)
        self.assertEqual(self.texts(), [MATERIAL, PREPARING])

    def test_setting_is_configurable(self):
        self.assertEqual(self.p.gp_photo_wait_s, 9)
        self.assertGreaterEqual(self.p.gp_album_max_s, self.p.gp_photo_wait_s)


if __name__ == "__main__":
    unittest.main()
