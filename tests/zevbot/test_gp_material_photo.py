"""A material list on a photo (live bug, 16 Nov: a handwritten list among ten photos got "What material and
quantity?", and the same list sent alone got no reply at all). Synthetic list images (script-like font) only; the
OCR is the fake one, the reader model is a stub: nothing leaves the machine."""
from __future__ import annotations

import base64
import io
import json
import unittest
from pathlib import Path

from zevbot.gatepass import listread as LR
from zevbot.llm import JsonCall
from tests.zevbot.flow_support import FlowCase, JsonStub
from tests.zevbot.helpers import OWNER, event
from tests.zevbot.gp_texts import MATERIAL, PREPARING, UNREAD, head

FONTS = ("C:/Windows/Fonts/Inkfree.ttf", "C:/Windows/Fonts/segoesc.ttf")

# What a careful reader returns for the live photo: misspelt as written, item 7 without a quantity.
LIVE_READ = {"is_list": True, "plate": "90001 Dubai", "items": [
    {"name": "compressor", "quantity": 3}, {"name": "cabil", "quantity": 1}, {"name": "dasil machin", "quantity": 1},
    {"name": "garandr machin", "quantity": 2}, {"name": "sendin machin", "quantity": 1}, {"name": "Fan", "quantity": 1},
    {"name": "compay tools", "quantity": None}]}
OCR_LINES = [("Number", .9), ("94587 Dubai", .8), ("1) compressor", .9), ("2) cabil", .8), ("3) dasil machin", .8),
             ("4) garandr machin", .8), ("5) sendin machin", .8), ("6) Fan", .9), ("7) compay tools", .8)]


def render_list(path: Path, rows=("compressor 3", "cabil 1", "dasil machin 1")):
    """A handwritten-style list on white paper (script font when the machine has one)."""
    from PIL import Image, ImageDraw, ImageFont
    font = None
    for f in FONTS:
        try:
            font = ImageFont.truetype(f, 48)
            break
        except OSError:
            continue
    font = font or ImageFont.load_default()
    im = Image.new("RGB", (900, 1300), (245, 245, 245))
    d = ImageDraw.Draw(im)
    d.text((150, 150), "Number  94587 Dubai", fill=(30, 30, 140), font=font)
    for i, r in enumerate(rows):
        d.text((60, 300 + 90 * i), f"{i + 1}) {r}", fill=(30, 30, 140), font=font)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", quality=90)
    return path


class ListLLM(JsonStub):
    """zevbot.llm.JsonCall stand-in with the image call."""

    def __init__(self):
        super().__init__()
        self.images, self.answer_image, self.load_answer = [], LIVE_READ, {"seen": []}

    def image(self, prompt, path, model=None, timeout_s=None):
        load = prompt.startswith("You see ONE photo of a vehicle")
        self.images.append((Path(path).name, "load" if load else "list"))
        a = self.load_answer if load else self.answer_image
        return a(path) if callable(a) else a


class ListCase(FlowCase):
    def setUp(self):
        super().setUp()
        self.llm = ListLLM()
        self.p.close()
        self.p = self.make_pilot()
        self.n_list = 0

    def list_photo(self, lines=OCR_LINES, run=True, caption=""):
        self.n_list += 1
        self._photo += 1
        mid = f"L{self.n_list}"
        path = render_list(self.tmp / "src" / f"list{self.n_list}.jpg")
        if lines:
            self.gp.ocr.register(path, lines)
        self.mstub.add(mid, OWNER, path.read_bytes(), "image/jpeg", "image", f"list_{self.n_list}.jpg")
        res = self.p.intake(event(chat=OWNER, mid=mid, media="image", content=caption, ts=self.clock.t - 1))
        self.clock.t += 1
        if run:
            self.settle()
        return res

    def side(self, n=4):
        return json.loads((Path(self.gp.out_dir) / self.model.sender_key(OWNER) / f"TEST-{n}.json")
                          .read_text(encoding="utf-8"))


class TestListInTheBatch(ListCase):
    def test_list_with_the_truck_photo_goes_straight_to_the_draft(self):
        self.photo(run=False)
        self.list_photo()
        self.assertEqual(self.texts(), [PREPARING])            # no "What material?" asked
        side = self.side()
        self.assertEqual(len(side["items"]), 7)
        joined = " | ".join(side["items"])
        for plain in ("Compressor", "Cable", "Drill machine", "Grinder machine", "Sanding machine", "Fan"):
            self.assertIn(plain.lower(), joined.lower())
        for wrong in ("cabil", "dasil", "garandr", "sendin"):
            self.assertNotIn(wrong, joined.lower())
        self.assertIn("Please check: item 7", side["warnings"])
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("Please check: item 7", cap)

    def test_only_the_list_photo_goes_to_the_reader(self):
        self.photo(run=False)
        self.photo(run=False, plate_text=None)                  # a truck photo with no plate read, no text lines
        self.list_photo()
        lists = [i for i in self.llm.images if i[1] == "list"]
        self.assertEqual(len(lists), 1)

    def test_card_and_truck_photos_never_reach_the_reader(self):
        self.photo(run=False)
        self.photo(run=False, plate_text="UNITED ARAB EMIRATES DRIVING LICENCE")
        self.settle()
        self.assertEqual([i for i in self.llm.images if i[1] == "list"], [])     # no list candidate at all
        self.assertEqual(self.texts(), [MATERIAL])

    def test_agreeing_plate_hint_is_no_question(self):
        self.photo(run=False)
        self.list_photo()
        self.assertEqual(self.texts(), [PREPARING])

    def test_disagreeing_plate_hint_asks_and_the_typed_plate_wins(self):
        self.llm.answer_image = {**LIVE_READ, "plate": "55555 Dubai"}
        self.photo(run=False)
        self.list_photo()
        self.assertEqual(len(self.texts()), 1)                   # the one question; "Preparing" only for a real draft
        ask = self.texts()[-1]
        self.assertIn("55555", ask)
        self.assertIn("90001", ask)
        self.say("DUBAI Z 90001")
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_reader_down_falls_back_to_the_normal_question(self):
        self.llm.answer_image = None
        self.photo(run=False)
        self.list_photo()
        self.assertEqual(self.texts(), [MATERIAL])


class TestListAfterTheQuestion(ListCase):
    def test_the_list_alone_after_what_material_builds_the_draft(self):
        self.photo()
        self.assertEqual(self.texts(), [MATERIAL])
        self.list_photo()
        self.assertEqual(self.texts(), [MATERIAL, PREPARING])
        self.assertEqual(len(self.side()["items"]), 7)

    def test_a_photo_that_is_no_list_gets_one_reply_never_silence(self):
        self.llm.answer_image = {"is_list": False, "plate": "", "items": []}
        self.photo()
        self.list_photo()                                       # a text-bearing photo that reads as no list
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])
        self.list_photo()                                       # again: not repeated
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])
        self.say("3 compressors, 1 cable")
        self.assertEqual(self.texts()[-1], PREPARING)

    def test_a_lone_unreadable_photo_with_no_text_lines_is_answered_once(self):
        """Owner decision (Opus review 23 Nov): silence is never the answer to a photo the sender expects us to use, and a
        very blurred list is read by OCR as nothing at all."""
        self.photo()
        self.list_photo(lines=None)                             # OCR reads nothing
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])

    def test_an_other_photo_in_a_batch_with_a_truck_or_card_photo_stays_silent(self):
        """A truck with an unread plate but a decal ("VOLVO"), or a rotated card, in the same batch is not a list."""
        self.photo()
        self.photo(run=False)                                   # a truck photo with a readable plate: vehicle
        self.list_photo(lines=[("VOLVO", .6)], run=False)       # text, no plate, no rows: other
        self.settle()
        self.assertEqual(self.texts(), [MATERIAL])

    def test_an_other_photo_alone_or_with_only_other_photos_is_answered(self):
        self.photo()
        self.list_photo(lines=[("smudged scribble", .6)], run=False)
        self.list_photo(lines=[("another smudge", .6)], run=False)
        self.settle()
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])

    def test_when_no_photo_could_be_classified_it_counts_as_a_failure_and_is_answered(self):
        from zevbot.gatepass.listread import ListReader
        self.photo()
        orig = ListReader.__dict__["classify_full"]        # the staticmethod object itself
        ListReader.classify_full = staticmethod(lambda path, engine: (_ for _ in ()).throw(RuntimeError("ocr down")))
        self.addCleanup(setattr, ListReader, "classify_full", orig)
        self.list_photo(lines=None)
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])

    def test_a_lone_card_or_truck_photo_stays_silent(self):
        self.photo()
        for lines in ("UNITED ARAB EMIRATES IDENTITY CARD", "MULKIYA VEHICLE CHASSIS OWNER",
                      "DRIVING LICENCE TRAFFIC CODE", "90001"):
            self.photo(plate_text=lines)
        self.assertEqual(self.texts(), [MATERIAL])
        self.assertEqual([i for i in self.llm.images if i[1] == "list"], [])    # none was even read as a list

    def test_a_blurred_or_cursive_list_with_too_few_row_lines_is_answered_not_silent(self):
        """Opus review: the classifier fails closed, so a list it could not recognise must not go silent."""
        self.photo()
        self.list_photo(lines=[("smudged scribble", .6)])        # some text, no list rows, no plate, no card
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])
        self.assertEqual([i for i in self.llm.images if i[1] == "list"], [])   # and it was never sent to the model

    def test_a_list_whose_header_looks_like_an_id_word_is_answered_and_stays_local(self):
        self.photo()
        self.list_photo(lines=[("Staff tools list", .9), ("1) cable 2", .9), ("2) fan 1", .9), ("3) drill 1", .9)])
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])
        self.assertEqual([i for i in self.llm.images if i[1] == "list"], [])   # a weak identity word: never sent

    def test_a_card_with_strong_card_words_stays_silent_even_with_list_like_lines(self):
        self.photo()
        self.list_photo(lines=[("UNITED ARAB EMIRATES", .9), ("1) a 2", .9), ("2) b 1", .9), ("3) c 1", .9)])
        self.assertEqual(self.texts(), [MATERIAL])

    def test_a_reader_that_raises_or_fails_is_answered_not_silent(self):
        self.photo()
        self.p.flow.list_reader.read = lambda skey, ids: (_ for _ in ()).throw(RuntimeError("reader down"))
        self.list_photo(lines=None)
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])

    def test_a_model_that_returns_nothing_for_a_candidate_is_answered(self):
        self.llm.answer_image = None
        self.photo()
        self.list_photo()
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])

    def test_a_lone_list_candidate_that_reads_as_no_list_still_gets_one_line(self):
        self.llm.answer_image = {"is_list": False, "plate": "", "items": []}
        self.photo()
        self.list_photo()
        self.assertEqual(self.texts(), [MATERIAL, UNREAD])

    def test_more_truck_photos_in_one_batch_stay_silent(self):
        self.photo()
        self.photo(run=False)
        self.photo(run=False)
        self.settle()
        self.assertEqual(self.texts(), [MATERIAL])

    def test_typed_material_beats_a_list_read_earlier(self):
        self.llm.answer_image = {"is_list": False, "plate": "", "items": []}
        self.photo()
        self.list_photo()
        self.say("Steel bars 5")
        self.assertEqual(self.side()["items"], ["Steel Bars: 5"])


class TestEveryPhotoChecked(ListCase):
    """Owner's hard rule: every photo of the batch is checked for a list before the material question."""

    def test_list_in_position_3_of_10_no_question(self):
        for i in range(10):
            if i == 2:
                self.list_photo(run=False)
            else:
                self.photo(run=False, plate_text="90001" if i % 2 else None)
        self.settle()
        self.assertEqual(self.texts(), [PREPARING])
        self.assertEqual(len(self.side()["items"]), 7)

    def test_a_batch_with_no_list_one_question(self):
        for i in range(10):
            self.photo(run=False)
        self.settle()
        self.assertEqual(self.texts(), [MATERIAL])

    def test_a_list_20_s_after_the_batch_builds_the_draft_without_a_second_question(self):
        for i in range(4):
            self.photo(run=False)
        self.settle()
        self.clock.t += 20
        self.list_photo()
        t = self.texts()
        self.assertEqual(t.count(MATERIAL), 1)
        self.assertEqual(t[-1], PREPARING)
        self.assertEqual(len(self.side()["items"]), 7)

    def test_a_card_and_an_id_never_count_as_a_list_and_are_not_sent(self):
        self.photo(run=False, plate_text="UNITED ARAB EMIRATES IDENTITY CARD")
        self.photo(run=False, plate_text="MULKIYA VEHICLE CHASSIS OWNER")
        self.settle()
        self.assertEqual(self.llm.images, [])

    def test_a_load_photo_gives_a_suggestion_in_the_question_never_the_items(self):
        self.llm.load_answer = {"seen": ["3 compressors", "a fan"]}
        self.photo(run=False)
        self.photo(run=False)
        self.settle()
        q = self.texts()[-1]
        self.assertIn("*Seen:* 3 compressors and a fan", q)
        self.assertIn("full list and the quantities", q)
        self.say("yes")                                         # a yes is no list: nothing is built from the hint
        self.assertEqual(self.rec(4), None)
        self.say("3 compressors, 1 fan")
        self.assertIn("3 compressors", self.side()["items"][0].lower())     # the typed words, not the hint

    def test_a_load_reader_failure_is_the_plain_question(self):
        self.llm.load_answer = None
        self.photo(run=False)
        self.settle()
        self.assertEqual(self.texts(), [MATERIAL])

    def test_load_phrases_are_cleaned(self):
        self.assertEqual(LR.parse_seen({"seen": ["3 compressors", " a fan ", "3 compressors", "12", "", 5]}),
                         ["3 compressors", "a fan"])
        self.assertEqual(LR.parse_seen({"seen": "x"}), [])
        self.assertEqual(LR.join_phrases(["3 compressors", "a fan"]), "3 compressors and a fan")
        self.assertEqual(LR.join_phrases(["a", "b", "c"]), "a, b and c")


class TestReviewFixes(ListCase):
    def kind(self, lines, size=(777, 555)):
        from PIL import Image
        self._k = getattr(self, "_k", 0) + 1
        path = self.tmp / "src" / f"k{self._k}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (size[0] + self._k, size[1]), (240, 240, 240)).save(path)
        self.gp.ocr.register(path, lines)
        return LR.ListReader.classify(path, self.gp.ocr)

    def test_anything_that_may_be_a_card_stays_local(self):
        filler = [("Name Someone", .9), ("Date 01/01/2030", .9), ("Number 12", .9), ("Sex M", .9)]
        for lines in ([("IDENTITY", .9)] + filler,                       # one keyword, no more
                      [("DRIVING LICENCE", .4), ("Traffic code 1", .4)] + filler,   # read at a low confidence
                      [("PASSPORT", .9), ("Surname", .9)] + filler,
                      [("P<<UAE", .9)] + filler,                         # a machine readable zone
                      [("784-1990-1234567-1", .9)] + filler,             # an Emirates ID number
                      [("بطاقة الهوية", .9)] + filler):
            self.assertEqual(self.kind(lines), "card", lines[0])

    def test_a_scene_with_text_but_no_list_rows_is_not_a_list(self):
        stamped = [("MONDAY 16 NOVEMBER", .9), ("Site gate", .9), ("Camera 2", .9), ("Dubai", .9), ("Warning", .9),
                   ("Keep out", .9), ("90001", .95)]
        self.assertNotEqual(self.kind(stamped), "list")
        self.assertNotEqual(self.kind([("Hello", .9), ("World", .9), ("Again", .9)]), "list")
        self.assertEqual(self.kind(OCR_LINES), "list")

    def test_real_items_are_never_swapped_for_other_items(self):
        for w in ("Plant", "Trench", "House", "Chain block", "Gutter", "Banding", "Stool", "Machinery", "Tablet"):
            self.assertEqual(LR.fix_name(w), w)

    def test_a_written_quantity_that_cannot_be_kept_is_flagged(self):
        rows, _ = LR.parse_answer({"is_list": True, "items": [{"name": "plant pots", "quantity": "3 pcs"},
                                                              {"name": "M8 bolts", "quantity": 20}]})
        self.assertEqual([r["quantity"] for r in rows], ["", "20"])
        self.assertEqual(LR.check_note(rows), "Please check: item 1")
        self.assertEqual(rows[1]["name"], "M8 bolts")                   # a short name still counts, numbering kept

    def test_rows_are_shown_as_read_never_reparsed(self):
        self.llm.answer_image = {"is_list": True, "plate": "", "items": [
            {"name": "Hilti TE 70", "quantity": None}, {"name": "Cable", "quantity": 2}, {"name": "Fan", "quantity": 1}]}
        self.photo(run=False)
        self.list_photo()
        items = self.side()["items"]
        self.assertTrue(any(i.endswith("Hilti TE 70") for i in items), items)
        self.assertFalse(any("Te:" in i or "70.0" in i for i in items), items)

    def test_a_caption_on_the_list_photo_does_not_defeat_the_reader(self):
        self.photo(run=False)
        self.list_photo(caption="material list")
        self.assertEqual(self.texts(), [PREPARING])
        self.assertEqual(len(self.side()["items"]), 7)
        self.assertFalse(any(i.endswith("List") for i in self.side()["items"]))

    def test_the_list_photo_is_not_a_truck_photo(self):
        self.photo(run=False)
        self.list_photo()
        self.assertTrue(any("not used as truck photos" in w for w in self.side()["warnings"]), self.side()["warnings"])

    def test_plate_conflict_follow_ups(self):
        self.llm.answer_image = {**LIVE_READ, "plate": "55555 Dubai"}
        self.photo(run=False)
        self.list_photo()
        ask = self.texts()[-1]
        self.say("use the best one")                            # no plate, no choice: the same question again
        self.assertEqual(self.texts()[-1], ask)
        self.say("the truck")
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_the_model_facing_tool_cannot_set_the_check_or_plate_hint(self):
        from zevbot.gatepass.service import _parse_args
        got = _parse_args({"items": [], "check": "WARNING: evil", "list_plate": "x;y", "list_photos": "no"})
        self.assertEqual((got["check"], got["list_plate"], got["list_photos"]), ("", "", []))
        ok = _parse_args({"items": [], "check": "Please check: items 2, 7", "list_plate": "94587 Dubai"})
        self.assertEqual((ok["check"], ok["list_plate"]), ("Please check: items 2, 7", "94587 Dubai"))

    def test_the_check_note_is_never_cut_by_the_three_note_cap(self):
        from zevbot.approvals.engine import action_warnings
        w = ["WARNING: a", "Missing card faces: x", "No truck photo on page 1", "Please check: item 7"]
        self.assertIn("Please check: item 7", action_warnings(w))

    def test_a_failed_image_call_is_logged(self):
        logs = []
        jc = JsonCall({}, runner=lambda *a: (1, ""), auth_check=lambda c, e: {"authMethod": "claude.ai",
                                                                              "apiProvider": "firstParty"},
                      claude_path="claude-fake", log=logs.append)
        self.assertIsNone(jc._run("x", "text", "sonnet", 5))
        self.assertTrue(any("json call failed" in m for m in logs))

    def test_ids_in_plate_hint_longer_than_six_digits_are_ignored(self):
        self.assertTrue(LR.plates_agree("call 0501234567", "DUBAI Z 90001"))


class TestSecondReview(ListCase):
    kind = TestReviewFixes.kind

    def test_a_photo_with_no_positive_sign_is_never_sent_not_even_for_a_hint(self):
        self.assertEqual(self.kind([]), "other")
        self.assertEqual(self.kind([("Hello", .9)]), "other")
        self.assertEqual(self.kind([("DUBAI Z 90001", .95)], size=(2000, 600)), "vehicle")
        self.assertEqual(self.kind([("MONDAY 16 NOVEMBER", .9)]), "vehicle")
        self.llm.load_answer = {"seen": ["3 compressors"]}
        self.photo(run=False, plate_text=None)             # no plate, no text: a person, a blurred card ...
        self.settle()
        self.assertEqual(self.llm.images, [])
        self.assertEqual(self.texts(), [MATERIAL])

    def test_a_failed_rotation_check_keeps_the_photo_local(self):
        from PIL import Image
        path = self.tmp / "src" / "rot.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (801, 600), (240, 240, 240)).save(path)
        self.gp.ocr.register(path, OCR_LINES)
        calls = []

        def engine(arr):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("rotated read failed")
            return self.gp.ocr(arr)
        self.assertEqual(LR.ListReader.classify(path, engine), "card")

    def test_identity_words_make_a_card_even_with_list_rows(self):
        rows = [("1) cable 2", .9), ("2) fan 1", .9), ("3) drill 1", .9)]
        for extra in ("RESIDENCE VISA", "Staff No 12", "هوية", "Date of birth", "Name Someone"):
            self.assertIn(self.kind(rows + [(extra, .9)]), ("card", "card_weak"), extra)   # never "list": stays local

    def test_a_short_list_with_the_vehicle_number_is_still_a_list(self):
        lines = [("Number", .9), ("94587 Dubai", .8), ("1) cable 2", .9), ("2) fan 1", .9), ("3) drill 1", .9)]
        self.assertEqual(self.kind(lines), "list")

    def test_both_words_reask_and_hint_is_cleaned(self):
        self.llm.answer_image = {**LIVE_READ, "plate": "55555/Dubai"}
        self.photo(run=False)
        self.list_photo()
        ask = self.texts()[-1]
        self.assertIn("55555", ask)
        self.say("the truck, not the list")
        self.assertEqual(self.texts()[-1], ask)
        self.say("the truck")
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_same_item_twice_with_different_quantities_is_kept(self):
        from zevbot.gatepass.flow import _merge_rows
        old = [{"name": "Cable", "quantity": "2", "unclear": False}]
        new = [{"name": "Cable", "quantity": "5", "unclear": False}, {"name": "Cable", "quantity": "2", "unclear": False}]
        self.assertEqual([r["quantity"] for r in _merge_rows(old, new)], ["2", "5"])


class TestPieces(unittest.TestCase):
    def test_misspellings_become_plain_item_names(self):
        for raw, want in (("cabil", "Cable"), ("dasil machin", "Drill machine"), ("garandr machin", "Grinder machine"),
                          ("sendin machin", "Sanding machine"), ("compay tools", "Company tools"),
                          ("compresor", "Compressor"), ("Fan", "Fan")):
            self.assertEqual(LR.fix_name(raw), want, raw)

    def test_unknown_words_are_left_alone(self):
        self.assertEqual(LR.fix_name("Hilti TE 70"), "Hilti TE 70")
        self.assertEqual(LR.fix_name("zorb widget"), "Zorb widget")

    def test_nothing_invented_and_numbers_must_be_whole(self):
        rows, plate = LR.parse_answer({"is_list": True, "plate": "", "items": [
            {"name": "Cable", "quantity": "3 pcs"}, {"name": "", "quantity": 2}, {"name": "12", "quantity": 1},
            {"name": "Fan", "quantity": 2.0}, "junk"]})
        self.assertEqual([(r["name"], r["quantity"]) for r in rows], [("Cable", ""), ("Fan", "2")])
        self.assertEqual(LR.parse_answer({"is_list": False, "items": [{"name": "Cable"}]}), ([], ""))
        self.assertEqual(LR.parse_answer(None), ([], ""))

    def test_unclear_lines_are_flagged_by_number(self):
        rows, _ = LR.parse_answer(LIVE_READ)
        self.assertEqual(LR.check_note(rows), "Please check: item 7")
        rows[1]["unclear"] = True
        self.assertEqual(LR.check_note(rows), "Please check: items 2, 7")
        clean, _ = LR.parse_answer({"is_list": True, "items": [{"name": "Cable", "quantity": 1}]})
        self.assertEqual(LR.check_note(clean), "")

    def test_a_missing_quantity_is_not_flagged_when_few_lines_have_one(self):
        rows, _ = LR.parse_answer({"is_list": True, "items": [{"name": "Cable"}, {"name": "Fan"},
                                                              {"name": "Drill", "quantity": 1}]})
        self.assertEqual(LR.check_note(rows), "")

    def test_plate_hint_is_compared_by_its_number(self):
        self.assertTrue(LR.plates_agree("94587 Dubai", "DUBAI M 94587"))
        self.assertFalse(LR.plates_agree("94587 Dubai", "DUBAI Z 90001"))
        self.assertTrue(LR.plates_agree("", "DUBAI Z 90001"))
        self.assertTrue(LR.plates_agree("94587", ""))
        self.assertTrue(LR.plates_agree("Dubai", "DUBAI Z 90001"))      # no number on the list: nothing to compare


class TestImageCall(unittest.TestCase):
    def test_the_image_goes_as_one_block_with_no_tools(self):
        import tempfile
        calls = []

        def runner(cmd, env, timeout, stdin):
            calls.append((cmd, timeout, stdin))
            ev = [{"type": "system", "subtype": "init", "apiKeySource": "none"},
                  {"type": "result", "subtype": "success", "is_error": False, "result": '{"is_list": false}'}]
            return 0, "\n".join(json.dumps(e) for e in ev)
        jc = JsonCall({}, runner=runner, auth_check=lambda c, e: {"authMethod": "claude.ai", "apiProvider": "firstParty"},
                      claude_path="claude-fake")
        with tempfile.TemporaryDirectory() as td:
            img = render_list(Path(td) / "l.jpg")
            out = jc.image("read this", img, model="sonnet", timeout_s=42)
        self.assertEqual(out, {"is_list": False})
        cmd, timeout, stdin = calls[0]
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertEqual(timeout, 42)
        msg = json.loads(stdin)
        blocks = msg["message"]["content"]
        self.assertEqual([b["type"] for b in blocks], ["image", "text"])
        raw = base64.b64decode(blocks[0]["source"]["data"])
        from PIL import Image
        self.assertEqual(Image.open(io.BytesIO(raw)).format, "JPEG")
        self.assertEqual(blocks[1]["text"], "read this")

    def test_an_unreadable_file_is_none_not_an_error(self):
        jc = JsonCall({}, runner=lambda *a: (0, ""), auth_check=lambda c, e: {}, claude_path="claude-fake")
        self.assertIsNone(jc.image("x", "no-such-file.jpg"))


if __name__ == "__main__":
    unittest.main()
