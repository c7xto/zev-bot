"""Live 20 Nov (owner): "Make new one" became material item 1, an EDIT 'Remove "Make new one"' replaced the whole list
with its own words, a name line + a quantity line showed as "Waler beam 3.00, 47" with the rest hidden as "+7", and
every EDIT burned a new pass number. Synthetic plates / names only."""
from __future__ import annotations

import os

import json
import unittest

from zevbot.approvals import engine as E
from zevbot.gatepass import material as M

from tests.zevbot.flow_support import FlowCase
from tests.zevbot.gp_texts import head

OWNER_CAPTION = ("Make new one\nWaler beam 3.00\n47\nWaler beam 2.00\n90\nWaler beam 1.20\n106\nLedger 2.50\n33\n"
                 "Ledger 1.80\n44\nLedger 1.20\n52\nStandard 3.00\n61\nStandard 2.00\n75\nBase jack\n106")


def lines(text):
    return [M.line(x) for x in M.parse_rules(text).items]


class TestCaptionParse(unittest.TestCase):
    def test_the_owner_caption_every_item_and_no_instruction(self):
        r = M.parse_rules(OWNER_CAPTION)
        self.assertEqual(len(r.items), 9)
        self.assertEqual(r.dropped, ["Make new one"])
        self.assertEqual(M.line(r.items[0]), "Waler Beam (3.00m): 47")
        self.assertEqual(r.items[0], {"item": "Waler beam", "size": "3.00", "unit": "", "qty": "47"})
        self.assertEqual(M.line(r.items[-1]), "Base Jack: 106")

    def test_instruction_lines_first_middle_last_are_never_items(self):
        for cap in ("please\nCement 20 bags\nSand 3 tons", "Cement 20 bags\nsame as before\nSand 3 tons",
                    "Cement 20 bags\nSand 3 tons\nthanks", "new pass\nCement 20 bags\nfor tomorrow\nSand 3 tons\nThank you",
                    "Make new one / Cement 20 bags / Sand 3 tons"):
            self.assertEqual(lines(cap), ["Cement: 20 bags", "Sand: 3 tons"], cap)

    def test_a_leading_request_on_the_item_line_is_not_the_item(self):
        self.assertEqual(lines("Please make new one: Steel bars 12 mm 2 tons"), ["Steel bars 12 mm: 2 tons"])

    def test_quantity_on_the_same_line_or_the_next(self):
        self.assertEqual(lines("Pipe 6 m 20 nos"), lines("Pipe 6 m\n20 nos"))
        self.assertEqual(lines("Cement\n20 bags"), ["Cement: 20 bags"])

    def test_units(self):
        r = M.parse_rules("Rebar 12 mm\n2 tons\nPlywood 30 pcs\nBolts 200 nos\nCement 20 bags\nHose 15 m")
        self.assertEqual([(x["qty"], x["unit"]) for x in r.items],
                         [("2", "tons"), ("30", "pcs"), ("200", "nos"), ("20", "bags"), ("15", "m")])
        self.assertEqual(r.items[0]["size"], "12 mm")

    def test_arabic(self):
        r = M.parse_rules("من فضلك\nحديد 3 طن\nإسمنت\n٢٠ كيس\nشكرا")
        self.assertEqual([(x["item"], x["qty"], x["unit"]) for x in r.items], [("حديد", "3", "طن"), ("إسمنت", "20", "كيس")])
        self.assertEqual(r.dropped, ["من فضلك", "شكرا"])


class TestModelBehindOneInterface(unittest.TestCase):
    def test_a_grounded_answer_is_used(self):
        good = {"items": [{"item": "Waler beam", "size": "3.00", "unit": "", "qty": "47"}], "dropped": ["Make new one"]}
        r = M.MaterialReader(lambda p: good).parse("Make new one\nWaler beam 3.00\n47")
        self.assertEqual((r.source, r.items[0]["qty"]), ("claude", "47"))

    def test_an_invented_quantity_or_item_falls_back_to_the_rules(self):
        for bad in ({"items": [{"item": "Waler beam", "size": "3.00", "unit": "", "qty": "74"}]},          # not written
                    {"items": [{"item": "Scaffold tube", "size": "", "unit": "", "qty": "47"}]},           # not written
                    {"items": [{"item": "Make new one", "size": "", "unit": "", "qty": ""}]}):            # instruction
            r = M.MaterialReader(lambda p, b=bad: b).parse("Make new one\nWaler beam 3.00\n47")
            self.assertEqual(r.source, "rules")
            self.assertEqual([M.line(x) for x in r.items], ["Waler Beam (3.00m): 47"])

    def test_one_retry_on_a_bad_answer_none_is_not_retried(self):
        calls = []

        def call(prompt):
            calls.append(1)
            return "not json" if len(calls) == 1 else {"items": [{"item": "Cement", "size": "", "unit": "bags", "qty": "20"}]}
        self.assertEqual(M.MaterialReader(call).parse("Cement 20 bags").source, "claude")
        self.assertEqual(len(calls), 2)
        calls.clear()
        M.MaterialReader(lambda p: calls.append(1)).parse("Cement 20 bags")
        self.assertEqual(len(calls), 1)


class TestEditOperations(unittest.TestCase):
    items = M.parse_rules("Waler beam 3.00\n47\nWaler beam 2.00\n90\nCement 20 bags").items

    def test_remove_change_add_are_operations(self):
        self.assertEqual(M.parse_edit_rules("remove Waler beam 2.00", self.items), {"op": "remove", "index": 1})
        self.assertEqual(M.parse_edit_rules("delete 3", self.items), {"op": "remove", "index": 2})
        self.assertEqual(M.parse_edit_rules("Waler beam 3.00 to 50", self.items)["qty"], "50")
        self.assertEqual(M.parse_edit_rules("change cement qty to 25 bags", self.items),
                         {"op": "qty", "index": 2, "qty": "25", "unit": "bags"})
        add = M.parse_edit_rules("add Sand 3 tons", self.items)
        self.assertEqual(M.text_of(M.apply_edit(add, self.items)).splitlines()[-1], "Sand: 3 tons")

    def test_an_item_that_is_not_there_or_two_that_fit_is_never_guessed(self):
        self.assertEqual(M.parse_edit_rules('Remove "Make new one"', self.items)["op"], "not_found")
        self.assertEqual(M.parse_edit_rules("remove Waler beam", self.items)["op"], "not_found")   # 3.00 or 2.00?
        self.assertIsNone(M.parse_edit_rules("make it look nicer", self.items))


class TestInTheChat(FlowCase):
    def drafts(self):
        return [f for f, _ in self.transcript() if f.endswith(".pdf")]

    def caption(self, n=4):
        return [m for f, m in self.transcript() if f == f"TEST-{n}.pdf"][-1]

    def side(self, n=4):
        return json.loads((self.gp.out_dir / self.model.sender_key(OWNER_KEY) / f"TEST-{n}.json").read_text(encoding="utf-8"))

    def test_the_owner_caption_shows_every_item_and_no_instruction(self):
        self.photo(caption=OWNER_CAPTION)
        cap = self.caption()
        self.assertNotIn("Make new one", cap)
        self.assertNotIn("+", cap.split("📦")[1].split("\n\n")[0])          # nothing hidden as "+7"
        self.assertIn("📦 Material:\n1) Waler Beam (3.00m): 47\n2) Waler Beam (2.00m): 90\n", cap)
        self.assertIn("9) Base Jack: 106", cap)
        self.assertEqual(len(self.side()["items"]), 9)

    def test_remove_an_instruction_that_is_not_on_the_list_changes_nothing_and_asks_once(self):
        self.photo(caption=OWNER_CAPTION)
        self.say("EDIT")
        self.say('Remove "Make new one"')
        self.assertEqual(head(self.texts()[-1]), "Not on the material list")
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])                     # no rebuild, no new number
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)

    def test_an_edit_revises_the_same_number(self):
        self.photo(caption=OWNER_CAPTION)
        self.say("EDIT")
        self.say("remove 2")
        self.assertEqual(self.drafts(), ["TEST-4.pdf", "TEST-4.pdf"])       # the same pass, revised
        cap = self.caption()
        self.assertNotIn("(2.00m): 90", cap)
        self.assertIn("1) Waler Beam (3.00m): 47\n2) Waler Beam (1.20m): 106", cap)
        self.assertEqual(self.rec(4)["state"], E.AWAIT_PROCEED)
        self.assertIsNone(self.rec(5))
        self.say("EDIT")
        self.say("Waler beam 3.00 to 50")
        self.assertIn("1) Waler Beam (3.00m): 50", self.caption())
        self.say("EDIT")
        self.say("add Sand 3 tons")
        self.assertIn("9) Sand: 3 tons", self.caption())
        self.say("YES")
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)

    def test_an_edit_that_is_not_understood_asks_once_and_never_overwrites(self):
        self.photo(caption=OWNER_CAPTION)
        self.say("EDIT")
        self.say("make it look better please")
        self.assertEqual(head(self.texts()[-1]), "What should I change?")
        self.assertEqual(self.drafts(), ["TEST-4.pdf"])
        self.say("plate SHARJAH 7 90002")                                    # the next try still works
        self.assertIn("🚚 Plate: *SHARJAH-7-90002*", self.caption())
        self.assertIn("9) Base Jack: 106", self.caption())


from tests.zevbot.helpers import OWNER as OWNER_KEY  # noqa: E402

if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- the local brain first, Claude next, rules last
import json as _json  # noqa: E402

from zevbot.brain.local import LocalBrain  # noqa: E402

CAP = "Make new one\nWaler beam 3.00\n47\nCement 20 bags"
GOOD = {"items": [{"item": "Waler beam", "size": "3.00", "unit": "", "qty": "47"},
                  {"item": "Cement", "size": "", "unit": "bags", "qty": "20"}], "dropped": ["Make new one"]}
INVENTED = {"items": [{"item": "Waler beam", "size": "3.00", "unit": "", "qty": "74"}], "dropped": []}


class FakeOllama:
    """The Ollama HTTP client the LocalBrain posts to: answers, raises (timeout) or counts calls."""

    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.bodies = answer, fail, []

    def __call__(self, url, body, timeout):
        self.bodies.append(body)
        self.timeouts = getattr(self, "timeouts", []) + [timeout]
        if self.fail:
            raise TimeoutError("synthetic timeout")
        return {"message": {"content": _json.dumps(self.answer)}}


class FakeClaude:
    def __init__(self, answer=None):
        self.answer, self.prompts = answer, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.answer


def brain(post, enabled=True, now=None):
    t = [0.0] if now is None else now
    return LocalBrain({"local_brain": {"enabled": enabled, "cooldown_s": 120}}, post=post, clock=lambda: t[0]), t


class TestLocalThenClaude(unittest.TestCase):
    def test_the_local_brain_reads_it_when_enabled_claude_is_not_asked(self):
        ollama, claude = FakeOllama(GOOD), FakeClaude(GOOD)
        r = M.MaterialReader(claude, local=brain(ollama)[0]).parse(CAP)
        self.assertEqual((r.source, len(r.items), len(claude.prompts)), ("local", 2, 0))
        self.assertEqual(ollama.bodies[0]["format"], M.MATERIAL_SCHEMA)           # schema-constrained output

    def test_local_off_goes_to_claude(self):
        ollama, claude = FakeOllama(GOOD), FakeClaude(GOOD)
        r = M.MaterialReader(claude, local=brain(ollama, enabled=False)[0]).parse(CAP)
        self.assertEqual((r.source, len(ollama.bodies)), ("claude", 0))

    def test_local_timeout_goes_to_claude_and_never_cools_the_intent_brain_down(self):
        ollama, claude = FakeOllama(fail=True), FakeClaude(GOOD)
        lb, t = brain(ollama)
        reader = M.MaterialReader(claude, local=lb)
        self.assertEqual(reader.parse(CAP).source, "claude")
        self.assertEqual(ollama.timeouts[0], LocalBrain.JSON_TIMEOUT_S)            # its own ~20 s, not the 6 s intent one
        self.assertEqual(lb._down_until, 0.0)                                      # intent routing keeps the local brain
        ollama.fail, ollama.answer = False, GOOD
        self.assertEqual(reader.parse(CAP).source, "local")                        # and the next read asks it again

    def test_a_local_answer_that_fails_the_checks_goes_to_claude(self):
        claude = FakeClaude(GOOD)
        r = M.MaterialReader(claude, local=brain(FakeOllama(INVENTED))[0]).parse(CAP)
        self.assertEqual(r.source, "claude")

    def test_both_fail_the_checks_the_rules_decide(self):
        r = M.MaterialReader(FakeClaude(INVENTED), local=brain(FakeOllama(INVENTED))[0]).parse(CAP)
        self.assertEqual(r.source, "rules")
        self.assertEqual([M.line(x) for x in r.items], ["Waler Beam (3.00m): 47", "Cement: 20 bags"])

    def test_edits_take_the_same_path(self):
        items = M.parse_rules("Waler beam 3.00\n47\nCement 20 bags").items
        local_op = {"op": "remove", "target": "cement", "qty": "", "unit": "", "items": []}
        ollama, claude = FakeOllama(local_op), FakeClaude({"op": "unclear"})
        reader = M.MaterialReader(claude, local=brain(ollama)[0])
        self.assertEqual(reader.parse_edit("we do not take the cement any more", items), {"op": "remove", "index": 1})
        self.assertEqual(ollama.bodies[0]["format"], M.EDIT_SCHEMA)
        self.assertEqual(claude.prompts, [])
        ollama.answer = {"op": "qty", "target": "waler beam", "qty": "99", "unit": "", "items": []}   # 99 not written
        claude.answer = {"op": "qty", "target": "waler beam", "qty": "50", "unit": "", "items": []}
        self.assertEqual(reader.parse_edit("the waler beams should now be fifty, so 50", items)["qty"], "50")



# ---------------------------------------------------------------- Opus review of the combined release
FIVE = M.parse_rules("Waler beam 3.00\n47\nWaler beam 2.00\n90\nWaler beam 1.20\n106\nLedger 2.50\n33\nCement 20 bags").items


class TestReviewEdits(unittest.TestCase):
    def test_a_model_replace_of_a_partial_list_is_refused(self):
        partial = {"op": "replace", "target": "", "qty": "", "unit": "",
                   "items": [{"item": "Waler beam", "size": "3.00", "unit": "", "qty": "50"},
                             {"item": "Waler beam", "size": "2.00", "unit": "", "qty": "80"}]}
        reader = M.MaterialReader(FakeClaude(partial))
        self.assertIsNone(reader.parse_edit("hmm the waler beams changed, see 3.00 50 2.00 80 ok", FIVE))

    def test_two_changes_in_one_message_are_two_quantity_changes(self):
        op = M.parse_edit_rules("Waler beam 3.00 should be 50 and Waler beam 2.00 should be 80", FIVE)
        self.assertEqual(op["op"], "multi")
        new = M.apply_edit(op, FIVE)
        self.assertEqual([x["qty"] for x in new], ["50", "80", "106", "33", "20"])      # nothing lost

    def test_a_model_add_of_a_listed_line_changes_its_quantity(self):
        add = {"op": "add", "target": "", "qty": "", "unit": "",
               "items": [{"item": "Cement", "size": "", "unit": "bags", "qty": "25"}]}
        op = M.MaterialReader(FakeClaude(add)).parse_edit("we need 25 bags of Cement now", FIVE)
        self.assertEqual(op, {"op": "qty", "index": 4, "qty": "25", "unit": "bags"})

    def test_a_typed_other_item_on_a_one_item_pass_is_asked_not_replaced(self):
        one = M.parse_rules("Wood 5 logs").items
        self.assertIsNone(M.parse_edit_rules("Cement 20 bags", one))
        self.assertEqual(M.parse_edit_rules("Wood, 7 logs", one)["qty"], "7")           # the same item: its quantity

    def test_add_two_items_and_no_need(self):
        op = M.parse_edit_rules("add sand 3 tons and gravel 2 tons", FIVE)
        self.assertEqual([x["items"][0]["item"] for x in op["ops"]], ["sand", "gravel"])
        self.assertEqual(M.parse_edit_rules("no need waler beam 2.00", FIVE), {"op": "remove", "index": 1})


class TestReviewGrounding(unittest.TestCase):
    def test_a_driver_or_phone_line_is_never_a_model_item(self):
        cap = "Cement 20 bags\ndriver Ali 0501234567"
        rules = M.parse_rules(cap, keep=lambda ln: not ln.lower().startswith("driver"))
        bad = [{"item": "Ali", "size": "", "unit": "", "qty": "0501234567"}, {"item": "Cement", "size": "", "unit": "bags",
                                                                            "qty": "20"}]
        self.assertIsNone(M._valid_items(bad, cap, rules))

    def test_a_model_that_drops_a_line_is_not_used(self):
        cap = "Cement 20 bags\nSand 3 tons"
        subset = {"items": [{"item": "Cement", "size": "", "unit": "bags", "qty": "20"}], "dropped": []}
        r = M.MaterialReader(FakeClaude(subset)).parse(cap)
        self.assertEqual((r.source, len(r.items)), ("rules", 2))

    def test_a_name_must_sit_in_one_line(self):
        cap = "Waler beam 3.00 47\nSteel 20 bags"
        mixed = [{"item": "Waler steel", "size": "", "unit": "", "qty": "47"},
                 {"item": "Steel", "size": "", "unit": "bags", "qty": "20"}]
        self.assertIsNone(M._valid_items(mixed, cap, M.parse_rules(cap)))


class TestReviewArabicAndSmall(unittest.TestCase):
    def test_arabic_instruction_lines_with_prefixes(self):
        for t in ("ابي تصريح خروج للمواد التالية", "السلام عليكم ورحمة الله وبركاته", "صباح الخير", "نبي تصريح بكرة",
                  "شكرا جزيلا", "لو سمحت"):
            self.assertTrue(M.is_instruction(t), t)
        r = M.parse_rules("ابي تصريح خروج للمواد التالية\nحديد 3 طن")
        self.assertEqual([x["item"] for x in r.items], ["حديد"])

    def test_gate_2_is_an_item(self):
        self.assertEqual([M.line(x) for x in M.parse_rules("Gate 2\nCement 20 bags").items], ["Gate: 2", "Cement: 20 bags"])


class TestReviewRevise(FlowCase):
    def folder(self):
        return self.gp.out_dir / self.model.sender_key(OWNER_KEY)

    def test_an_edit_after_yes_is_gone_and_nothing_is_rewritten(self):
        from zevbot.gatepass.rules import sha256_file
        self.photo(caption="gate pass, Wood 5 logs")
        before = sha256_file(self.folder() / "TEST-4.pdf")
        self.say("EDIT")
        self.say("YES")                                       # the YES came before the edit text
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)
        self.say("Wood, 7 logs")
        self.assertEqual(head(self.texts()[-1]), "TEST-4 cannot be edited")
        self.assertEqual(sha256_file(self.folder() / "TEST-4.pdf"), before)
        self.assertEqual(sorted(p.name for p in self.folder().glob("*.rev.*")), [])
        self.assertEqual(self.rec(4)["state"], E.AWAIT_CM)

    def test_a_revision_restarts_the_reminder_clock(self):
        self.photo(caption="gate pass, Wood 5 logs")
        created = self.rec(4)["created"]
        self.clock.t += 3600
        self.say("EDIT")
        self.say("Wood, 7 logs")
        self.assertGreater(self.rec(4)["created"], created + 3000)
        self.assertEqual(sorted(p.name for p in self.folder().glob("*.rev.*")), [])     # swapped in, nothing left over

    def test_the_held_question_is_taken_only_from_the_row_as_it_was_seen(self):
        store = self.p.flow.store
        store.put("k1", "NEED_MATERIAL", {"held_ask": {"text": "x", "due": 0}})
        seen = store.get("k1")["updated_at"]
        self.clock.t += 5
        store.put("k1", "NEED_MATERIAL", {"held_ask": {"text": "x", "due": 0}, "material": "Wood 5"})   # a message came
        self.assertIsNone(store.take_held("k1", seen))
        now = store.get("k1")["updated_at"]
        self.assertEqual(store.take_held("k1", now)["state"], "NEED_MATERIAL")
        self.assertIsNone(store.take_held("k1", store.get("k1")["updated_at"]))           # taken once
        store.drop("k1")
        self.assertIsNone(store.take_held("k1", now))                                     # a closed request stays closed

    def test_revise_no_is_an_argument_not_shared_state(self):
        import inspect
        from zevbot.gatepass.service import GatepassService
        self.assertIn("revise_no", inspect.signature(GatepassService._issue).parameters)
        self.photo(caption="gate pass, Wood 5 logs")
        self.assertFalse(hasattr(self.svc, "_revise_no"))


# ---------------------------------------------------------------- Opus re-review of f8d7c0f
class TestQuantityNeedsAMaterialWord(unittest.TestCase):
    def test_a_quantity_never_makes_a_request_an_item(self):
        for t in ("1 gate pass for below", "Please send 2", "2 passes please", "need 1 more pass", "send 3 copies"):
            r = M.parse_rules(t + "\nCement 20 bags")
            self.assertEqual([M.line(x) for x in r.items], ["Cement: 20 bags"], t)

    def test_real_items_with_quantities_still_count(self):
        self.assertEqual([M.line(x) for x in M.parse_rules("Gate 2\nWaler beam 3.00 47").items],
                         ["Gate: 2", "Waler Beam (3.00m): 47"])
        self.assertEqual([M.line(x) for x in M.parse_rules("gate pass, Wood 5 logs\nSand 3 tons").items],
                         ["Wood: 5 logs", "Sand: 3 tons"])


class TestRevisionSwapLockedPdf(unittest.TestCase):
    def test_a_locked_pdf_is_an_approval_error_and_leaves_nothing_behind(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from zevbot.approvals import engine as EN
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            for name, body in (("GP-7.pdf", b"old pdf"), ("GP-7.json", b"{}"), ("GP-7.rev.pdf", b"new pdf"),
                               ("GP-7.rev.json", b"{\"new\": 1}")):
                (t / name).write_bytes(body)
            calls = []

            def locked(src, dst):
                calls.append(Path(src).name)
                raise PermissionError("synthetic: the PDF is open in a viewer")
            with mock.patch.object(EN.os, "replace", locked):
                with self.assertRaises(EN.ApprovalError):
                    EN._swap_revision(t / "GP-7.rev.pdf")
            self.assertEqual(calls, ["GP-7.pdf"])                           # the old PDF first: nothing else was touched
            self.assertEqual(sorted(p.name for p in t.iterdir()), ["GP-7.json", "GP-7.pdf"])
            self.assertEqual((t / "GP-7.pdf").read_bytes(), b"old pdf")
            self.assertEqual((t / "GP-7.json").read_bytes(), b"{}")


class TestArabicGateIsMaterial(unittest.TestCase):
    def test_arabic_gate_2_is_an_item(self):
        items = M.parse_rules("بوابة 2\nاسمنت 20 كيس").items
        self.assertEqual(len(items), 2)
        self.assertIn("بوابة", items[0]["item"])

    def test_arabic_gate_pass_words_are_still_no_item(self):
        self.assertTrue(M.is_instruction("تصريح بوابة جديد"))
        self.assertTrue(M.is_instruction("لو سمحت تصريح البوابة"))
        items = M.parse_rules("تصريح بوابة\nبوابة 2").items
        self.assertEqual(len(items), 1)
        self.assertIn("بوابة", items[0]["item"])


class TestRevisionSwapJsonFails(unittest.TestCase):
    def test_a_failed_details_swap_puts_the_old_pdf_back(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from zevbot.approvals import engine as EN
        real = os.replace
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            for name, body in (("GP-8.pdf", b"old pdf"), ("GP-8.json", b"{}"), ("GP-8.rev.pdf", b"new pdf"),
                               ("GP-8.rev.json", b"{\"new\": 1}")):
                (t / name).write_bytes(body)

            def json_locked(src, dst):
                if str(src).endswith(".rev.json"):
                    raise PermissionError("synthetic: the details file is locked")
                return real(src, dst)
            with mock.patch.object(EN.os, "replace", json_locked):
                with self.assertRaises(EN.ApprovalError):
                    EN._swap_revision(t / "GP-8.rev.pdf")
            self.assertEqual(sorted(p.name for p in t.iterdir()), ["GP-8.json", "GP-8.pdf"])
            self.assertEqual((t / "GP-8.pdf").read_bytes(), b"old pdf")      # record sha and file still match
            self.assertEqual((t / "GP-8.json").read_bytes(), b"{}")

    def test_a_good_swap_leaves_no_backup(self):
        import tempfile
        from pathlib import Path
        from zevbot.approvals import engine as EN
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            for name, body in (("GP-9.pdf", b"old"), ("GP-9.json", b"{}"), ("GP-9.rev.pdf", b"new"),
                               ("GP-9.rev.json", b"{\"n\": 1}")):
                (t / name).write_bytes(body)
            self.assertEqual(EN._swap_revision(t / "GP-9.rev.pdf").name, "GP-9.pdf")
            self.assertEqual(sorted(p.name for p in t.iterdir()), ["GP-9.json", "GP-9.pdf"])
            self.assertEqual((t / "GP-9.pdf").read_bytes(), b"new")
