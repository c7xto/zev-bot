"""The gate pass MODE and the guarded YES to 'Confirm the plate' (pilot intake). Synthetic only."""
from __future__ import annotations

import unittest

from zevbot.approvals import engine as E
from zevbot.gatepass.flow import GatepassFlow
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.gp_texts import head
from tests.zevbot.helpers import OWNER


class TestModeCommands(unittest.TestCase):
    def test_start_aliases_only_on_their_own(self):
        for t in ("/gp", "/GP", " /gp  ", "/Gp.", "gate pass", "Gatepass.", "gate-pass", "تصريح خروج"):
            self.assertEqual(GatepassFlow.mode_command(t), "start", t)
        for t in ("gate pass for wood", "/gp now please", "start gatepass", "pass", "", "gp", "/gpx"):
            self.assertIsNone(GatepassFlow.mode_command(t), t)
        self.assertEqual(GatepassFlow.mode_command("/cancel"), "cancel")
        self.assertIsNone(GatepassFlow.mode_command("cancel"))

    def test_start_words_are_normalised_like_the_text(self):
        for t in ("‏/gp", "GATE   PASS", "gate	pass", "  تصريح   خروج  ", "‏تصريح خروج!"):
            self.assertEqual(GatepassFlow.mode_command(t), "start", t)
        self.assertIsNone(GatepassFlow.mode_command("gate pass please"))      # still only a clear request on its own
        self.assertIsNone(GatepassFlow.mode_command(None))

    def test_the_old_slash_command_is_retired(self):
        for t in ("/gatepass", "/GatePass", " /gatepass ", "/gate_pass", "/gate-pass"):
            self.assertEqual(GatepassFlow.mode_command(t), "retired", t)


class TestSlashGp(FlowCase):
    """/gp starts the mode (20 Nov rename); the old /gatepass gets one 'command changed' card and starts nothing."""
    def skey(self):
        return self.model.sender_key(OWNER)

    def test_slash_gp_in_any_case_opens_the_mode(self):
        self.auto_mode = False
        for word in ("/GP", " /gp  "):
            self.say("/cancel")
            self.say(word)
            self.assertEqual(head(self.texts()[-1]), "Gate Pass Mode", word)
            self.assertTrue(self.p.flow.mode_open(self.skey()), word)

    def test_old_command_outside_the_mode_starts_nothing(self):
        self.auto_mode = False
        n = len(self.texts())
        self.say("/gatepass")
        self.assertEqual([head(t) for t in self.texts()[n:]], ["Gate pass command changed"])
        self.assertIn("/gp", self.texts()[-1])
        self.assertFalse(self.p.flow.mode_open(self.skey()))

    def test_old_command_inside_the_mode_is_no_answer(self):
        self.photo(plate_text="90001")                               # the pass waits for its material
        before = self.p.flow.store.get(self.skey())
        n = len(self.texts())
        self.say("/gatepass")
        self.assertEqual([head(t) for t in self.texts()[n:]], ["Gate pass command changed"])
        self.assertTrue(self.p.flow.mode_open(self.skey()))
        after = self.p.flow.store.get(self.skey())
        self.assertEqual((before or {}).get("state"), (after or {}).get("state"))
        self.assertEqual((before or {}).get("data"), (after or {}).get("data"))


class TestGuardedYes(FlowCase):
    def waiting_pass_and_confirm_card(self):
        self.photo(plate_text="90001", caption="gate pass, wood 5 logs")               # pass 4 waits for the requester's YES
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.photo(plate_text="DUBAI A 45678", caption="gate pass, generator")           # one photo of a new vehicle: confirm
        self.assertEqual(head(self.texts()[-1]), "Confirm the plate")
        self.confirm_card = [m for f, m in self.transcript() if not f][-1]

    def quote(self, text):
        self.p._quote_of = lambda sender, mid: {"is_from_me": True, "text": text, "id": "BOT1"}

    def test_a_swipe_reply_to_the_card_confirms_the_plate_and_leaves_the_pass_alone(self):
        self.waiting_pass_and_confirm_card()
        self.quote(self.confirm_card)
        self.say("yes")
        self.assertEqual(head(self.texts()[-1]), "Driver needed")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_a_swipe_reply_to_the_pass_goes_to_approvals(self):
        self.waiting_pass_and_confirm_card()
        self.quote("📄 Pass: *TEST-4*\n🚚 Plate: *DUBAI-Z-90001*")
        self.say("yes")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)
        self.assertEqual(self.p.flow.confirm_live(self.model.sender_key(OWNER)), "DUBAI-A-45678")   # the card is still open

    def test_an_unquoted_yes_asks_which_one_and_changes_nothing(self):
        self.waiting_pass_and_confirm_card()
        n = len(self.texts())
        self.say("yes")
        self.assertEqual(head(self.texts()[-1]), "Which one do you mean?")
        self.assertEqual(len(self.texts()), n + 1)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(self.p.flow.confirm_live(self.model.sender_key(OWNER)), "DUBAI-A-45678")

    def test_a_swipe_reply_to_the_which_card_or_an_older_confirm_card_asks_again_never_approves(self):
        self.waiting_pass_and_confirm_card()
        self.say("yes")                                                             # the which-card goes out
        which = self.texts()[-1]
        self.assertEqual(head(which), "Which one do you mean?")
        self.quote(which)
        self.say("yes")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED, "a yes quoting the which-card approved the pass")
        self.assertEqual(head(self.texts()[-1]), "Which one do you mean?")
        self.quote(self.confirm_card.replace("DUBAI A 45678", "DUBAI A 11111"))    # an OLDER confirm card: another plate
        self.say("yes")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(head(self.texts()[-1]), "Which one do you mean?")
        self.assertEqual(self.p.flow.confirm_live(self.model.sender_key(OWNER)), "DUBAI-A-45678")

    def test_a_swipe_reply_to_any_other_flow_card_asks_which_too(self):
        self.waiting_pass_and_confirm_card()
        self.quote("🚚 *Driver needed*" + chr(10) + "🚚 *Plate:* DUBAI A 45678" + chr(10) * 2 + "_Send the driver's name or phone._")
        self.say("no")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(head(self.texts()[-1]), "Which one do you mean?")

    def test_a_no_is_a_wrong_plate_and_never_cancels(self):
        self.waiting_pass_and_confirm_card()
        self.say("no")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertEqual(head(self.texts()[-1]), "Plate not readable")

    def card_open(self):
        self.photo(plate_text="DUBAI A 45678", caption="gate pass, generator")
        self.assertEqual(self.p.flow.confirm_live(self.model.sender_key(OWNER)), "DUBAI-A-45678")

    def test_the_proposal_is_cleared_by_a_second_photo(self):
        self.card_open()
        self.photo(plate_text="DUBAI A 45678")                      # a second agreeing photo: the plate is clear, no proposal
        self.assertIsNone(self.p.flow.confirm_live(self.model.sender_key(OWNER)))

    def test_the_proposal_is_cleared_by_a_typed_plate(self):
        self.card_open()
        self.say("DUBAI B 11111")
        self.assertIsNone(self.p.flow.confirm_live(self.model.sender_key(OWNER)))

    def test_the_proposal_is_cleared_by_a_reread(self):
        self.card_open()
        self.say("read the plate number")
        self.assertIsNone(self.p.flow.confirm_live(self.model.sender_key(OWNER)))

    def test_the_proposal_is_used_once(self):
        self.card_open()
        self.say("yes")
        self.assertIsNone(self.p.flow.confirm_live(self.model.sender_key(OWNER)))
        self.say("yes")
        self.assertEqual([f for f, _ in self.transcript() if f.endswith(".pdf")], [])

    def test_a_voice_yes_is_never_armed(self):
        self.photo(plate_text="DUBAI A 45678", caption="gate pass, generator")
        skey = self.model.sender_key(OWNER)
        self.assertEqual(self.p.flow.confirm_live(skey), "DUBAI-A-45678")
        self.p.run_ready()
        req = self.p.flow.open_request(skey)
        self.assertNotIn("confirm_cmd", req["data"], "only a typed yes arms the confirmation")


class TestChatMemoryKnowsTheMode(FlowCase):
    """The chat-acts lane's ChatMemory.set_mode hook: open when /gp starts, parked when a message is parked, off when the
    draft ends the mode."""

    def modes(self):
        return self.p.memory._load(OWNER, "owner", self.clock())["modes"]

    def test_open_parked_resumed_and_off(self):
        self.auto_mode = False
        self.say("/gp")
        self.assertFalse(self.modes()["gatepass"]["parked"])
        self.p.router.classify = None
        self.photo_in_mode()
        self.say("who is the project director?")                 # a question: parked
        self.assertTrue(self.modes()["gatepass"]["parked"])
        self.say("DUBAI Z 90001")                                # the answer: resumed, and the draft ends the mode
        self.assertNotIn("gatepass", self.modes())

    def photo_in_mode(self):
        self.photo(plate_text="DUBAI 45678", caption="gate pass, wood 5 logs", plate_conf=0.3)

    def test_edit_opens_the_mode_for_the_chat_memory_too(self):
        """start_edit reopens the pass's mode: the chat memory is told, as /gp tells it."""
        self.photo(plate_text="90001", caption="gate pass, wood 5 logs")             # pass 4 waits; the mode has ended
        self.assertNotIn("gatepass", self.modes())
        self.auto_mode = False
        self.say("EDIT")
        self.assertEqual(head(self.texts()[-1]), "Edit gate pass")
        self.assertIn("gatepass", self.modes())
        self.assertFalse(self.modes()["gatepass"]["parked"])


class TestEditCatchUp(FlowCase):
    def test_a_photo_sent_after_edit_but_before_the_pc_clock_is_part_of_the_edit(self):
        """The mode of an EDIT starts when the EDIT was SENT: a photo sent just after it (catch-up, poll delay) is routed to
        the flow, not dropped to the model."""
        from tests.zevbot.helpers import event
        self.photo(plate_text="90001", caption="gate pass, wood 5 logs")             # pass 4 waits; the mode has ended
        self.assertFalse(self.p.flow.mode_open(self.model.sender_key(OWNER)))
        self.auto_mode = False
        self.clock.t += 100
        edit_ts = self.clock.t - 60
        self.say("EDIT", ts=edit_ts, step=0)
        self.assertEqual(head(self.texts()[-1]), "Edit gate pass")
        self.assertLessEqual(self.p.flow.mode_started(self.model.sender_key(OWNER)), edit_ts + 0.01)
        n = len(self.model.calls)
        self._photo += 1
        path = self.tmp / "src" / "late.jpg"
        from tests.fixtures.gatepass_synthetic import truck_photo
        truck_photo(path, (1100, 800), sharp=True, seed=77)
        self.mstub.add("LATE1", OWNER, path.read_bytes(), "image/jpeg", "image", "late.jpg")
        self.p.intake(event(chat=OWNER, mid="LATE1", media="image", content="", ts=self.clock.t - 50))
        self.settle()
        self.assertEqual(len(self.model.calls), n, "the photo sent after the EDIT went to the model")


class CountingMail:
    def __init__(self):
        self.searches = 0

    def search(self, service, since):
        self.searches += 1
        return []

    def fetch(self, mid):
        return None


class TestCodesAreAJobAndNeverHeld(FlowCase):
    def setUp(self):
        self.codes_source = CountingMail()
        super().setUp()

    def test_the_mailbox_read_runs_as_a_job_not_inside_intake(self):
        from tests.zevbot.helpers import event
        self.auto_mode = False
        self.clock.t += 2
        self.p.intake(event(chat=OWNER, mid="CODE1", content="Verification code for claude please", ts=self.clock.t - 1))
        self.assertEqual(self.codes_source.searches, 0, "the Gmail read ran inside intake")
        self.settle()
        self.assertEqual(self.codes_source.searches, 1)
        self.assertEqual(head(self.texts()[-1]), "No recent code found")

    def test_a_catch_up_request_older_than_the_window_is_not_served(self):
        from tests.zevbot.helpers import event
        self.auto_mode = False
        self.clock.t += 2000
        self.p.intake(event(chat=OWNER, mid="CODE-OLD", content="Verification code for claude please", ts=self.clock.t - 600))
        self.settle()
        self.assertEqual(self.codes_source.searches, 0, "a replayed request read the mailbox")
        self.assertEqual(head(self.texts()[-1]), "That request is too old")

    def test_the_dry_run_journal_never_holds_the_code(self):
        import json
        import tempfile
        from pathlib import Path
        from zevbot.outbox import DryRunTransport
        out = self.p.outbox
        with tempfile.TemporaryDirectory() as tmp:
            out.dry = DryRunTransport(Path(tmp) / "j.jsonl")
            out.live = False
            res = out.send_secret(OWNER, self.CARD, "codes:dry", self.clock())
            self.assertEqual(res["status"], "dry_run")
            raw = (Path(tmp) / "j.jsonl").read_text(encoding="utf-8")
            self.assertTrue(raw.strip(), "nothing journaled")
            self.assertNotIn("482913", raw)
            self.assertNotIn("482913", json.dumps(out.dry.records))

    def test_the_undelivered_notice_is_not_dropped_by_the_same_pacing(self):
        out = self.p.outbox
        out._deliver = lambda it: ("deferred", "paced", False)            # EVERY send is deferred
        res = self.p._send_secret(OWNER, self.CARD, "codes:k3")
        self.assertEqual(res["action"], "refused")
        held = [it for it in out.deferred if it["key"] == "codes:k3:nd"]
        self.assertEqual(len(held), 1, "the code-free notice must be held for later, not dropped")
        self.assertNotIn("482913", held[0]["text"])
        self.assertEqual([it for it in out.deferred if "482913" in it["text"]], [])

    def test_one_message_per_event_after_a_failed_secret(self):
        out = self.p.outbox
        real = out._deliver
        out._deliver = lambda it: ("failed", "bridge_error", True) if "482913" in it["text"] else real(it)
        self.p._send_secret(OWNER, self.CARD, "codes:k4")
        keys = [r["key"] for r in self.p.state.unnotified_failures()]
        self.assertNotIn("codes:k4", keys, "notify_failures would add a second 'may not have arrived'")

    CARD = "🔐 *Verification code*" + chr(10) + "🔑 *Code:* *482913*"

    def test_a_secret_card_is_sent_now_or_dropped_never_held(self):
        out = self.p.outbox
        real = out._deliver
        out._deliver = lambda it: ("deferred", "rate_limit", False) if "482913" in it["text"] else real(it)
        n = len(self.texts())
        res = self.p._send_secret(OWNER, self.CARD, "codes:k")
        self.assertEqual(out.deferred, [], "a held code card stayed in the outbox queue")
        self.assertEqual(out.queue, [])
        self.assertEqual(res["action"], "refused")
        self.assertEqual([r for r in self.p.state.pending_held() if "482913" in str(r)], [])
        self.assertEqual(self.p.state.pending_count(), 0, "the code card was saved in the state db")
        new = self.texts()[n:]
        self.assertTrue(new and all("482913" not in t for t in new), "the owner must be told, without the code")
        self.assertEqual(head(new[-1]), "The code could not be delivered")

    def test_a_secret_is_delivered_inside_the_outbox_lock_so_the_pump_cannot_take_it(self):
        out = self.p.outbox
        seen = []
        real = out._deliver

        def deliver(it):
            seen.append(out._lock._is_owned())            # RLock: this thread holds the outbox lock while delivering
            return real(it)
        out._deliver = deliver
        calls = []
        orig_hold = out._hold
        out._hold = lambda it, why: (calls.append(why), orig_hold(it, why))
        res = self.p._send_secret(OWNER, self.CARD, "codes:k2")
        self.assertTrue(seen and all(seen), "delivered outside the outbox lock")
        self.assertEqual(calls, [], "the secret went through _hold")
        self.assertEqual(res["action"], "replied")
        self.assertEqual(self.p.state.pending_count(), 0)


class TestVehicleType(unittest.TestCase):
    def test_only_known_types_or_short_noun_phrases(self):
        from zevbot.gatepass.flow import vehicle_verdict
        for ok in ("flatbed", "Pickup truck", "Mitsubishi Canter", "crane", "تريلا", "box truck"):
            self.assertEqual(vehicle_verdict(ok), "ok", ok)
        for bad in ("call me later", "hello", "who is this?", "send the photos", "I will check tomorrow", ""):
            self.assertEqual(vehicle_verdict(bad), "reject", bad)


if __name__ == "__main__":
    unittest.main()
