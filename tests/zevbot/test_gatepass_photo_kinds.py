"""Photo selection for the pass (owner's live test 12 Nov): plate close-ups and the requester's own card snaps are
read (plate / matching) but never put on the pass as truck / load photos; a card face missing from the registry
is filled from a card snap; the best load photos fill the slots, the rest are dropped silently (log only)."""
import json
import unittest
from pathlib import Path

from zevbot.gatepass import ocr, rules
from zevbot.gatepass.service import _fill_missing_faces

from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, event
from tests.fixtures.gatepass_synthetic import truck_photo

CARD_LINES = [("UNITED ARAB EMIRATES", 0.95), ("DRIVING LICENSE", 0.95), ("Name: SYNTHETIC DRIVER", 0.9)]


class TestPlanAndOcrHelpers(unittest.TestCase):
    def test_plan_excludes_cards_and_plate_closeups(self):
        ps = [{"id": "plate", "sha256": "a", "score": 99, "plate_closeup": True},
              {"id": "card", "sha256": "b", "score": 98, "card": True},
              *[{"id": f"load{i}", "sha256": f"l{i}", "score": 50 - i} for i in range(6)]]
        plan = rules.plan_photos(ps)
        self.assertEqual(plan["page1"], "load0")
        self.assertEqual(plan["page2"], ["load1", "load2", "load3"])
        self.assertEqual(plan["plate_closeups"], ["plate"])
        self.assertEqual(plan["cards"], ["card"])
        self.assertEqual(plan["unused"], ["load4", "load5"])

    def test_only_plate_closeups_still_give_a_page1_photo(self):
        plan = rules.plan_photos([{"id": "p1", "sha256": "a", "score": 1, "plate_closeup": True},
                                  {"id": "p2", "sha256": "b", "score": 2, "plate_closeup": True}])
        self.assertEqual((plan["page1"], plan["page2"], plan["plate_closeups"]), ("p1", [], ["p2"]))

    def test_plate_closeup_share_and_card_kinds(self):
        plate = [{"text": "90001", "confidence": 0.9, "box": [10, 10, 300, 80]}]
        self.assertTrue(ocr.is_plate_closeup(plate, 600))
        self.assertFalse(ocr.is_plate_closeup(plate, 4000))
        ln = lambda t: {"text": t, "confidence": 0.9}   # noqa: E731
        self.assertEqual(ocr.card_kind([ln("DRIVING LICENSE")]), "dl")
        self.assertEqual(ocr.card_kind([ln("Vehicle License"), ln("MULKIYA")]), "vl")
        self.assertEqual(ocr.card_kind([ln("784-1990-1234567-1")]), "eid")
        self.assertTrue(ocr.looks_like_card([ln("ID 784-1990-1234567-1")]))     # an EID number alone is a card

    def test_missing_faces_filled_from_snaps_stored_never_replaced(self):
        stored = {"dl_front": Path("s_dl_front"), "eid_front": Path("s_eid")}
        out, used = _fill_missing_faces(stored, [(frozenset({"dl_front"}), Path("snap_dl")),
                                                 (frozenset({"dl_back"}), Path("snap_dl_back")),
                                                 (frozenset({"vl_front"}), Path("snap_vl")), (frozenset(), Path("x"))])
        self.assertEqual(out["dl_front"], Path("s_dl_front"))
        self.assertEqual(out["dl_back"], Path("snap_dl_back"))
        self.assertEqual(out["vl_front"], Path("snap_vl"))
        self.assertEqual(used, 2)


class TestPhotoKindsInTheFlow(FlowCase):
    def snap(self, lines, size, n):
        self.ensure_mode(OWNER)
        mid = f"K{n}"
        path = self.tmp / "src" / f"kind{n}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        truck_photo(path, size, sharp=True, seed=200 + n)
        if lines:
            self.gp.ocr.register(path, lines)
        self.mstub.add(mid, OWNER, path.read_bytes(), "image/jpeg", "image", f"kind_{n}.jpg")
        self.p.intake(event(chat=OWNER, mid=mid, media="image", content="", ts=self.clock.t - 1))

    def test_album_with_plate_closeup_card_snap_and_many_load_photos(self):
        self.snap([("90001", 0.97)], (1600, 1200), 1)          # truck photo, plate readable but small
        self.snap([("90001", 0.97)], (520, 300), 2)            # plate close-up
        self.snap(CARD_LINES, (856, 540), 3)                   # the requester's snap of a licence card
        for n in range(4, 10):                                 # six load photos
            self.snap(None, (1400 - 30 * n, 1000 - 20 * n), n)
        self.p.intake(event(chat=OWNER, mid="KT", content="Wood, 5 logs", ts=self.clock.t - 1))
        self.settle()
        pdfs = [f for f, _ in self.transcript(OWNER) if f.endswith(".pdf")]
        self.assertEqual(len(pdfs), 1)
        side = json.loads((self.gp.out_dir / self.model.sender_key(OWNER) / "TEST-4.json").read_text(encoding="utf-8"))
        photos = side["photos"]
        on_pass = [photos["page1"], *photos["page2"]]
        self.assertEqual(len(on_pass), 4)
        self.assertEqual(len(photos["plate_closeups"]), 1)
        self.assertEqual(len(photos["cards"]), 1)
        self.assertFalse(set(on_pass) & set(photos["plate_closeups"] + photos["cards"]))
        self.assertEqual(len(photos["unused"]), 3)             # 7 truck/load photos, 4 slots: best 4 used
        self.assertNotIn("did not fit", " ".join(self.texts(OWNER)))   # dropped silently (log only)
        self.assertEqual(side["plate"].replace(" ", "-").split("-")[-1], "90001")
