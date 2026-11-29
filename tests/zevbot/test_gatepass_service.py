"""Gate pass engine flow: statuses, expiry policy, photo-id safety, atomic writes, ledger (synthetic)."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from zevbot.gatepass import ledger as L
from zevbot.gatepass import service as S
from zevbot.gatepass import rules
from tests.fixtures.gatepass_synthetic import CONTACTS, KEY, OTHER_KEY, GatepassEnv, UnavailableOCR

ITEMS = [{"name": "ledger 1.7", "quantity": "680"}]


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.env = GatepassEnv()
        self.svc = self.env.service()

    def tearDown(self):
        self.env.close()

    def drafts(self, key=KEY):
        d = self.env.out_dir / key
        return sorted(p.name for p in d.glob("*")) if d.exists() else []

    def assertHouseStyle(self, res):
        disp = res["display"]
        self.assertTrue(disp)
        self.assertNotIn("**", disp)
        for code in ("draft_ready", "needs_input", "not_found", "ambiguous", "material_exit", "gate_access", "None"):
            self.assertNotIn(code, disp)
        self.assertFalse(rules.contains_banned(disp))
        blob = json.dumps(res)
        for c in CONTACTS:
            self.assertNotIn(c, blob)                                       # contact never in a tool result


class TestStatuses(ServiceCase):
    def test_draft_ready_by_plate_text(self):
        res = self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["draft_id"], "GP-500000")
        self.assertEqual(res["missing"], [])
        self.assertIn("Unsigned draft. Nothing has been sent.", res["display"])
        self.assertTrue(res["display"].startswith("*Material Exit Pass draft ready*"))
        self.assertFalse(res["summary"]["signed"])
        self.assertHouseStyle(res)
        self.assertEqual(self.drafts(), ["GP-500000.json", "GP-500000.pdf"])

    def test_plate_read_from_photo_with_ocr_confusion(self):
        self.env.ocr.register(self.env.photo("truck_sharp.jpg"), [("DUBAI", 0.9), ("Z 9OOO1", 0.9)])
        res = self.svc.prepare({"photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(res["summary"]["driver"], "ALPHA TESTER")
        self.assertIn("plate read from the photo", res["evidence"])

    def test_name_with_photo_plate(self):
        self.env.ocr.register(self.env.photo("truck_sharp.jpg"), [("SHARJAH 7 90002", 0.9), ("050 000 0000", 0.9)])
        res = self.svc.prepare({"driver_name": "bravo sample", "photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY)
        self.assertEqual((res["status"], res["summary"]["driver"]), ("draft_ready", "BRAVO SAMPLE"))  # name picks
        self.assertIn("plate read from the photo", res["evidence"])
        res = self.svc.prepare({"driver_name": "delta example", "photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY)
        # a strong plate-shaped read of ANOTHER driver's registered plate: never the named driver's register plate silently
        self.assertEqual((res["status"], res["missing"]), ("needs_input", ["plate check"]))
        self.assertEqual(res["evidence"][0], "register:DUBAI-90003")
        self.env.ocr.register(self.env.photo("truck_sharp.jpg"), [("SHARJAH 7 90002", 0.6)])      # a faint read: a visible note
        res = self.svc.prepare({"driver_name": "delta example", "photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY)
        self.assertEqual((res["status"], res["summary"]["plate"]), ("draft_ready", "DUBAI-90003"))
        self.assertIn("Please check: a plate on the photos belongs to another driver, confirm the truck", res["warnings"])

    def test_needs_input(self):
        res = self.svc.prepare({"items": []}, KEY)
        self.assertEqual(res["status"], "needs_input")
        self.assertEqual(res["missing"], ["plate or driver name", "material items"])
        self.assertEqual(res["display"], "🚚 Which plate or driver?\n📦 What material and quantity?")
        res = self.svc.prepare({"driver_name": "alpha tester"}, KEY)
        self.assertEqual((res["status"], res["missing"]), ("needs_input", ["material items"]))
        self.assertHouseStyle(res)
        self.assertEqual(self.drafts(), [])                                  # nothing built, no number used

    def test_not_found_with_candidates(self):
        res = self.svc.prepare({"plate": "DUBAI Z 90011", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "not_found")
        self.assertEqual(res["candidates"][0]["name"], "ALPHA TESTER")
        self.assertIn("No driver found for plate DUBAI-Z-90011", res["display"])
        self.assertIn("👤 Which driver?", res["display"])
        self.assertHouseStyle(res)

    def test_ocr_plate_not_in_registry(self):
        self.env.ocr.register(self.env.photo("truck_sharp.jpg"), [("DUBAI Q 77777", 0.95)])
        res = self.svc.prepare({"photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY)
        self.assertEqual((res["status"], res["missing"]), ("not_found", ["driver name"]))

    def test_ambiguous(self):
        res = self.svc.prepare({"plate": "DUBAI K 90006", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "ambiguous")
        self.assertEqual(res["display"], res["question"])
        self.assertHouseStyle(res)
        res = self.svc.prepare({"plate": "90003", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "ambiguous")
        self.assertEqual(self.drafts(), [])

    def test_shared_plate_builds_for_latest_without_question(self):
        res = self.svc.prepare({"plate": "SHARJAH 7 90002", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "draft_ready")
        self.assertEqual(res["summary"]["driver"], "CHARLIE DEMO")
        self.assertIn("This plate is shared with another driver: confirm today's driver", res["warnings"])
        self.assertNotIn("BRAVO", json.dumps(res["warnings"]))               # raw flag text never shown

    def test_ocr_unavailable_asks_for_plate(self):
        svc = self.env.service(ocr_engine=UnavailableOCR())
        res = svc.prepare({"photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "needs_input")
        self.assertIn("Could not read the plate from the photos", res["warnings"])

    def test_registry_unreadable_is_blocked_without_details(self):
        (self.env.registry_dir / "drivers.json").write_text("{", encoding="utf-8")
        res = self.env.service().prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "blocked")
        self.assertNotIn(str(self.env.root), res["display"])

    def test_pass_type_access_words_route_to_access_pass(self):
        res = self.svc.prepare({"plate": "DXB Z 90001", "pass_type": "access pass please"}, KEY)
        self.assertEqual((res["status"], res["pass_type"], res["tool"]), ("draft_ready", "gate_access", "access_pass_prepare"))
        res = self.svc.prepare({"plate": "DXB Z 90001", "pass_type": "access pass", "items": ITEMS}, KEY)
        self.assertEqual(res["pass_type"], "material_exit")                   # something is leaving

    def test_access_pass_missing_cards_asks(self):
        res = self.svc.access_prepare({"plate": "DUBAI Q 90005"}, KEY)
        self.assertEqual(res["status"], "needs_input")
        self.assertEqual(res["missing"], ["driving licence card", "vehicle licence card"])

    def test_status_lists_only_own_drafts(self):
        self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        self.svc.prepare({"plate": "AJMAN B 90004", "items": ITEMS}, KEY)
        st = self.svc.status(KEY)
        self.assertEqual([d["draft_id"] for d in st["drafts"]], ["GP-500001", "GP-500000"])
        self.assertIn("*Your recent pass drafts (2)*", st["display"])
        self.assertEqual(self.svc.status(OTHER_KEY)["status"], "empty")
        self.assertEqual(self.svc.status("../" + KEY)["status"], "blocked")


class TestDraftLine(ServiceCase):
    """'Nothing has been sent' only when nothing is: with approvals on the pilot sends the Material Exit draft."""

    def svc_with(self, approvals):
        from zevbot.gatepass.service import GatepassService
        from tests.fixtures.gatepass_synthetic import TODAY
        cfg = {**self.env.cfg, "approvals": approvals}
        return GatepassService(cfg, ocr_engine=self.env.ocr, today=lambda: TODAY, clock=lambda: 1_800_000_000.0)

    def test_approvals_off_keeps_old_line(self):
        res = self.svc_with({"enabled": False}).prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        self.assertTrue(res["display"].endswith(S.UNSIGNED_LINE))
        self.assertNotIn("CM/RE", res["display"])

    def test_approvals_on_material_exit_says_not_sent_to_approvers(self):
        res = self.svc_with({"enabled": True}).prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "draft_ready")
        self.assertTrue(res["display"].endswith(S.APPROVAL_LINE))
        self.assertNotIn("Nothing has been sent", res["display"])
        self.assertHouseStyle(res)

    def test_approvals_on_access_pass_is_not_handed_off(self):
        res = self.svc_with({"enabled": True}).access_prepare({"driver_name": "alpha tester"}, KEY)
        self.assertEqual(res["status"], "draft_ready")
        self.assertTrue(res["display"].endswith(S.UNSIGNED_LINE))


class TestExpiryPolicy(ServiceCase):
    def test_expired_licence_warns_by_default(self):
        res = self.svc.prepare({"driver_name": "foxtrot expired", "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "draft_ready")
        self.assertEqual(res["warnings"][0], "WARNING: driving licence expired on 1 Jan 2026")
        self.assertIn("WARNING: driving licence expired on 1 Jan 2026", res["display"])
        self.assertIn("WARNING: driving licence expired on 1 Jan 2026", res["summary"]["warnings"])
        self.assertIn("Vehicle registration expires on 15 Nov 2026", res["warnings"])

    def test_block_policy(self):
        env = GatepassEnv(expired_policy="block")
        try:
            res = env.service().prepare({"driver_name": "foxtrot expired", "items": ITEMS}, KEY)
            self.assertEqual(res["status"], "blocked")
            self.assertIsNone(res["draft_id"])
            self.assertIn("WARNING: driving licence expired on 1 Jan 2026", res["display"])
            self.assertFalse((env.out_dir / KEY).exists() and any((env.out_dir / KEY).iterdir()))
            self.assertFalse(env.ledger_path.exists())                       # no number consumed
            self.assertEqual(env.service().prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)["status"], "draft_ready")
        finally:
            env.close()


class TestPhotoSafety(ServiceCase):
    def test_traversal_and_paths_rejected(self):
        for bad in ("../" + OTHER_KEY + "/theirs.jpg", "..\\x.jpg", "/etc/x.jpg", "C:\\x.jpg", "C:x.jpg",
                    "sub/x.jpg", "..", "theirs.jpg", "truck_sharp.exe", "", ".hidden.jpg"):
            res = self.svc.prepare({"plate": "DXB Z 90001", "photo_ids": [bad], "items": ITEMS}, KEY)
            self.assertEqual(res["status"], "blocked", bad)
            self.assertEqual(res["display"], "*Pass not prepared*\nI can only use the photos sent in this chat.")
        self.assertEqual(self.drafts(), [])

    def test_attachment_list_restricts_ids(self):
        res = self.svc.prepare({"plate": "DXB Z 90001", "photo_ids": ["truck_sharp.jpg"], "items": ITEMS}, KEY,
                               attachments=["extra1.jpg"])
        self.assertEqual(res["status"], "blocked")
        res = self.svc.prepare({"plate": "DXB Z 90001", "photo_ids": ["extra1.jpg"], "items": ITEMS}, KEY,
                               attachments=["extra1.jpg"])
        self.assertEqual(res["status"], "draft_ready")

    def test_bad_requester_key(self):
        for key in ("", "A" * 32, "../" + KEY, KEY + "x", None):
            res = self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, key)
            self.assertEqual(res["status"], "blocked", key)

    def test_photos_not_modified(self):
        names = ["truck_sharp.jpg", "truck_blurry.jpg", "truck_sharp_again.jpg", "extra1.jpg", "extra2.jpg",
                 "extra3.jpg", "extra4.jpg", "card_photo.jpg"]
        before = {n: (rules.sha256_file(self.env.photo(n)), self.env.photo(n).stat().st_mtime_ns) for n in names}
        listing = sorted(os.listdir(self.env.work_dir / KEY))
        res = self.svc.prepare({"plate": "DXB Z 90001", "photo_ids": names, "items": ITEMS}, KEY)
        self.assertEqual(res["status"], "draft_ready")
        after = {n: (rules.sha256_file(self.env.photo(n)), self.env.photo(n).stat().st_mtime_ns) for n in names}
        self.assertEqual(before, after)
        self.assertEqual(listing, sorted(os.listdir(self.env.work_dir / KEY)))   # nothing created or duplicated
        self.assertIn("2 photo(s) did not fit on the pass (1 on page 1, 3 on page 2)", res["warnings"])


class TestAtomicWrite(ServiceCase):
    def test_failed_replace_leaves_no_file(self):
        real = os.replace

        def boom(src, dst):
            if str(dst).endswith(".pdf"):
                raise OSError("disk full")
            return real(src, dst)
        with mock.patch("zevbot.gatepass.ledger.os.replace", side_effect=boom):
            with self.assertRaises(OSError):
                self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        self.assertEqual(self.drafts(), [])                                  # no partial PDF, no temp file left

    def test_success_leaves_no_temp_files(self):
        self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
        leftovers = [p for p in self.env.root.rglob("*") if p.name.endswith(".tmp") or p.name.endswith(".lock")]
        self.assertEqual(leftovers, [])


class TestLedger(ServiceCase):
    def test_numbers_in_reserved_range(self):
        ids = [self.svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)["draft_id"] for _ in range(3)]
        self.assertEqual(ids, ["GP-500000", "GP-500001", "GP-500002"])
        data = json.loads(self.env.ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(data["range"], {"first": 500000, "last": 500099})
        self.assertEqual([x["requester"] for x in data["issued"]], [KEY] * 3)

    def test_range_used_up_blocks(self):
        lg = L.Ledger(self.env.root / "l.json", 10, 11)
        self.assertEqual([lg.reserve(KEY, "material_exit"), lg.reserve(KEY, "material_exit")], [10, 11])
        with self.assertRaisesRegex(L.LedgerError, "used up"):
            lg.reserve(KEY, "material_exit")
        env = GatepassEnv(number_block=1)
        try:
            svc = env.service()
            self.assertEqual(svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)["status"], "draft_ready")
            res = svc.prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
            self.assertEqual(res["status"], "blocked")
            self.assertIn("Pass numbering", res["display"])
        finally:
            env.close()

    def test_default_continues_after_legacy_counter_with_reserve(self):
        s = {"number_start": None, "legacy_counter_last": 4100, "legacy_reserve": 1000, "number_block": 50}
        self.assertEqual(L.number_range(s), (5101, 5150))
        self.assertEqual(L.number_range({**s, "legacy_reserve": 0}), (4101, 4150))
        old = {"number_start": None, "ava_counter_last": 4100, "ava_reserve": 10, "number_block": 50}   # legacy key names
        self.assertEqual(L.number_range(old), (4111, 4160))
        self.assertEqual(L.number_range({**s, "number_start": 9000}), (9000, 9049))
        with self.assertRaisesRegex(L.LedgerError, "not configured"):
            L.number_range({"number_start": None, "legacy_counter_last": None, "number_block": 5})

    def test_two_ledgers_on_one_file_never_clash(self):
        p = self.env.root / "shared.json"
        a, b = L.Ledger(p, 100, 199), L.Ledger(p, 100, 199)
        got = [a.reserve(KEY, "x"), b.reserve(OTHER_KEY, "x"), a.reserve(KEY, "x")]
        self.assertEqual(got, [100, 101, 102])

    def test_range_moved_up_starts_at_new_first(self):
        p = self.env.root / "moved.json"
        L.Ledger(p, 100, 199).reserve(KEY, "x")
        self.assertEqual(L.Ledger(p, 300, 399).reserve(KEY, "x"), 300)

    def test_numbering_not_configured_is_blocked(self):
        env = GatepassEnv(number_start=None)
        try:
            res = env.service().prepare({"plate": "DXB Z 90001", "items": ITEMS}, KEY)
            self.assertEqual(res["status"], "blocked")
        finally:
            env.close()


if __name__ == "__main__":
    unittest.main()
