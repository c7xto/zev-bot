"""Gate pass flow v2, one test per row of the request table, plus EDIT, cancel, expiry, STATUS, numbers only when
several passes wait, Arabic, the model never involved, and a restart in the middle of a request.
Synthetic registry / OCR / photos only."""
from __future__ import annotations

import json
import unittest

from zevbot.approvals import engine as E
from zevbot.gatepass import flow as F
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.gp_texts import (AR_CANCELLED, AR_PHOTOS, AR_PREPARING, CANCELLED, EDIT_NONE, EDIT_WHAT, EXPIRED,
                                   HEAD_DRIVER, HEAD_PLATE_UNREAD, MATERIAL, PHOTOS, PREPARING, head)



class TestRequestTable(FlowCase):
    def drafts(self, who=OWNER):
        return [f for f, _ in self.transcript(who) if f.endswith(".pdf")]

    def test_photos_plus_material_preparing_then_pdf(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.assertEqual(self.texts(), [PREPARING])
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_photos_only_ask_material_once_more_photos_silent(self):
        self.photo()
        self.photo()
        self.photo()
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("Wood, 5 logs")
        self.assertEqual(self.texts(), [MATERIAL, PREPARING])
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])

    def test_text_only_asks_for_photos_then_builds(self):
        self.say("gate pass, Wood 5 logs")
        self.settle()                    # a request text waits for the album batch (3 s): photos may follow it
        self.assertEqual(self.texts(), [PHOTOS])
        self.photo()
        self.assertEqual(self.texts(), [PHOTOS, PREPARING])
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])

    def test_plate_unreadable_asks_plate(self):
        self.photo(plate_text=None, caption="Wood 5 logs")
        self.assertEqual([head(t) for t in self.texts()], ["Plate not readable"])   # no "Preparing": no draft is being built
        self.assertIn("*Checked:* 1 photo", self.texts()[-1])        # what was looked at is said, not a bare "not found"
        self.say("DUBAI Z 90001")
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])

    def test_plate_not_in_registry_is_valid_and_asks_the_driver(self):
        """The register is a hint, not a gate (19 Nov, live job 213): a plate read clearly is taken as read."""
        self.photo(plate_text="DUBAI A 77777", caption="Wood 5 logs")
        self.assertEqual(head(self.texts()[-1]), "Confirm the plate")   # ONE photo of a new vehicle: a second source, or a question
        self.photo(plate_text="DUBAI A 77777")                          # the rear of the truck shows the same plate
        last = self.texts()[-1]
        self.assertEqual(head(last), HEAD_DRIVER)
        self.assertIn("*Plate:* DUBAI A 77777", last)
        self.assertNotIn("not in the register", last)
        self.say("Alpha Tester")
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("🚚 Plate: *DUBAI-A-77777*", cap)
        self.assertNotIn("not in the register", cap)                  # normal: never in the requester's chat

    def test_a_bare_number_with_no_emirate_or_code_is_not_clear_on_its_own(self):
        self.photo(plate_text="77777", caption="Wood 5 logs")
        self.assertEqual(head(self.texts()[-1]), HEAD_PLATE_UNREAD)
        self.assertIn("*Read:* 77777", self.texts()[-1])

    def test_driver_not_linked_asks_driver_by_name(self):
        self.photo(plate_text=None, caption="Wood 5 logs")
        self.say("DUBAI 12121")                       # a plate nobody in the registry has
        self.assertEqual(head(self.texts()[-1]), HEAD_DRIVER)
        self.say("Alpha Tester")
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("👤 Driver: *ALPHA TESTER*", cap)

    def test_driver_by_phone(self):
        self.photo(plate_text=None, caption="Wood 5 logs")
        self.say("DUBAI 12121")
        self.say("000 000 0001")                      # ALPHA TESTER's synthetic contact
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])

    def test_photos_while_plate_question_open_join_silently(self):
        self.photo(plate_text=None, caption="Wood 5 logs")
        n = len(self.texts())
        self.photo(plate_text=None)
        self.assertEqual(len(self.texts()), n)

    def test_no_30s_timer_and_no_done_step(self):
        self.photo()
        self.clock.t += 600                           # silence never starts anything
        self.p.run_ready()
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("done")                              # 'done' is not material: the question again
        self.assertEqual(self.texts(), [MATERIAL, MATERIAL])
        self.assertEqual(self.drafts(), [])

    def test_model_never_called_for_gate_pass_steps(self):
        self.photo()
        self.say("Wood, 5 logs")
        self.say("YES")
        self.assertEqual(self.model.calls, [])

    def test_long_free_text_uses_the_extractor(self):
        self.llm.answer = {"plate": "", "driver": "", "material": "Scrap rebar, 2 tons"}
        self.photo()
        self.say("hi can you please make the pass for this truck it is carrying the scrap rebar from block B, about 2 tons")
        self.assertEqual(len(self.llm.prompts), 1)
        side = json.loads((self.gp.out_dir / self.model.sender_key(OWNER) / "TEST-4.json").read_text(encoding="utf-8"))
        self.assertEqual(side["items"], ["Scrap rebar, 2 tons"])


class TestEditCancelExpiry(FlowCase):
    def caption(self, n):
        return [m for f, m in self.transcript() if f == f"TEST-{n}.pdf"][-1]      # the latest card of that pass

    def test_edit_material_rebuilds_with_the_same_caption(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("EDIT")
        self.assertEqual(self.texts()[-1], EDIT_WHAT)
        self.say("Wood, 7 logs")                      # the line it names gets the new quantity (an operation)
        self.assertIn("📦 Material: *Wood: 7 logs*", self.caption(4))
        self.assertTrue(self.caption(4).endswith("✅ YES — send for approval\n✏️ EDIT — change material, plate or driver\n"
                                                 "❌ NO 4 — cancel"))
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED, "the same pass, revised: no number is burned")
        self.assertIsNone(self.rec(5))
        self.say("YES")                               # only one pass waits: no number needed
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)

    def test_edit_plate(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("EDIT")
        self.say("plate SHARJAH 7 90002")
        self.assertIn("🚚 Plate: *SHARJAH-7-90002*", self.caption(4))

    def test_edit_without_a_pass(self):
        self.say("EDIT")
        self.assertEqual(self.texts(), [EDIT_NONE])

    def test_cancel_open_request(self):
        self.photo()
        self.say("cancel")
        self.assertEqual(self.texts()[-1], CANCELLED)
        self.say("Wood, 5 logs")                      # no open request: not material any more
        self.assertEqual(self.transcript().count(("", PREPARING)), 0)

    def test_no_cancels_the_draft_not_the_request(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("NO 4")
        self.assertEqual(self.rec(4)["state"], E.CANCELLED)
        self.assertEqual(self.texts()[-1], "❌ TEST-4 cancelled")

    def test_idle_request_expires_with_one_line(self):
        self.photo()
        self.clock.t += 31 * 60
        self.p.tick()
        self.p.tick()
        self.assertEqual(self.texts().count(EXPIRED), 1)
        self.say("Wood, 5 logs")
        self.assertNotIn(PREPARING, self.texts())


class TestSeveralPasses(FlowCase):
    def test_a_bare_yes_never_picks_one_of_several(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.photo(caption="gate pass, Steel 3 bars")
        self.assertEqual(self.p.approvals.engine.pending_for(OWNER), ["4", "5"])
        self.say("YES")
        self.assertEqual(self.texts()[-1],
                         "❓ Several passes waiting: TEST-4, TEST-5. Reply OK and the pass number, e.g. OK 4")
        self.assertEqual((self.rec(4)["state"], self.rec(5)["state"]), (E.AWAIT_PROCEED, E.AWAIT_PROCEED))
        self.say("OK 5")                                          # the number picks one
        self.assertEqual((self.rec(4)["state"], self.rec(5)["state"]), (E.AWAIT_PROCEED, E.AWAIT_CM))
        self.say("NO 4")                              # a no with the number still picks that pass
        self.say("YES")
        self.assertEqual(self.rec(5)["state"], E.AWAIT_CM)
        self.assertEqual(self.rec(4)["state"], E.CANCELLED)

    def test_status_lists_open_passes(self):
        self.photo(caption="gate pass, Wood 5 logs")
        self.say("STATUS")
        self.assertEqual(self.texts()[-1],
                         "📋 Your passes\nTEST-4 · DUBAI-Z-90001 · ALPHA TESTER · Wood 5 logs · waiting for your YES · 1 min")
        self.assertEqual(self.model.calls, [])


class TestArabic(FlowCase):
    def test_arabic_request_gets_arabic_lines(self):
        self.photo()
        self.assertEqual(self.texts(), [MATERIAL])
        self.say("خشب 5 قطع")
        self.assertEqual(self.texts()[-1], AR_PREPARING)
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertTrue(cap.startswith("📄 التصريح: *TEST-4*"), cap)
        self.assertIn("✅ YES — إرسال للاعتماد", cap)

    def test_arabic_text_only_asks_photos_in_arabic(self):
        self.say("تصريح بوابة خشب 5 قطع")
        self.settle()
        self.assertEqual(self.texts(), [AR_PHOTOS])

    def test_arabic_cancel(self):
        self.photo()
        self.say("الغاء")
        self.assertEqual(self.texts()[-1], AR_CANCELLED)


class TestRestart(FlowCase):
    def test_restart_mid_request_keeps_photos_and_question(self):
        self.photo()
        self.photo()
        self.assertEqual(self.texts(), [MATERIAL])
        # the PC restarts: a new Pilot on the same inbox db
        db = self.p.jobs.path
        self.p.close()
        self.p.jobs.close()
        self.stores.remove(self.p.jobs)
        self.p = self.make_pilot(jobs=self.jobstore(db.name))
        self.p.start()
        self.assertEqual(self.p.flow.open_request(self.model.sender_key(OWNER))["state"], F.NEED_MATERIAL)
        self.say("Wood, 5 logs")
        side = json.loads((self.gp.out_dir / self.model.sender_key(OWNER) / "TEST-4.json").read_text(encoding="utf-8"))
        self.assertEqual(side["items"], ["Wood, 5 logs"])
        self.assertEqual([f for f, _ in self.transcript() if f], ["TEST-4.pdf"])

    def test_restart_with_queued_photo_job_runs_it_once(self):
        self.photo(run=False)                         # queued, not run: the PC goes off
        db = self.p.jobs.path
        self.p.close()
        self.p.jobs.close()
        self.stores.remove(self.p.jobs)
        self.clock.t += 120
        self.p = self.make_pilot(jobs=self.jobstore(db.name))
        self.p.start()
        self.p.run_ready()
        self.assertEqual(self.texts(), [MATERIAL])


class TestOtherRoles(FlowCase):
    def test_site_user_also_uses_the_flow(self):
        self.photo(who=SECOND, caption="gate pass, Wood 5 logs")
        self.assertEqual([f for f, _ in self.transcript(SECOND) if f], ["TEST-4.pdf"])

    def test_director_photos_go_to_the_model(self):
        self.cfg["roles"][SECOND] = "director"
        self.photo(who=SECOND)
        self.clock.t += 61                            # the ordinary 60 s media album, not the gate pass batch
        self.p.run_ready()
        self.assertEqual(len(self.model.calls), 1)
        self.assertFalse(list(self.gp.work_dir.rglob("image_*")))


class TestHelpers(FlowCase):
    def test_split_text(self):
        self.assertEqual(F.split_text("Gate pass DUBAI 4533 wood 5 logs")["plate"], "DUBAI 4533")
        self.assertEqual(F.split_text("gate pass, Wood 5 logs")["material"], "Wood 5 logs")
        self.assertEqual(F.split_text("تصريح بوابة خشب 5 قطع")["material"], "خشب 5 قطع")
        self.assertEqual(F.split_text("driver Ghulam, steel 5")["driver"], "Ghulam")
        self.assertTrue(F.split_text("please can you make a pass for the truck that is carrying lots of old stuff?")["long"])

    def test_noise_words_are_never_material(self):
        for t in ("ok", "Done", "yes", "👍", "thanks", "تم", "خلاص"):
            self.assertTrue(F.is_noise(t), t)
        for t in ("Wood, 5 logs", "5 pipes", "خشب 5 قطع"):
            self.assertFalse(F.is_noise(t), t)


class TestCaptionLeadIn(unittest.TestCase):
    """Live report on 4e4b38f: 'gate pass for this truck, Plywood sheets, 30 pcs' gave Material 'This truck, Plywood
    sheets, 30 pcs'. A lead-in naming the truck ('this truck,' / 'my truck -' / 'the truck is carrying') is not
    material; a material that merely starts with 'truck' ('truck tyres 4') is."""

    def test_lead_in_naming_the_truck_is_dropped(self):
        from zevbot.gatepass.flow import split_text
        for t, want in (("gate pass for this truck, Plywood sheets, 30 pcs", "Plywood sheets, 30 pcs"),
                        ("gate pass for the truck: wood 5 logs", "wood 5 logs"),
                        ("gate pass for my truck - cement 20 bags", "cement 20 bags"),
                        ("this truck is carrying steel bars", "steel bars"),
                        ("gate pass for this lorry, 10 pallets", "10 pallets")):
            self.assertEqual(split_text(t)["material"], want, t)

    def test_material_that_starts_with_truck_is_kept(self):
        from zevbot.gatepass.flow import split_text
        for t, want in (("gate pass, truck tyres 4", "truck tyres 4"), ("Plywood sheets", "Plywood sheets"),
                        ("gate pass for this truck", "")):
            self.assertEqual(split_text(t)["material"], want, t)

    def test_hyphenated_truck_word_is_material(self):
        """Fable re-review of 7d8d6dd (MEDIUM): a bare hyphen split 'truck-mounted crane' into 'mounted crane'. A dash
        ends the lead-in only with spaces around it."""
        from zevbot.gatepass.flow import split_text
        for t, want in (("gate pass, truck-mounted crane 1", "truck-mounted crane 1"),
                        ("truck-mounted crane", "truck-mounted crane"),
                        ("gate pass for my truck – cement 20 bags", "cement 20 bags")):
            self.assertEqual(split_text(t)["material"], want, t)
