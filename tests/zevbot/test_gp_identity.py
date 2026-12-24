"""Audit H4 / H5 / H6 (23 Dec): another person's ID, another truck's licence, ordinary words as a plate or driver.
All names, plates and photos are synthetic."""
from __future__ import annotations

import json
import unittest

from zevbot.approvals import engine as E
from zevbot.gatepass import flow as F
from zevbot.gatepass import smartread
from zevbot.gatepass.resolve import name_match
from zevbot.media import MEDIA_FAILED_TEXT
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, event
from tests.zevbot.test_gp_draft_first import ServiceCase, draft
from tests.fixtures.gatepass_synthetic import KEY, truck_photo

ITEMS = [{"name": "ledger 1.7", "quantity": "680"}]
PHOTO_FAILED = MEDIA_FAILED_TEXT["en"]["image"]
NOBODY = ("", "none")


def bare(**kw):
    """A draft whose photos show no vehicle card."""
    return draft(photos=[], **kw)


class TestPartialName(ServiceCase):
    def test_a_partial_name_asks_before_the_stored_id_is_used(self):
        for name in ("ALPHA", "ALPHA TESTR", "ALFA"):
            res = self.prepare(draft(), plate="DXB Z 90001", driver_name=name, items=ITEMS)
            self.assertEqual(res["status"], "needs_input", name)
            self.assertEqual(res["ask_driver"]["name"], "ALPHA TESTER")
            self.assertIn("ALPHA TESTER", res["display"])

    def test_the_full_name_in_any_case_spacing_or_order_is_not_asked(self):
        for name in ("alpha   tester", "Tester Alpha", "Mr. ALPHA TESTER"):
            res = self.prepare(draft(), plate="DXB Z 90001", driver_name=name, items=ITEMS)
            self.assertEqual(res["status"], "draft_ready", name)
            self.assertEqual(res["summary"]["driver"], "ALPHA TESTER")

    def test_after_no_the_stored_id_is_not_used_even_as_the_plate_hint(self):
        res = self.prepare(bare(driver=NOBODY), plate="DXB Z 90001", items=ITEMS, rejected_drivers=["ALPHA TESTER"],
                           photo_ids=["truck_sharp.jpg"])
        self.assertEqual(res["summary"]["driver"], "")
        self.assertEqual(res["summary"]["cards"], "0 of 6")

    def test_old_flow_and_access_pass_ask_too(self):
        args = {"plate": "DXB Z 90001", "driver_name": "ALPHA", "items": ITEMS}
        self.assertEqual(self.svc.prepare(args, KEY)["ask_driver"]["name"], "ALPHA TESTER")
        self.assertEqual(self.svc.access_prepare(args, KEY)["ask_driver"]["name"], "ALPHA TESTER")

    def test_several_fitting_drivers_use_nobody(self):
        self.assertEqual(name_match(self.svc.registry(), "HOTEL"), ("", ""))


class TestOtherTruck(ServiceCase):
    def test_another_plate_drops_the_stored_licence_and_asks_for_it(self):
        res = self.prepare(bare(), plate="DUBAI A 12345", driver_name="ALPHA TESTER", items=ITEMS)
        self.assertEqual(res["summary"]["cards"], "4 of 6")
        self.assertTrue(res["smart"]["need_licence"])
        card = F.draft_card("en", res["draft_id"], 1, res["smart"])
        self.assertIn("mulkiya", card)

    def test_the_same_plate_keeps_it(self):
        res = self.prepare(bare(), plate="DXB Z 90001", driver_name="ALPHA TESTER", items=ITEMS)
        self.assertEqual(res["summary"]["cards"], "6 of 6")
        self.assertFalse(res["smart"]["need_licence"])

    def test_old_flow(self):
        res = self.svc.prepare({"plate": "DUBAI A 12345", "driver_name": "ALPHA TESTER", "items": ITEMS}, KEY)
        self.assertEqual(res["summary"]["cards"], "4 of 6")
        self.assertIn("mulkiya", res["display"])


class TestOrdinaryWords(unittest.TestCase):
    def test_nothing_is_taken_from_ordinary_words(self):
        for t in ("generator serial number 45321", "driver will send licence tomorrow", "plate for 45321",
                  "السائق سيرسل الرخصة غدا", "driver is outside"):
            got = F.split_text(t)
            self.assertEqual((got["plate"], got["driver"]), ("", ""), t)

    def test_real_plates_and_names_still_work(self):
        for t, plate in (("plate Z 90001", "Z 90001"), ("plate no: DUBAI 4533", "DUBAI 4533"),
                         ("Gate pass DUBAI 4533 wood", "DUBAI 4533"), ("رقم اللوحة 12345", "12345")):
            self.assertEqual(F.split_text(t)["plate"], plate, t)
        for t, who in (("driver Ghulam, steel 5", "Ghulam"), ("driver name is Alpha Tester", "Alpha Tester"),
                       ("السائق فارس نوري", "فارس نوري"), ("driver 050 000 0001", "050 000 0001"),
                       ("driver Alpha K. Tester", "Alpha K. Tester")):
            self.assertEqual(F.split_text(t)["driver"], who, t)


class Reader:
    """The smart read: the typed text is in the request; the draft only carries what a photo would show."""
    name = None                                     # a name on a card photo, when a test sets one
    source = "licence"

    def read(self, paths, text):
        kw = {} if self.name is None else {"driver": (self.name, self.source if self.name else "none")}
        return smartread.finalize(draft(text, **kw))


class TestConfirmInChat(FlowCase):
    def make_service(self):
        svc = super().make_service()
        svc.smart_reader = Reader()
        return svc

    def start(self):
        self.photo(run=False)
        self.say("driver Alpha, plate DUBAI Z 90001, cement 20 bags")

    def test_yes_uses_the_stored_driver(self):
        self.start()
        self.assertEqual(sum("Confirm the driver" in t for t in self.texts()), 1, self.texts())
        mark = self.mark()
        self.say("yes")
        self.assertIn("ALPHA TESTER", str(self.sends(mark)))

    def test_no_asks_for_the_id_and_never_uses_the_stored_one(self):
        self.start()
        mark = self.mark()
        self.say("no")
        self.assertEqual(len(self.texts(start=mark)), 1, self.texts(start=mark))
        self.assertIn("Driver ID needed", self.texts(start=mark)[0])
        mark = self.mark()
        self.photo(size=(900, 700))
        self.assertNotIn("ALPHA TESTER", str(self.sends(mark)))
        self.assertTrue(self.sends(mark))


def drafts(case, start=0):
    return [f for f, _ in case.transcript(start=start) if f]


class SmartChat(FlowCase):
    def make_service(self):
        svc = super().make_service()
        self.reader = svc.smart_reader = Reader()
        return svc

    def start(self, who="Alpha", plate="DUBAI Z 90001"):
        self.photo(run=False)
        self.say(f"driver {who}, plate {plate}, cement 20 bags")

    def quote(self, text):
        self.p._quote_of = lambda sender, mid: {"is_from_me": True, "text": text, "id": "q1"}


class TestYesCountsForItsCardOnly(SmartChat):
    def test_yes_on_an_older_card_builds_nothing(self):                  # review 1
        self.start()
        older = self.texts()[-1]
        self.say("driver Bravo")
        self.assertIn("BRAVO SAMPLE", self.texts()[-1])
        self.quote(older)
        mark = self.mark()
        self.say("yes")
        self.assertEqual(drafts(self, mark), [])
        self.assertIn("Which one", self.texts(start=mark)[0])

    def test_yes_on_the_current_card_builds(self):
        self.start()
        self.quote(self.texts()[-1])
        mark = self.mark()
        self.say("yes")
        self.assertTrue(drafts(self, mark))

    def test_a_changed_proposal_is_shown_again(self):                    # review 2, photos only
        self.reader.name = "ALPHA"
        self.photo()
        self.reader.name = "BRAVO"
        mark = self.mark()
        self.photo(size=(900, 700))
        self.assertIn("BRAVO SAMPLE", str(self.texts(start=mark)))

    def test_ok_while_the_id_is_wanted_never_sends_the_older_pass(self):  # review 3
        self.start("Bravo Sample", "SHARJAH 7 90002")
        state = self.rec(4)["state"]
        self.auto_mode = False                      # after the draft: a correction, no /gp
        self.say("driver is Alpha Testr")
        self.say("no")
        self.assertIn("Driver ID needed", self.texts()[-1])
        mark = self.mark()
        self.say("ok")
        self.assertEqual(self.rec(4)["state"], state)
        self.assertEqual([m.split("*")[1] for m in self.texts(start=mark)], ["Driver ID needed"])
        self.assertEqual(len(self.sends(mark)), 1)

    def test_chat_words_keep_the_id_request_open(self):                  # review 4
        self.start("Bravo")
        self.say("no")
        for word in ("ok", "sending now"):
            mark = self.mark()
            self.say(word)
            self.assertEqual(drafts(self, mark), [], word)
            self.assertIn("Driver ID needed", str(self.texts(start=mark)), word)

    def test_chat_words_are_not_a_driver(self):                          # review 6
        self.start()
        for word in ("one minute", "right", "sending", "ya", "لحظة", "exactly"):
            mark = self.mark()
            self.say(word)
            self.assertEqual(drafts(self, mark), [], word)


class TestOldFlowChat(FlowCase):
    def test_another_partial_name_gets_its_own_card(self):               # review 2, old flow
        self.photo(run=False)
        self.say("gate pass, driver Alpha, plate DUBAI Z 90001, cement 20 bags")
        self.settle()
        self.assertIn("ALPHA TESTER", self.texts()[-1])
        mark = self.mark()
        self.say("Bravo")
        self.settle()
        self.assertIn("BRAVO SAMPLE", str(self.texts(start=mark)))


class TestThePlateNeverOverridesTheName(ServiceCase):
    def test_after_no_the_plate_driver_is_not_used_unasked(self):        # review 4
        res = self.prepare(bare(driver=NOBODY), plate="DXB Z 90001", items=ITEMS, need_id=True,
                           rejected_drivers=["BRAVO SAMPLE"], photo_ids=["truck_sharp.jpg"])
        self.assertEqual((res["summary"]["driver"], res["summary"]["cards"]), ("", "0 of 6"))
        old = self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS, "need_id": True}, KEY)
        self.assertEqual(old["missing"], ["driver id"])

    def test_a_name_that_is_not_the_plate_driver_is_asked(self):         # review 7
        for name, plate, shown in (("Zulu Newman", "DXB Z 90001", "ALPHA TESTER"),
                                   ("Hotel", "DUBAI H 90007", "HOTEL ONE")):
            res = self.svc.prepare({"plate": plate, "driver_name": name, "items": ITEMS}, KEY)
            self.assertEqual(res["status"], "needs_input", name)
            self.assertEqual(res["ask_driver"]["name"], shown)


class TestTypedText(unittest.TestCase):
    def test_a_phone_beside_the_name_is_the_contact(self):               # review 5
        for text, name in (("driver Bravo Sample 000 000 0002, plate DUBAI 4533", "Bravo Sample"),
                           ("driver Bravo Sample (0500000002)", "Bravo Sample"),
                           ("driver Bravo Sample mobile 0500000002", "Bravo Sample"),
                           ("driver phone 0500000002", "0500000002"),
                           ("السائق: فارس نوري 0500000002", "فارس نوري")):
            got = F.split_text(text)
            self.assertEqual(got["driver"], name, text)
            self.assertIn("0002", got["contact"].replace(" ", ""), text)

    def test_a_load_is_not_a_plate(self):                                # review 8
        for text, plate in (("steel plate 200 nos", ""), ("base plate 1500 pcs", ""), ("checkered plate 300", ""),
                            ("steel plate 12000 kg, plate DUBAI 4533", "DUBAI 4533"),
                            ("plate 4533, cement 20 bags", "4533")):
            self.assertEqual(F.split_text(text)["plate"], plate, text)

    def test_words_about_the_driver_are_not_a_name(self):                # review 9
        for text in ("driver reached", "driver needed", "driver ID attached", "driver details attached",
                     "السائق وصل", "السائق ينتظر", "السائق في الطريق"):
            self.assertEqual(F.split_text(text)["driver"], "", text)
        self.assertEqual(F.split_text("driver O'Brien Tester")["driver"], "O'Brien Tester")


class TestPlateNextToALoad(unittest.TestCase):
    def test_a_load_written_before_the_plate_keeps_the_plate(self):      # second review 1
        for text, plate in (("Gate pass steel DUBAI 4533", "DUBAI 4533"), ("material steel\nplate 90001", "90001"),
                            ("Material: steel\nPlate: Z 90001", "Z 90001"), ("حديد دبي 45321", "دبي 45321"),
                            ("تحميل حديد لوحة 45321", "45321"), ("DUBAI 4533 sheets of plywood 20", "DUBAI 4533"),
                            ("plate DUBAI Z 90001 units 4", "DUBAI Z 90001"), ("steel plate DUBAI 4533", "DUBAI 4533"),
                            ("steel plate 200 nos", ""), ("base plate 1500 pcs", ""), ("checkered plate 300", ""),
                            ("لوحة حديد 200 كغم", ""), ("plate 90001, steel 20 bundles", "90001"),
                            ("steel 20 bundles\nplate 90001", "90001"), ("لوحة 45321 تحميل حديد", "45321")):
            self.assertEqual(F.split_text(text)["plate"], plate, text)

    def test_several_labels_before_the_phone(self):                      # second review 5
        for text in ("driver name Alpha Tester contact no: 0500000002", "driver Alpha Tester mobile no. 0500000002",
                     "driver Alpha Tester phone number: 0500000002"):
            got = F.split_text(text)
            self.assertEqual((got["driver"], got["contact"]), ("Alpha Tester", "0500000002"), text)


class TestSameNameTwice(ServiceCase):
    def test_the_plate_driver_typed_in_full_is_not_asked(self):          # second review 4
        path = self.env.registry_dir / "drivers.json"
        reg = json.loads(path.read_text(encoding="utf-8"))
        key = "ALPHA TESTER"
        reg["ALPHA TESTER 2"] = dict(reg[key], plate="DUBAI-K-11111", plates_seen=[{"plate": "DUBAI-K-11111", "last_seen": "2026-10-01"}])
        path.write_text(json.dumps(reg), encoding="utf-8")
        svc = self.env.service()
        args = {"plate": "DXB Z 90001", "driver_name": "Alpha Tester", "items": ITEMS}
        for res in (svc.prepare(args, KEY), svc.access_prepare(args, KEY)):
            self.assertNotIn("ask_driver", res, res.get("display"))


class TestANewIdAfterNo(ServiceCase):
    def test_a_new_id_photo_finishes_it_without_stored_cards(self):      # second review 6
        args = {"plate": "DXB Z 90001", "driver_name": "Alpha Testar", "items": ITEMS, "need_id": True,
                "rejected_drivers": ["ALPHA TESTER"], "vehicle_type": "TEST TRUCK"}
        self.assertEqual(self.svc.prepare({**args, "photo_ids": ["truck_sharp.jpg"]}, KEY)["missing"], ["driver id"])
        self.env.ocr.register(self.env.photo("card_photo.jpg"), [("UNITED ARAB EMIRATES", 0.95),
                              ("DRIVING LICENCE", 0.93), ("Name: Alpha Testar", 0.97), ("EXPIRY", 0.9)])
        res = self.env.service().prepare({**args, "photo_ids": ["truck_sharp.jpg", "card_photo.jpg"]}, KEY)
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["summary"]["driver"], "ALPHA TESTAR")
        self.assertIn(res["summary"]["cards"], ("0 of 6", "1 of 6", "2 of 6"))     # only what this photo shows


class TestContactFollowsTheDriver(SmartChat):
    def test_a_new_driver_drops_the_old_phone(self):                     # second review 2
        flow = self.p.flow
        d = {"driver": "Bravo Sample", "contact": "0500000777"}
        self.assertIsNone(flow._smart_correct(d, ["driver is Charlie Demo"], F.DRAFTED))
        self.assertEqual((d["driver"], d.get("contact", "")), ("Charlie Demo", ""))
        d = {"driver": "Bravo Sample", "contact": "0500000777", "driver_choices": ["ALPHA TESTER", "BRAVO SAMPLE"]}
        flow._apply_text(F.NEED_DRIVER, d, "1")
        self.assertEqual((d["driver"], d.get("contact", "")), ("ALPHA TESTER", ""))
        d = {"driver": "Bravo Sample", "contact": "0500000777"}
        flow._apply_text(F.NEED_PLATE, d, "Charlie Demo")
        self.assertEqual((d["driver"], d.get("contact", "")), ("Charlie Demo", ""))


class TestSecondReviewChat(SmartChat):
    def pending_and_asked(self):
        """TEST-4 waits for the requester's YES while a correction is open at the driver question."""
        self.start("Bravo Sample", "SHARJAH 7 90002")
        self.auto_mode = False                      # after the draft: a correction, no /gp
        self.say("driver is Alpha Testr")
        return self.rec(4)["state"]

    def lost_photo(self):
        self._photo += 1
        self.clock.t += 2
        self.p.intake(event(chat=OWNER, mid=f"LOST{self._photo}", media="image", content="", ts=self.clock.t - 1))
        self.settle()

    def test_a_swiped_yes_on_a_real_pass_card_is_the_approvals(self):    # second review 3
        state = self.pending_and_asked()
        info = {"plate": "SHARJAH-7-90002", "items": ["cement: 20 bags"], "driver": "BRAVO SAMPLE"}
        cards = [F.draft_card(lang, "TEST-4", 4, info, updated) for lang in ("en", "ar")
                 for updated in (None, ["driver"])]
        for card in cards:
            self.quote(card)
            mark = self.mark()
            self.say("yes")
            self.assertNotIn("Which one", str(self.texts(start=mark)), card.splitlines()[0])
        self.assertNotEqual(self.rec(4)["state"], state)

    def test_the_which_card_names_ok_with_the_number(self):              # second review 3
        self.pending_and_asked()
        mark = self.mark()
        self.say("yes")
        self.assertIn("ok 4", self.texts(start=mark)[0])

    def test_a_longer_name_on_an_older_card_is_not_this_one(self):       # second review 7
        self.start()
        current = self.texts()[-1]
        self.assertIn("ALPHA TESTER", current)
        self.quote(current.replace("ALPHA TESTER", "MOHAMMED ALPHA TESTER"))
        mark = self.mark()
        self.say("yes")
        self.assertEqual(drafts(self, mark), [])
        self.assertIn("Which one", str(self.texts(start=mark)))

    def test_plain_cancel_ends_the_open_request_only(self):              # second review 8
        state = self.pending_and_asked()
        self.say("no")
        self.assertIn("Driver ID needed", self.texts()[-1])
        mark = self.mark()
        self.say("cancel")
        self.assertEqual(self.texts(start=mark), [F.TEXTS["en"]["cancelled"]])
        self.assertEqual(self.rec(4)["state"], state)
        mark = self.mark()
        self.say("sending now")
        self.assertNotIn("Driver ID needed", str(self.texts(start=mark)))

    def test_a_lost_id_photo_says_so(self):                              # second review 9
        self.start("Bravo")
        self.say("no")
        mark = self.mark()
        self.lost_photo()
        self.assertEqual(self.texts(start=mark), [PHOTO_FAILED])


class TestOldFlowLostId(FlowCase):
    def test_a_lost_id_photo_says_so(self):                              # second review 9, old flow
        self.photo(run=False)
        self.say("gate pass, driver Alpha, plate DUBAI Z 90001, cement 20 bags")
        self.settle()
        self.say("no")
        self.assertIn("Driver ID needed", self.texts()[-1])
        mark = self.mark()
        TestSecondReviewChat.lost_photo(self)
        self.assertEqual(self.texts(start=mark), [PHOTO_FAILED])

class TestArabicRegisterNames(ServiceCase):
    def setUp(self):
        super().setUp()
        path = self.env.registry_dir / "drivers.json"
        reg = json.loads(path.read_text(encoding="utf-8"))
        reg["سالم حسن"] = dict(reg["ALPHA TESTER"], name="سالم حسن", aliases=[], plate="DUBAI-M-22222",
                               plates_seen=[{"plate": "DUBAI-M-22222", "last_seen": "2026-10-01"}])
        path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
        self.svc = self.env.service()
        self.args = {"plate": "DUBAI M 22222", "items": ITEMS}

    def test_another_arabic_name_is_asked(self):                         # third review 1
        for res in (self.svc.prepare({**self.args, "driver_name": "فارس نوري"}, KEY),
                    self.svc.access_prepare({**self.args, "driver_name": "فارس نوري"}, KEY)):
            self.assertEqual(res.get("ask_driver", {}).get("name"), "سالم حسن", res.get("display"))

    def test_the_same_arabic_name_and_the_plate_alone_are_not_asked(self):
        for extra in ({"driver_name": "سالم  حسن"}, {}):
            res = self.svc.prepare({**self.args, **extra}, KEY)
            self.assertNotIn("ask_driver", res, res.get("display"))
            self.assertEqual(res["status"], "draft_ready", res)


class TestAnUnreadNameIsNotNobody(unittest.TestCase):
    def test_a_driver_and_a_load_in_one_clause(self):                    # third review 2
        for text, name, plate in (
                ("driver Bravo Sample plate DUBAI Z 90001 cement 20 bags", "Bravo Sample", "DUBAI Z 90001"),
                ("driver Bravo Sample carrying 20 bags cement, plate DUBAI Z 90001", "Bravo Sample", "DUBAI Z 90001"),
                ("السائق فارس نوري، لوحة دبي Z 90001، اسمنت 20 كيس", "فارس نوري", "دبي Z 90001")):
            got = F.split_text(text)
            self.assertEqual((got["driver"], got["plate"]), (name, plate), text)
            self.assertFalse(got["unread"], text)
            self.assertTrue("20" in got["material"], (text, got["material"]))

    def test_what_counts_as_unread(self):                                # the rule
        for text in ("driver Bravo Sample from night shift, plate DUBAI Z 90001", "driver B.S. plate DUBAI Z 90001",
                     "السائق فارس من الليل، لوحة دبي Z 90001"):
            got = F.split_text(text)
            self.assertEqual((got["driver"], got["unread"]), ("", True), text)
        for text in ("driver will send his licence tomorrow", "driver reached", "driver has the ID", "السائق وصل",
                     "driver's licence attached", "plate DUBAI Z 90001, cement 20 bags", "driver Alpha Tester"):
            self.assertFalse(F.split_text(text)["unread"], text)
        self.assertEqual(F.split_text("driver has 2 helpers")["driver"], "")

    def test_a_load_on_the_next_line_keeps_the_plate(self):              # third review 3
        for text in ("Plate: 90001\nSheets of plywood 20", "Plate 90001\nunits 4 compressors",
                     "Plate: 90001\nx 3 compressors"):
            self.assertEqual(F.split_text(text)["plate"], "90001", text)

    def test_a_labelled_phone_after_a_comma(self):
        got = F.split_text("driver Alpha Tester, phone number: 0500000002, plate DUBAI Z 90001, cement 20 bags")
        self.assertEqual((got["driver"], got["contact"], got["material"]), ("Alpha Tester", "0500000002", "cement 20 bags"))


class TestUnreadNameInChat(SmartChat):
    UNREAD = "driver Bravo Sample from night shift, plate DUBAI Z 90001, cement 20 bags"

    def setUp(self):
        super().setUp()
        self.reader.name = ""                       # no name on any card photo

    def test_the_plate_driver_is_asked_not_used(self):
        self.photo(run=False)
        mark = self.mark()
        self.say(self.UNREAD)
        self.settle()
        self.assertEqual(drafts(self, mark), [])
        self.assertIn("Confirm the driver", str(self.texts(start=mark)))

    def test_plate_only_and_full_name_ask_nothing(self):
        for text in ("plate DUBAI Z 90001, cement 20 bags", "driver Alpha Tester, plate DUBAI Z 90001, cement 20 bags"):
            self.photo(run=False)
            mark = self.mark()
            self.say(text)
            self.settle()
            self.assertTrue(drafts(self, mark), text)
            self.assertNotIn("Confirm the driver", str(self.texts(start=mark)), text)
            self.assertIn("ALPHA TESTER", str(self.transcript(start=mark)), text)
            self.say("/cancel")

    def test_an_unread_name_in_a_correction_is_asked(self):
        self.start("Bravo Sample", "SHARJAH 7 90002")
        self.auto_mode = False
        mark = self.mark()
        self.say("driver Charlie from night shift, plate DUBAI Z 90001")
        self.assertEqual(drafts(self, mark), [])
        self.assertIn("Confirm the driver", str(self.texts(start=mark)))


class TestUnreadNameOldFlow(FlowCase):
    def test_the_plate_driver_is_asked_not_used(self):
        self.photo(run=False)
        mark = self.mark()
        self.say("gate pass, driver Bravo Sample from night shift, plate DUBAI Z 90001, cement 20 bags")
        self.settle()
        self.assertEqual(drafts(self, mark), [])
        self.assertIn("Confirm the driver", str(self.texts(start=mark)))

    def test_edit_with_another_plate_drops_the_typed_phone(self):        # third review 4
        d = {"driver": "Bravo Sample", "contact": "0500000777", "material": "cement 20 bags", "plate": "DUBAI Z 90001"}
        self.p.flow._apply_edit(d, "plate DUBAI A 12345")
        self.assertEqual((d["plate"], d["driver"], d.get("contact", "")), ("DUBAI A 12345", "", ""))

_P, _M = "plate DUBAI Z 90001", "cement 20 bags"
_B, _A = "Bravo Sample", "فارس نوري"
# (request, the driver it names; "" none we could name): every text of the third and fourth review
TABLE = [(f"{t}, {_P}, {_M}", who) for t, who in (
    ("driver's name: Bravo Sample", _B), ("driver will be Bravo Sample", _B), ("driver details: Bravo Sample", _B),
    ("driver today Bravo Sample", _B), ("driver reached, driver name Bravo Sample", _B), ("السائق اليوم فارس نوري", _A),
    ("Bravo Sample is the driver", _B), ("فارس نوري هو السائق", _A), ("سواق فارس نوري", _A),
    ("driver Bravo Sample from night shift", _B), ("driver has 2 helpers", ""))] + [
    (f"driver {_P} Bravo Sample, {_M}", _B), (f"driver Bravo Sample {_P} {_M}", _B),
    (f"driver Bravo Sample carrying 20 bags cement, {_P}", _B), ("السائق فارس نوري، لوحة دبي Z 90001، اسمنت 20 كيس", _A)]
QUIET = [f"{_P}, {_M}", f"driver Alpha Tester, {_P}, {_M}", f"driver reached, {_P}, {_M}",
         f"driver will send his licence tomorrow, {_P}, {_M}", f"السائق وصل، {_P}، {_M}"]


class _Table:
    """Each request: the named driver on the pass, or a question. Never the plate's driver unasked."""
    def licence(self, name):
        """A driving licence photo in the album, `name` as printed."""
        path = self.tmp / "src" / f"truck{self._photo + 1}.jpg"
        truck_photo(path, (1000, 750), sharp=True, seed=self._photo + 1)      # the same bytes photo() will send
        self.gp.ocr.register(path, [
            ("UNITED ARAB EMIRATES", 0.95), ("DRIVING LICENCE", 0.93), (f"Name: {name}", 0.97), ("EXPIRY", 0.9)])
        self.photo(plate_text="", run=False, size=(1000, 750))

    def run_text(self, text, shown=""):
        self.say("/cancel")
        eng = self.p.approvals.engine                     # a waiting draft is cancelled by its number only
        for n, rec in eng.store.read()["passes"].items():
            if rec["state"] == E.AWAIT_PROCEED:
                self.say(f"NO {n}")
        self.photo(run=False, size=(900, 700))
        if shown:
            self.licence(shown)
        mark = self.mark()
        self.say(text)
        self.settle()
        return [m for f, m in self.transcript(start=mark) if f], self.texts(start=mark)


class TestNeverThePlateDriverUnasked(_Table, SmartChat):
    def test_table(self):                                                # fourth review
        bad = []
        for reader in ("nothing", "right", "photo"):
            for text, who in TABLE:
                self.reader.name = {"nothing": "", "right": who, "photo": "Alpha Tester"}[reader]
                self.reader.source = "text" if reader == "right" else "licence"
                passes, said = self.run_text(text)
                if any("ALPHA TESTER" in c or not who or who.upper() not in c for c in passes) or not (passes or said):
                    bad.append((reader, text))
        self.assertEqual(bad, [], f"{len(bad)} bad")

    def test_quiet_cases_stay_quiet(self):
        self.reader.name = ""
        for text in QUIET:
            passes, said = self.run_text(text)
            self.assertTrue(passes and "ALPHA TESTER" in passes[-1], (text, said))
            self.assertNotIn("Confirm the driver", str(said), text)

    def test_a_name_typed_or_confirmed_clears_the_flag(self):
        for d in ({"unread_driver": True, "driver": "Bravo Sample"},):
            d.update(photos=[], texts=[], material=_M)
            self.p.flow._build_smart("k", d, lambda t: None, lambda *a: {}, "en")
            self.assertNotIn("unread_driver", d)


class TestNeverThePlateDriverUnaskedOldFlow(_Table, FlowCase):
    def test_table(self):
        bad = []
        for reader in ("nothing", "right", "photo"):
            for text, who in TABLE:
                shown = {"nothing": "", "right": "Bravo Sample" if who == _B else "", "photo": "Alpha Tester"}[reader]
                if reader == "right" and not shown:
                    continue                                  # a licence prints Latin letters only
                passes, said = self.run_text("gate pass, " + text, shown)
                if any("ALPHA TESTER" in c or not who or who.upper() not in c for c in passes) or not (passes or said):
                    bad.append((reader, text))
        self.assertEqual(bad, [], f"{len(bad)} bad")

    def test_quiet_cases_stay_quiet(self):
        for text in QUIET:
            passes, said = self.run_text("gate pass, " + text)
            self.assertTrue(passes and "ALPHA TESTER" in passes[-1], (text, said))
            self.assertNotIn("Confirm the driver", str(said), text)


class TestPhoneWordsAndLoad(unittest.TestCase):
    def test_a_document_number_is_not_the_drivers_phone(self):           # fourth review 3
        for ref in ("DO no 1234567", "serial no 1234567", "delivery note no. 20261224", "PO number 4500012345",
                    "مولد رقم 1234567"):
            got = F.split_text(f"driver Alpha Tester, {_P}, {ref}")
            self.assertEqual(got["contact"], "", ref)
            self.assertIn(ref.split()[-1], got["material"], ref)
        got = F.split_text(f"driver Alpha Tester, DO no 1234567, mobile 0500000002, {_P}")
        self.assertEqual(got["contact"], "0500000002")

    def test_the_load_after_a_name_stays_material(self):                 # fourth review 5
        got = F.split_text(f"driver Alpha Tester cement 20 bags {_P}, 2 compressors")
        self.assertIn("cement 20 bags", got["material"])
