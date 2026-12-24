"""Audit 23 Dec, gate pass mediums: photos past the reading limit (M15), a renewed licence (M14). Synthetic only."""
from __future__ import annotations

import unittest
from datetime import date

from zevbot.gatepass import flow as F
from zevbot.gatepass import smartread as SR
from tests.zevbot.test_gp_draft_first import PHOTOS, ServiceCase, draft
from tests.fixtures.gatepass_synthetic import KEY, card_image, truck_photo


class PhotosPastTheReadingLimit(ServiceCase):
    def many(self, n):
        names = []
        for i in range(n):
            name = f"m{i + 1:02d}.jpg"
            truck_photo(self.env.work_dir / KEY / name, (900 + i, 700), sharp=i >= SR.MAX_PHOTOS, seed=200 + i)
            names.append(name)
        return names

    def test_m15_an_unread_photo_is_never_printed_and_is_named(self):
        names = self.many(16)
        d = draft(photos=[{"index": i, "kind": "truck", "faces": []} for i in range(1, SR.MAX_PHOTOS + 1)])
        res = self.svc.prepare({"photo_ids": names}, KEY, draft=d)
        self.assertEqual(res["status"], "draft_ready", res)
        photos = res["summary"]["photos"]
        printed = [photos["page1"], *photos["page2"]]
        self.assertTrue(set(printed) <= set(names[:SR.MAX_PHOTOS]), printed)
        self.assertEqual(res["smart"]["unread"], [13, 14, 15, 16])

    def test_m15_the_card_tells_the_sender_which_were_left_out(self):
        card = F.draft_card("en", "4", "TEST-4", {"plate": "P", "items": ["x"], "unread": [13, 14]})
        self.assertIn("Photos 13, 14 were not read and are left out", card)

    def test_m15_nothing_is_said_when_every_photo_was_read(self):
        res = self.svc.prepare({"photo_ids": PHOTOS}, KEY, draft=draft())
        self.assertEqual(res["smart"]["unread"], [])


class PhotosPastTheStoreLimit(unittest.TestCase):
    def test_m15_photos_past_sixteen_are_counted_not_silently_dropped(self):
        d = {"photos": [f"p{i}" for i in range(15)]}
        F._add_photos(d, ["a", "b", "c"])
        F._add_photos(d, ["e"])
        self.assertEqual((len(d["photos"]), d["dropped_photos"]), (16, 3))


class PositionsAfterARemoval(unittest.TestCase):
    """After "remove photo N" the places of the left-out photos are not known any more: the card names none of them."""

    def rows(self, d):
        info = {"plate": "P", "items": ["x"], "unread": []}
        F._say_unread(d, info)
        return F.draft_card("en", "4", "TEST-4", info)

    def test_m15_positions_are_named_until_a_photo_is_removed(self):
        d = {"photos": [f"p{i}" for i in range(16)]}
        F._add_photos(d, ["a", "b"])
        self.assertIn("Photos 17, 18 were not read and are left out", self.rows(d))

    def test_m15_after_a_removal_no_position_is_named(self):
        d = {"photos": [f"p{i}" for i in range(16)]}
        F._add_photos(d, ["a", "b"])
        self.assertTrue(F.GatepassFlow._remove_photo(d, 3))
        for _ in range(2):                                    # before and after the two are sent again
            card = self.rows(d)
            self.assertIn("Photos over the limit of 16 were not read", card)
            self.assertNotIn("17", card)
            F._add_photos(d, ["a2", "b2"])


class ARenewedVehicleLicence(ServiceCase):
    """M14: the register holds FOXTROT's vehicle licence as expired (15/11/2026 is before today in this class)."""

    def setUp(self):
        super().setUp()
        self.svc = self.env.service(today=lambda: date(2026, 12, 1))

    def pass_with(self, card_plate="90004", expiry="15/11/2027"):
        w = self.env.work_dir / KEY
        card_image(w / "new_vl.jpg", "NEW MULKIYA", size=(1100, 700))
        self.env.ocr.register(w / "new_vl.jpg", [("VEHICLE LICENCE", 0.95), (f"Traffic Plate No. B {card_plate}", 0.95),
                                                 (f"Reg. Expiry {expiry}", 0.95)])
        d = draft(plate=("AJMAN", "B", "90004"), driver=("", "none"), expiry={"mulkiya": expiry},
                  photos=[{"index": 1, "kind": "truck", "faces": []}, {"index": 2, "kind": "mulkiya", "faces": ["vl_front"]}])
        res = self.svc.prepare({"photo_ids": ["truck_sharp.jpg", "new_vl.jpg"], "driver_name": "FOXTROT EXPIRED"}, KEY,
                               draft=d)
        self.assertEqual(res["status"], "draft_ready", res)
        return [x for x in self.sidecar(res)["warnings"] if "vehicle" in x.lower() and "expired" in x]

    def test_m14_a_newer_valid_licence_of_the_same_vehicle_clears_the_expiry(self):
        self.assertEqual(self.pass_with(), [])

    def test_m14_the_card_of_another_vehicle_does_not(self):
        self.assertTrue(self.pass_with(card_plate="11111"))

    def test_m14_a_new_photo_of_an_expired_licence_does_not(self):
        self.assertTrue(self.pass_with(expiry="20/11/2026"))
