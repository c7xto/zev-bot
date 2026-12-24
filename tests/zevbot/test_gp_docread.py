"""The document reader (owner, GP-1101: "the AI reads every document, every ID, understands it properly and then
prepares"): strict schema + validation + one retry, parallel reads, the cross-checks, and who sees what (approver
only for mismatches, the requester at most one friendly ask). Fake backends, synthetic values only."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path

from zevbot.approvals import engine as E
from zevbot.approvals.engine import Engine
from zevbot.gatepass import docread as D

from tests.fixtures.approvals_synthetic import CM, OWNER2, Env, at


def read(kind="truck", faces=(), unreadable=(), **f):
    out = {"kind": kind, "faces": list(faces), "unreadable": list(unreadable), **{k: "" for k in D.FIELDS}}
    out.update(f)
    return out


TRUCK = read("truck", plate_emirate="AJMAN", plate_code="B", plate_number="90001")
MULKIYA = read("mulkiya", ("vl_front", "vl_back"), plate_emirate="AJMAN", plate_code="B", plate_number="90001",
               mulkiya_owner="SYNTHETIC LEASING LLC", mulkiya_expiry="28/06/2027")
LICENCE = read("driving_licence", ("dl_front",), licence_name="ALPHA BRAVO TESTER", licence_number="123456",
               licence_expiry="29/10/2029")
EID = read("emirates_id", ("eid_front",), eid_name="Alpha Bravo Tester", eid_number="784-1990-1234567-1",
           eid_expiry="25/02/2027")
TODAY = date(2026, 11, 20)


def _file(folder: Path, i) -> Path:
    p = folder / f"photo{i}.jpg"
    p.write_bytes(f"synthetic photo {i}".encode())
    return p


class TestSchema(unittest.TestCase):
    def test_a_good_answer_is_kept_and_cleaned(self):
        got = D.validate({**LICENCE, "licence_name": "  ALPHA   BRAVO TESTER "})
        self.assertEqual(got["licence_name"], "ALPHA BRAVO TESTER")
        self.assertEqual(got["faces"], ["dl_front"])

    def test_not_the_schema_is_none_so_the_call_is_retried(self):
        self.assertIsNone(D.validate(None))
        self.assertIsNone(D.validate({**TRUCK, "kind": "lorry"}))
        self.assertIsNone(D.validate({**LICENCE, "faces": ["dl_side"]}))
        self.assertIsNone(D.validate({**LICENCE, "licence_name": 7}))

    def test_a_field_that_does_not_look_right_is_emptied_never_trusted(self):
        got = D.validate({**EID, "eid_number": "123", "eid_expiry": "soon", "plate_emirate": "ATLANTIS",
                          "plate_number": "AB12"})
        self.assertEqual((got["eid_number"], got["eid_expiry"], got["plate_emirate"], got["plate_number"]),
                         ("", "", "", ""))

    def test_dates_in_both_card_styles(self):
        self.assertEqual(D.parse_date("29-10-2029"), date(2029, 10, 29))
        self.assertEqual(D.parse_date("28-JUN-27"), date(2027, 6, 28))
        self.assertIsNone(D.parse_date("31/02/2027"))


class TestReader(unittest.TestCase):
    def test_one_retry_on_an_invalid_answer_then_none(self):
        calls = []

        def call(prompt, path, seed):
            calls.append(seed)
            return {"kind": "nonsense"} if len(calls) == 1 else LICENCE
        self.assertEqual(D.DocReader(call).read(Path("x"))["faces"], ["dl_front"])
        self.assertEqual(calls, [7, 8])                               # retried once, with another seed
        self.assertIsNone(D.DocReader(lambda *a: {"kind": "x"}).read(Path("x")))

    def test_a_backend_failure_is_none_never_an_error(self):
        def boom(*a):
            raise TimeoutError
        self.assertEqual(D.DocReader(boom).read_all([("p1", Path("x"))]), {"p1": None})

    def test_photos_are_read_in_parallel(self):
        live, peak, lock = [0], [0], threading.Lock()

        def call(prompt, path, seed):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.05)
            with lock:
                live[0] -= 1
            return TRUCK
        with tempfile.TemporaryDirectory() as t:
            out = D.DocReader(call, workers=4).read_all([(f"p{i}", _file(Path(t), i)) for i in range(8)])
        self.assertEqual(len(out), 8)
        self.assertGreater(peak[0], 1)

    def test_on_by_default_with_the_subscription_cli_off_without_it_or_when_switched_off(self):
        fn = lambda prompt, path, model=None, timeout_s=None: LICENCE    # noqa: E731
        self.assertIsNotNone(D.make_reader({}, fn))
        self.assertIsNone(D.make_reader({}, None))                     # never a local call nobody configured
        self.assertIsNone(D.make_reader({"gatepass": {"doc_read": False}}, fn))
        self.assertIsNotNone(D.make_reader({"gatepass": {"doc_read": {"engine": "local"}}}, None))


class TestCrossCheck(unittest.TestCase):
    def test_everything_agrees_no_note_and_the_fields_are_merged(self):
        cc = D.crosscheck({"t": TRUCK, "m": MULKIYA, "l": LICENCE, "e": EID}, TODAY, "AJMAN-B-90001")
        self.assertEqual((cc["review"], cc["ask"]), ([], ""))
        self.assertEqual(cc["fields"]["plate_number"], "90001")
        self.assertEqual(cc["fields"]["licence_number"], "123456")
        self.assertEqual(cc["faces"]["m"], ["vl_front", "vl_back"])

    def test_truck_plate_vs_mulkiya(self):
        cc = D.crosscheck({"t": {**TRUCK, "plate_number": "90002"}, "m": MULKIYA}, TODAY)
        self.assertEqual(len(cc["review"]), 1)
        self.assertIn("does not match the mulkiya plate", cc["review"][0])
        self.assertTrue(cc["review"][0].startswith("Review:"))

    def test_the_name_on_the_id_vs_the_licence(self):
        cc = D.crosscheck({"l": LICENCE, "e": {**EID, "eid_name": "Charlie Delta Echo"}}, TODAY)
        self.assertEqual(cc["review"], ["Review: the name on the Emirates ID and on the driving licence differ"])
        self.assertTrue(D.names_agree("SAMIULLAH ATTA MUHAMMAD", "Sami Ullah Atta Muhammad"))   # spacing differs

    def test_expired_documents(self):
        cc = D.crosscheck({"e": {**EID, "eid_expiry": "01/11/2026"}, "m": {**MULKIYA, "mulkiya_expiry": "28-JUN-26"}},
                          TODAY)
        self.assertEqual(cc["review"], ["Review: the Emirates ID expired on 01/11/2026",
                                        "Review: the vehicle licence (mulkiya) expired on 28/06/2026"])

    def test_a_document_sent_but_unreadable_is_one_friendly_ask(self):
        cc = D.crosscheck({"l": read("driving_licence", ("dl_back",), ("dl_back",)), "t": TRUCK}, TODAY)
        self.assertEqual(cc["ask"], "Please send a clearer photo of the driving licence (back).")
        cc = D.crosscheck({"l": read("driving_licence", ("dl_back",), ("dl_back",)),
                           "l2": read("driving_licence", ("dl_back",))}, TODAY)
        self.assertEqual(cc["ask"], "")                               # another photo of that face is readable


class TestWhoSeesWhat(unittest.TestCase):
    def test_review_notes_go_to_the_approver_only_the_ask_to_the_requester(self):
        env = Env()                                     # live mode: a real (Arabic) CM
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(1, "k1", warnings=["Review: truck plate AJMAN B 90002 does not match the mulkiya plate AJMAN B 90001",
                                     "Please send a clearer photo of the driving licence (back).",
                                     "New vehicle (not in the register yet)"])
        created = e.create_pass(1, OWNER2, "k1", lang="en", now=at(0))[0]["text"]
        self.assertIn("⚠️ Please send a clearer photo of the driving licence (back).", created)
        self.assertNotIn("mulkiya", created)                           # never a mismatch in the requester's chat
        self.assertNotIn("register", created)
        _, acts = e.handle(OWNER2, "YES", "a", at(1), now=at(1), role="owner")
        ask = [a for a in acts if a["to"] == CM][0]["text"]
        self.assertIn("🔎 لوحة الشاحنة AJMAN B 90002 لا تطابق لوحة الملكية AJMAN B 90001", ask)   # an Arabic CM: Arabic
        self.assertNotIn("does not match", ask)
        self.assertNotIn("clearer photo", ask)
        self.assertEqual(e.store.get("1")["state"], E.AWAIT_CM)


if __name__ == "__main__":
    unittest.main()


class TestReadBeforeTheDraft(unittest.TestCase):
    """The service reads every photo first; the read decides card vs truck photo and the face, and its cross-check
    notes land in the draft's warnings (approver 'Review:' notes, never shown to the requester)."""

    def test_the_read_decides_the_photo_and_its_notes_reach_the_draft(self):
        from tests.fixtures.gatepass_synthetic import KEY, GatepassEnv
        env = GatepassEnv()
        self.addCleanup(env.close)
        env.ocr.register(env.photo("truck_sharp.jpg"), [("DUBAI", 0.9), ("Z 9OOO1", 0.92)])
        answers = {"truck_sharp.jpg": {**TRUCK, "plate_emirate": "DUBAI", "plate_code": "Z", "plate_number": "90001"},
                   "extra1.jpg": {**MULKIYA, "plate_emirate": "DUBAI", "plate_code": "Z", "plate_number": "90009"}}
        seen = []

        def call(prompt, path, seed):
            seen.append(Path(path).name)
            return answers.get(Path(path).name, TRUCK)
        svc = env.service()
        svc.doc_reader = D.DocReader(call)
        res = svc.prepare({"photo_ids": ["truck_sharp.jpg", "extra1.jpg"], "items": [{"name": "Wood", "quantity": "5"}]},
                          KEY)
        self.assertEqual(res["status"], "draft_ready", res)
        self.assertEqual(sorted(seen), ["extra1.jpg", "truck_sharp.jpg"])            # every photo read
        self.assertEqual(res["summary"]["photos"]["cards"], ["extra1.jpg"])          # the read made it a mulkiya, not a truck
        self.assertIn("Review: truck plate DUBAI Z 90001 does not match the mulkiya plate DUBAI Z 90009", res["warnings"])
        self.assertNotIn("Review", res["display"])


from tests.zevbot.flow_support import FlowCase  # noqa: E402
from tests.zevbot.gp_texts import PREPARING  # noqa: E402


class TestProgressOnlyWhenSlow(FlowCase):
    """Owner: "Preparing" only when building really takes longer than ~3 s. With the reader on it comes from a timer."""

    def drafts(self):
        return [f for f, _ in self.transcript() if f.endswith(".pdf")]

    def with_reader(self, delay, after):
        from zevbot.gatepass import flow as F
        old = F.PROGRESS_AFTER_S
        F.PROGRESS_AFTER_S = after
        self.addCleanup(setattr, F, "PROGRESS_AFTER_S", old)

        def call(prompt, path, seed):
            time.sleep(delay)
            return {**TRUCK, "plate_emirate": "DUBAI", "plate_code": "Z", "plate_number": "90001"}
        self.svc.doc_reader = D.DocReader(call)

    def test_a_quick_read_is_the_draft_alone(self):
        self.with_reader(0.0, 2.0)
        self.photo(caption="gate pass, Wood 5 logs")
        self.assertEqual(self.texts(), [])                     # no "Preparing": it did not take long
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])

    def test_a_slow_read_says_preparing_once_then_the_draft(self):
        self.with_reader(0.4, 0.05)
        self.photo(caption="gate pass, Wood 5 logs")
        self.assertEqual(self.texts(), [PREPARING])
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])


# ---------------------------------------------------------------- review findings (Opus, release of gp-card-photos)
class TestReviewFindings(unittest.TestCase):
    def test_reads_are_cached_by_photo_so_a_re_prepare_does_not_read_again(self):
        calls = []

        def call(prompt, path, seed):
            calls.append(path)
            return TRUCK
        r = D.DocReader(call)
        with tempfile.TemporaryDirectory() as t:
            a, b = _file(Path(t), 1), _file(Path(t), 2)
            r.read_all([("p1", a), ("p2", b)])
            self.assertTrue(r.cached([("p1", a), ("p2", b)]))
            r.read_all([("x1", a), ("x2", b)])                     # a plate answer / EDIT: the same photos
        self.assertEqual(len(calls), 2)

    def test_no_answer_is_not_retried(self):
        calls = []

        def call(prompt, path, seed):
            calls.append(seed)
            return None                                           # a timeout / backend down in the CLI wrapper
        self.assertIsNone(D.DocReader(call).read(Path("x")))
        self.assertEqual(calls, [7])

    def test_the_whole_read_is_capped_then_ocr_decides(self):
        def slow(prompt, path, seed):
            time.sleep(1.0)
            return TRUCK
        r = D.DocReader(slow, deadline_s=0.1)
        with tempfile.TemporaryDirectory() as t:
            start = time.monotonic()
            out = r.read_all([("p1", _file(Path(t), 1))])
            took = time.monotonic() - start
        self.assertEqual(out, {"p1": None})
        self.assertLess(took, 0.6)

    def test_names_that_share_two_words_but_not_the_middle_one_differ(self):
        self.assertFalse(D.names_agree("MUHAMMAD ALI KHAN", "MUHAMMAD ASIF KHAN"))
        self.assertTrue(D.names_agree("SAMIULLAH ATTA MUHAMMAD", "Sami Ullah Atta Muhammad"))
        self.assertTrue(D.names_agree("SAMI ULLAH ATTA MUHAMMAD", "SAMI ULLAH ATTA MOHAMMAD"))     # one OCR slip

    def test_a_vision_read_expired_licence_holds_the_pass_like_a_register_one(self):
        env = Env()
        self.addCleanup(env.cleanup)
        e = Engine(env.cfg, clock=lambda: at(0))
        env.draft(3, "k1", warnings=["Review: the driving licence expired on 01/11/2026"])
        e.create_pass(3, OWNER2, "k1", lang="en", now=at(0))
        self.assertIn("licence", e.store.get("3")["meta"]["expired"])

    def test_single_common_words_never_make_a_card_face(self):
        from zevbot.gatepass import ocr
        for t in ("GIVE WAY", "AMBULANCE", "OCCUPATIONAL SAFETY", "EMPLOYEES ONLY", "ENG NO 1234", "POLICY NO"):
            lines = [{"text": t, "confidence": 0.9}]
            self.assertEqual(ocr.card_faces(lines), set(), t)
            self.assertFalse(ocr.looks_like_card(lines), t)
        two = [{"text": "Occupation: Driver", "confidence": 0.9}, {"text": "Employer: Synthetic", "confidence": 0.9}]
        self.assertEqual(ocr.card_faces(two), {"eid_back"})        # two phrases of one face still count


class TestVisionPromotesOnly(unittest.TestCase):
    def prepared(self, ocr_lines, vision, items=True):
        from tests.fixtures.gatepass_synthetic import KEY, GatepassEnv
        env = GatepassEnv()
        self.addCleanup(env.close)
        env.ocr.register(env.photo("truck_sharp.jpg"), [("DUBAI", 0.9), ("Z 9OOO1", 0.92)])
        env.ocr.register(env.photo("extra1.jpg"), ocr_lines)
        calls = []

        def call(prompt, path, seed):
            calls.append(Path(path).name)
            return vision if Path(path).name == "extra1.jpg" else {**TRUCK, "plate_emirate": "DUBAI", "plate_code": "Z",
                                                                    "plate_number": "90001"}
        svc = env.service()
        svc.doc_reader = D.DocReader(call)
        args = {"photo_ids": ["truck_sharp.jpg", "extra1.jpg"]}
        if items:
            args["items"] = [{"name": "Wood", "quantity": "5"}]
        return svc.prepare(args, KEY), calls

    def test_vision_cannot_demote_a_card_ocr_read_clearly(self):
        res, _ = self.prepared([("UNITED ARAB EMIRATES", 0.95), ("DRIVING LICENSE", 0.95), ("License No.", 0.9)], TRUCK)
        self.assertEqual(res["summary"]["photos"]["cards"], ["extra1.jpg"])

    def test_vision_demotes_only_when_ocr_is_weak_too(self):
        res, _ = self.prepared([("Drning Linrase", 0.9)], TRUCK)    # a fuzzy face, no keyword: the read decides
        self.assertNotIn("extra1.jpg", res["summary"]["photos"]["cards"])

    def test_vision_promotes_a_photo_ocr_missed(self):
        res, _ = self.prepared([], LICENCE)
        self.assertEqual(res["summary"]["photos"]["cards"], ["extra1.jpg"])

    def test_nothing_is_read_while_the_material_is_still_asked_for(self):
        res, calls = self.prepared([], LICENCE, items=False)
        self.assertEqual(res["status"], "needs_input")
        self.assertEqual(calls, [])


from tests.zevbot.helpers import OWNER  # noqa: E402
from tests.zevbot.gp_texts import MATERIAL  # noqa: E402


class TestHeldQuestionSurvivesARestart(FlowCase):
    material_grace = 30

    def test_a_restart_inside_the_grace_time_still_asks_once(self):
        jobs = self.p.jobs
        for _ in range(2):
            self.photo(run=False)
        self.settle()
        self.assertEqual(self.texts(), [])
        self.p = self.make_pilot(jobs=jobs)                          # the bot restarts: nothing in memory
        self.clock.t += 31
        self.p.tick()
        self.assertEqual(self.texts(), [MATERIAL])
        self.clock.t += 60
        self.p.tick()
        self.assertEqual(self.texts(), [MATERIAL])
