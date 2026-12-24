"""DC brain core: one resolver per reference (timeline.py), the answer guard (guard.py), the self-audit (audit.py) and
owner corrections (corrections.py). SYNTHETIC fixtures only (tests/fixtures/dc_adversarial.py)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import audit as AU
from zevbot.dc import display as DLIST
from zevbot.dc import guard as G
from zevbot.dc import timeline as T
from zevbot.dc.brainstore import BrainStore, brain_dir
from zevbot.dc.corrections import REPLY, Corrections, is_correction
from zevbot.dc.refs import rev_num
from zevbot.dc.service import DCService
from zevbot.dc.topic import TopicMemory
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND
from tests.fixtures.dc_adversarial import ADV_NOW, build


class AdvCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-dc-brain-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.paths = build(self.tmp)
        self.svc = DCService({"paths": self.paths, "dc": {"consultant_name": "QQ"}}, clock=lambda: ADV_NOW,
                             memory=TopicMemory(), tmp_dir=str(self.tmp), state_dir=self.tmp / "state")

    def ask(self, q):
        return self.svc.lookup(q, "admin", "s1")

    def ctx(self, q="x"):
        return self.svc._start(q, "admin", "dc_lookup")[1]

    def resolved(self, key):
        return self.svc._resolved(key, self.ctx())


# ---------------------------------------------------------------- the resolver
class TestResolver(AdvCase):
    def test_lan_0009_class_is_answered_as_the_logged_returned_rev(self):
        r = self.resolved("SD-ADV-0001")
        self.assertEqual(r.latest["rev_num"], 2)
        self.assertEqual(r.latest["returned"], "2026-11-11")
        self.assertIn("rev_label_slip", [c["kind"] for c in r.conflicts])
        self.assertNotIn(3, [x["rev_num"] for x in r.revs])

    def test_a_true_open_resubmission_stays_open(self):
        r = self.resolved("SD-ADV-0003")
        self.assertEqual(r.latest["rev_num"], 1)
        self.assertFalse(r.latest["has_log"])
        self.assertFalse(r.latest["returned"])
        self.assertIn("email_rev_ahead_open", [c["kind"] for c in r.conflicts])

    def test_a_slip_logged_open_folds_into_the_logged_rev(self):
        r = self.resolved("SD-ADV-0002")
        self.assertEqual(r.latest["rev_num"], 1)
        self.assertEqual(r.latest["relabelled"]["how"], "logged")

    def test_time_zone_decides_after(self):
        """A 'Rev 03' mail at 21:30 UTC on 10 Nov is 01:30 Dubai on 11 Nov: a return logged 11 Nov is not after it."""
        r = self.resolved("SD-ADV-0017")
        self.assertEqual(r.latest["rev_num"], 3)
        self.assertNotIn("rev_label_slip", [c["kind"] for c in r.conflicts])

    def test_master_logs_beats_the_return_mail_code(self):
        r = self.resolved("SD-ADV-0016")
        self.assertEqual(r.latest["status_raw"], "B")
        self.assertEqual(r.latest["note"]["kind"], "code_disagree")

    def test_a_withdrawal_then_reissue_keeps_the_reissue_mail(self):
        r = self.resolved("SD-ADV-0007")
        self.assertIn("withdrawn_then_reissued", [c["kind"] for c in r.conflicts])

    def test_unknown_rev_mails_are_placed_by_date_never_on_rev_0(self):
        r = self.resolved("MAT-ADV-0021")
        self.assertEqual(r.rev(1)["returned"], "2026-10-30")
        self.assertFalse(r.rev(0).get("ev", {}).get("ret"))
        rows = [{"rev_num": 0, "sent": "2026-09-01", "returned": "2026-09-10"},
                {"rev_num": 1, "sent": "2026-10-15", "returned": ""}]
        ev = [{"rev_num": 0, "direction": "submission", "date": "2026-12-20T10:00:00+04:00", "rev_known": False}]
        self.assertEqual(T.place_unknown(rows, ev), [])          # a submission matching no revision: left out

    def test_one_mail_for_two_references_without_a_table_attaches_to_neither(self):
        """Fable: a several-reference return applies only to the refs its table names; else it stays unattached."""
        self.assertEqual(self.resolved("MAT-ADV-0018").rev(1)["returned"], "")
        self.assertEqual(self.resolved("MAT-ADV-0019").rev(0)["returned"], "")
        self.assertEqual(self.resolved("SD-ADV-0032").latest["returned"], "")

    def test_log_quirks_are_conflicts(self):
        kinds = lambda k: [c["kind"] for c in self.resolved(k).conflicts]  # noqa: E731
        self.assertIn("return_before_submission", kinds("SD-ADV-0013"))
        self.assertIn("log_w_beside_row", kinds("TEC-ADV-0009"))
        self.assertIn("log_duplicate_row", kinds("SD-ADV-0014"))
        self.assertIn("log_status_no_return_date", kinds("MAT-ADV-0010"))
        self.assertIn("log_return_no_status", kinds("MAT-ADV-0011"))
        self.assertIn("rev_skipped", kinds("SD-ADV-0023"))
        self.assertIn("rev_jump", kinds("SD-ADV-0004"))
        self.assertIn("duplicate_mail", kinds("MAT-ADV-0005"))
        self.assertIn("resend_same_rev", kinds("MAT-ADV-0022"))

    def test_rev_formats(self):
        self.assertEqual([rev_num(x) for x in ("2", "02", "R2", "Rev.02", "rev 2", "Revision 3", "A", "", None, "Reverse 3")],
                         [2, 2, 2, 2, 2, 3, -1, -1, -1, -1])
        r = self.resolved("MAT-ADV-0015")
        self.assertEqual([(x["rev_num"], x["rev"]) for x in r.revs], [(0, "0"), (1, "1"), (2, "2")])

    def test_wrong_type_prefix_is_never_merged(self):
        r = self.resolved("SD-ADV-0024")
        self.assertFalse(r.latest["has_email"])

    def test_every_answer_path_uses_one_latest(self):
        ctx = self.ctx()
        single = self.ask("SD-ADV-0001")["matches"][0]
        listed = next(m for m in self.ask("adversarial slip")["matches"] if m["ref"].endswith("SD-ADV-AA-BB-0001"))
        update = self.ask("any update on SD-ADV-0001")["matches"][0]
        self.assertEqual((single["rev"], single["status"]), (listed["rev"], listed["status"]))
        self.assertEqual((single["rev"], single["status"]), (update["rev"], update["status"]))
        self.assertEqual(T.latest(self.svc._merge("SD-ADV-0001", ctx))["rev_num"], 2)


# ---------------------------------------------------------------- the guard
class TestGuardRules(AdvCase):
    def fake(self, key, rev, status, display):
        ref = self.resolved(key).latest["ref"]
        return {"tool": "dc_lookup", "status": "found", "matches": [{"ref": ref, "rev": rev, "status": status}],
                "display": display}

    def check(self, res, key):
        ctx = self.ctx()
        return [v["rule"] for v in G.check(res, {key: self.svc._resolved(key, ctx)}, self.svc._ref_keys(ctx))]

    def test_not_returned_yet_when_a_later_return_exists(self):
        res = self.fake("SD-ADV-0001", "2", "Revise & resubmit", "*X: submitted, not returned yet*\n• *Returned:* Not yet")
        self.assertEqual(self.check(res, "SD-ADV-0001"), ["not_returned_after_return"])
        open_ = self.fake("SD-ADV-0003", "1", "Awaiting decision", "*X: submitted, not returned yet*")
        self.assertEqual(self.check(open_, "SD-ADV-0003"), [])            # truly open: no contradiction

    def test_rev_not_in_any_source(self):
        self.assertEqual(self.check(self.fake("SD-ADV-0001", "3", "Not recorded yet", "x"), "SD-ADV-0001"),
                         ["rev_not_in_source"])

    def test_missing_when_the_resolver_has_the_rev_in_master_logs(self):
        res = self.fake("SD-ADV-0002", "1", "Under review", "*X: submitted, under review*\n\u2022 MASTER LOGS: missing")
        self.assertIn("missing_but_logged", self.check(res, "SD-ADV-0002"))
        open_ = self.fake("SD-ADV-0003", "1", "Awaiting decision", "*X*\n\u2022 MASTER LOGS: missing")
        self.assertEqual(self.check(open_, "SD-ADV-0003"), [])     # the resolver agrees MASTER LOGS lacks it

    def test_an_open_resubmission_passes_on_every_path(self):
        """Fable: log Rev 0 returned, a real Rev 1 mailed later: single, update and list all say open, no fallback."""
        for q in ("SD-ADV-0003", "any update on SD-ADV-0003", "SD-ADV-0029", "any update on SD-ADV-0029",
                  "adversarial quick", "SD-ADV-0030", "any update on SD-ADV-0030"):
            res = self.ask(q)
            self.assertIsNone(res.get("guard"), (q, res["display"]))
            self.assertNotIn("MASTER LOGS only", res["display"], q)
        self.assertEqual(self.svc.brain.guard_cases(), [])

    def test_code_other_than_the_resolved_one(self):
        self.assertIn("code_mismatch", self.check(self.fake("SD-ADV-0016", "0", "Revise & resubmit", "x"), "SD-ADV-0016"))

    def test_list_line_not_latest(self):
        ref = self.resolved("SD-ADV-0001").latest["ref"]
        res = {"status": "multiple", "matches": [{"ref": ref, "rev": "1", "status": "Revise & resubmit"}],
               "display": "*SD-ADV-0001* x — Rev 01 returned 29 Sep, revise & resubmit"}
        self.assertIn("not_latest", self.check(res, "SD-ADV-0001"))

    def test_true_answers_pass_on_every_path(self):
        for key in ("SD-ADV-0001", "SD-ADV-0002", "SD-ADV-0003", "SD-ADV-0016", "MAT-ADV-0021", "SD-ADV-0029"):
            for q in (key, f"any update on {key}"):
                res = self.ask(q)
                self.assertEqual(self.check(res, key), [], (q, res["display"]))
        listed = self.ask("adversarial slip")
        for key in ("SD-ADV-0001", "SD-ADV-0002"):
            self.assertEqual(self.check(listed, key), [], listed["display"])

    def test_the_list_fallback_is_per_item(self):
        real = self.svc._route

        def route(*a, **k):
            res = real(*a, **k)
            if res.get("status") == "multiple":                  # make one line lie about its revision
                res = dict(res, matches=[dict(m, rev="9") if m["ref"].endswith("0001") else m for m in res["matches"]])
            return res
        self.svc._route = route
        res = self.ask("adversarial slip")
        self.assertEqual(res.get("guard"), "safe_minimum")
        self.assertIn("*Adversarial slip — ", res["display"])                     # the header keeps its label
        self.assertNotIn("Email data is not available", res["display"])          # email stays for the other items
        line2 = DLIST.list_item(res["display"], "SD-ADV-0002")
        self.assertIn("Rev 01 resubmitted 25 Oct", line2)    # keeps its mail date (Sunday outgoing: unruled, unshifted)

    def test_a_contradiction_is_rebuilt_never_sent(self):
        bad = self.fake("SD-ADV-0001", "3", "Not recorded yet", "*SD-ADV-0001: submitted, not returned yet*")
        real = self.svc._route
        calls = []

        def route(*a, **k):
            calls.append(1)
            return bad if len(calls) == 1 else real(*a, **k)
        self.svc._route = route
        res = self.ask("SD-ADV-0001")
        self.assertNotIn("not returned yet", res["display"])
        self.assertEqual(self.svc.brain.guard_cases()[-1]["outcome"], "rebuilt")

    def test_a_persistent_contradiction_sends_the_safe_minimum_and_logs_it(self):
        bad = self.fake("SD-ADV-0001", "3", "Not recorded yet", "*SD-ADV-0001: submitted, not returned yet*")
        self.svc._route = lambda *a, **k: dict(bad)
        res = self.ask("SD-ADV-0001")
        self.assertEqual(res.get("guard"), "safe_minimum")
        self.assertIn("(Rev 2)", res["display"])
        self.assertIn("this answer uses MASTER LOGS only", res["display"])
        self.assertNotIn("not returned yet", res["display"])
        case = self.svc.brain.guard_cases()[-1]
        self.assertEqual(case["outcome"], "safe_minimum")
        self.assertEqual(case["violations"][0]["rule"], "rev_not_in_source")

    def test_a_guard_error_never_blocks_the_answer(self):
        self.svc._violations = lambda *a, **k: 1 / 0
        self.assertEqual(self.ask("SD-ADV-0001")["status"], "found")


# ---------------------------------------------------------------- note lines
class TestNotes(AdvCase):
    NOTES = ("labelled", "the record used", "may be a typo", "withdrew", "no source has the revisions",
             "sent again", "MASTER LOGS has", "MASTER LOGS differs", "Email shows", "Email:")

    def test_one_note_line_at_most_on_every_path(self):
        for key in ("SD-ADV-0001", "SD-ADV-0002", "SD-ADV-0004", "SD-ADV-0007", "SD-ADV-0013", "SD-ADV-0016",
                    "SD-ADV-0026", "SD-ADV-0027", "SD-ADV-0031"):
            for q in (key, f"any update on {key}"):
                text = self.ask(q)["display"]
                n = sum(1 for ln in text.splitlines() if any(x in ln for x in self.NOTES))
                self.assertLessEqual(n, 1, (q, text))
                if q == key:
                    self.assertEqual(n, 1, (q, text))
        listed = self.ask("adversarial slip")["display"]       # a list line carries no note line
        self.assertFalse(any(any(x in ln for x in self.NOTES[:6]) for ln in listed.splitlines()), listed)

    def test_arabic_notes(self):
        from zevbot.dc import arabic_text as AT
        for key in ("SD-ADV-0001", "SD-ADV-0002", "SD-ADV-0004", "SD-ADV-0007", "SD-ADV-0013", "SD-ADV-0016"):
            ar = AT.translate(self.ask(key)["display"])
            for bad in ("labelled", "the record used", "typo", "withdrew", "in between"):
                self.assertNotIn(bad, ar, (key, ar))


# ---------------------------------------------------------------- the audit
class TestAudit(AdvCase):
    def test_counts_every_pattern_in_the_fixture(self):
        rep = AU.audit(self.svc, self.ctx())
        for p in ("rev_label_slip", "email_rev_ahead_open", "duplicate_mail", "resend_same_rev", "withdrawn_then_reissued",
                  "log_w_beside_row", "log_duplicate_row", "return_before_submission", "log_status_no_return_date",
                  "log_return_no_status", "rev_skipped", "rev_format_variant", "multi_ref_mail", "mail_rev_unknown",
                  "code_disagree", "mail_ref_variant", "rev_jump"):
            self.assertGreater(rep["counts"].get(p, 0), 0, p)
        self.assertEqual(rep["guard"]["violations"], 0)

    def test_writes_audit_json_for_the_snapshot(self):
        rep = AU.audit(self.svc, self.ctx())
        folder = self.tmp / "brain"
        AU.write(rep, folder)
        got = AU.load_counts(folder=folder)
        self.assertEqual(got["refs_checked"], rep["refs_checked"])
        self.assertEqual(got["counts"]["rev_label_slip"], rep["counts"]["rev_label_slip"])
        self.assertIsNone(AU.load_counts(folder=self.tmp / "nowhere"))

    def test_brain_folder_sits_next_to_the_mail_index(self):
        self.assertEqual(brain_dir({"paths": {"gmail_index": str(self.tmp / "x" / "gi.sqlite")}}), self.tmp / "x" / "brain")
        self.assertIsNone(brain_dir({"paths": {}}))


# ---------------------------------------------------------------- owner corrections
class TestCorrectionWords(unittest.TestCase):
    def test_words(self):
        for t in ("wrong", "That's wrong, it was returned on 11 Nov", "incorrect", "not correct", "❌", "غلط",
                  "هذا خطأ", "مو صح"):
            self.assertTrue(is_correction(t), t)
        for t in ("ok", "thanks", "any update on quillcell", "write it", "x" * 400,
                  # Fable review: real owner requests that must route as usual
                  "gate pass has the wrong plate, change to 12345", "what went wrong with the pump submittal?",
                  "not right now", "nothing wrong, good", "\u2717 cancel the pass", "\u062e\u0637\u0627\u0628 \u0627\u0644\u062a\u0633\u0644\u064a\u0645",
                  "is it wrong?", "wrong plate", "\u0647\u0644 \u0647\u0630\u0627 \u063a\u0644\u0637", "\u0645\u0648 \u063a\u0644\u0637", "wrongly logged"):
            self.assertFalse(is_correction(t), t)
        self.assertTrue(is_correction("wrong, it is Rev 2 returned 11 Nov"))
        self.assertTrue(is_correction("\u062e\u0637\u0623"))


    def test_fable_probe_lists(self):
        NO = ["gate pass has the wrong plate, change to 12345", "what went wrong with the pump submittal?", "not right now",
         "nothing wrong, good", "✗ cancel the pass", "خطاب التسليم", "wrong number, sorry", "wrong chat", "wrong group sorry",
         "incorrect drawing was sent to the consultant, please send the right one", "wrong file, send the gate pass for tomorrow",
         "❌ reject it", "❌ no", "✖ delete the delivery note", "wrong delivery note attached", "خطأ في البوابة",
         "خطة العمل", "خطابات", "غلطان", "الخطأ في اللوحة", "wrong date on the delivery note, make it 12 Nov",
         "it's not correct to send it today, send tomorrow", "wrong. send me the status of TEC-ZRV-0092",
         "wrong one, I meant TEC-ZRV-0092", "wrong ref, show MAT-ZRV-0012", "incorrect - draft an email to the consultant",
         "not correct yet, wait", "wrong company name on the pass", "wrong side of the road", "any update", "ok", "no",
         "that's wrong person to ask", "wrong: write a letter to QQ about the delay", "خطأ؟", "غلط اللوحة",
         "wrong mailbox", "Wrong time for delivery, reschedule to 3pm", "wrong material delivered today", "❌❌ stop sending",
         "wrong, remind me tomorrow at 9", "wrong, summarize the meeting", "incorrect invoice from supplier",
         "not correct the DN number is 55"]
        YES = ["wrong", "Wrong!", "that's wrong", "incorrect", "not correct", "❌", "غلط", "خطأ", "هذا خطأ", "مو صح", "غير صحيح",
         "wrong, it is Rev 2 returned 11 Nov", "Wrong. It was returned on 11 Nov", "this is wrong, it's approved",
         "wrong it was returned", "غلط، رجع يوم 11", "خطأ، المراجعة 2", "not correct, it's Rev 2", "wrong rev", "Incorrect, status is B",
         "no, wrong", "this is not right", "that's not right", "not right, it is Rev 2", "wrong\nit is rev 2", "wrong 😡"]
        self.assertEqual([t for t in NO if is_correction(t)], [])
        self.assertEqual([t for t in YES if not is_correction(t)], [])


    def test_fable_probe_lists_round_3(self):
        K = "SD-ADV-0001"
        NO = ["wrong, open the review", "wrong. review this", "wrong, resubmit it", "wrong 0501234567", "wrong, sent by 5",
         "no, not right at 3", "wrong, status", "incorrect, it should be sent on 12 Nov", "wrong, 12 Nov is the date of the review",
         "❌ 3", "wrong and open", "wrong, status of SD-ADV-0001", "wrong, SD-ADV-00011 was returned", "wrong, the date",
         "wrong, call Ahmed", "wrong, it is on site", "wrong, it was 3pm", "incorrect, pending with QQ", "wrong, that is the pump one",
         "wrong, I asked about the quillcell", "wrong, sd-adv-0002 rev 2", "wrong\nsend the DPR", "wrong, resubmit", "wrong, sent it already",
         "wrong, closed", "not right", "no. wrong, as noted"]
        YES = ["wrong, it was returned on 11 Nov", "غلط", "wrong — rev 2", "wrong, sd-adv-0001 is rev 3", "wrong, code B", "wrong - approved with comments",
         "غلط، رجع يوم ١١", "خطأ، رجع، يوم 11", "wrong, 11/11/2026", "wrong, returned 11th Nov", "wrong, it's Rev. 2", "wrong, status C", "incorrect; under review",
         "wrong, rev 2 not rev 3", "wrong, R2", "wrong, Rev02", "wrong, it was returned yesterday", "wrong, returned on Tuesday", "غلط، مرفوض"]
        self.assertEqual([t for t in NO if is_correction(t, K)], [])
        self.assertEqual([t for t in YES if not is_correction(t, K)], [])
        self.assertFalse(is_correction("wrong, SD-ADV-00011 was returned", K))   # the parsed key, not a substring
        self.assertFalse(is_correction("wrong 0501234567", K))                   # a number only as a rev or date
        self.assertFalse(is_correction("not right", K))


class TestCorrections(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-dc-fix-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.t = 1000.0
        self.store = BrainStore(self.tmp, clock=lambda: self.t)
        self.c = Corrections(self.store, [OWNER])

    def test_owner_correction_after_an_answer_is_stored_once(self):
        self.store.last_answer(OWNER, "status of SD-ADV-0001", "SD-ADV-0001", "3", "Rev 3 not returned yet")
        self.assertEqual(self.c.handle(OWNER, "wrong, it is Rev 2 returned 11 Nov"), REPLY["en"])
        got = self.store.corrections()
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["ref_key"], got[0]["claim"]), ("SD-ADV-0001", "Rev 3 not returned yet"))
        queue = [json.loads(x) for x in (self.tmp / "review_queue.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(queue[0]["status"], "needs_review")
        self.assertIsNone(self.c.handle(OWNER, "wrong"))           # one correction per answer: the window closed
        self.store.last_answer(OWNER, "q", "SD-ADV-0001", "2", "claim")
        self.assertEqual(self.c.handle(OWNER, "\u063a\u0644\u0637", "ar"), REPLY["ar"])

    def test_the_window_is_five_minutes_and_closes_on_any_other_message(self):
        self.store.last_answer(OWNER, "q", "SD-ADV-0001", "2", "claim")
        self.t += 6 * 60
        self.assertIsNone(self.c.handle(OWNER, "wrong"))
        self.store.last_answer(OWNER, "q", "SD-ADV-0001", "2", "claim")
        self.assertIsNone(self.c.handle(OWNER, "thanks, and the quillcell?"))   # another message closes it
        self.assertIsNone(self.c.handle(OWNER, "wrong"))
        self.assertEqual(self.store.corrections(), [])

    def test_never_from_a_non_owner(self):
        self.store.last_answer(SECOND, "q", "K", "1", "claim")
        self.assertIsNone(self.c.handle(SECOND, "wrong"))
        self.assertEqual(self.store.corrections(), [])

    def test_no_recent_answer_is_not_a_correction(self):
        self.assertIsNone(self.c.handle(OWNER, "wrong"))
        self.store.last_answer(OWNER, "q", "K", "1", "claim")
        self.t += 31 * 60
        self.assertIsNone(self.c.handle(OWNER, "wrong"))

    def test_the_tail_must_read_as_a_dc_value(self):
        ok = ("wrong, it was returned on 11 Nov", "wrong, it is Rev 2", "incorrect: approved as noted on 12/11/2026",
              "wrong, should be revise and resubmit", "wrong, SD-ADV-0001 was returned on 11 Nov", "\u274c Rev 02",
              "\u063a\u0644\u0637", "\u063a\u0644\u0637 \u0645\u0631\u0627\u062c\u0639\u0629 2")
        for t in ok:
            self.assertTrue(is_correction(t, "SD-ADV-0001"), t)
        # Fable review 3: real owner requests that a tail denylist let through
        bad = ("wrong date on the delivery note, make it 12 Nov", "Wrong time for delivery, reschedule to 3pm",
               "wrong, remind me tomorrow at 9", "incorrect - draft an email to the consultant",
               "\u2716 delete the delivery note", "wrong. send me the status of TEC-ZRV-0092", "wrong chat",
               "wrong, SD-ADV-0002 was returned")
        for t in bad:
            self.assertFalse(is_correction(t, "SD-ADV-0001"), t)


class TestCorrectionInThePilot(FlowCase):
    def setUp(self):
        super().setUp()
        self.cfg.setdefault("paths", {})["brain_dir"] = str(self.tmp / "brain")
        self.cfg["approvals"]["owners"] = [OWNER]          # SECOND is staff here, not an owner
        self.p = self.make_pilot()

    def service(self, sub="adv"):
        paths = build(self.tmp / sub)
        return DCService({"paths": {**paths, "brain_dir": self.cfg["paths"]["brain_dir"]}, "dc": {"consultant_name": "QQ"}},
                         clock=lambda: ADV_NOW, memory=TopicMemory(), tmp_dir=str(self.tmp / sub),
                         state_dir=self.tmp / sub / "state")

    def dc_answer(self, who=OWNER, q="SD-ADV-0001"):
        """A real DC answer, as the lookup server gives it: same brain folder, the responder's sender key."""
        self.clock.t = ADV_NOW                       # the pilot and the lookup server share one clock here
        return self.service().lookup(q, "admin", self.p.responder.sender_key(who))

    def test_a_real_dc_answer_is_recallable_and_corrected_with_one_reply(self):
        self.assertEqual(self.dc_answer()["status"], "found")
        before = len(self.texts())
        calls = len(self.model.calls)
        self.say("wrong, it was returned on 11 Nov")
        self.assertEqual(self.texts()[before:], [REPLY["en"]])
        self.assertEqual(len(self.model.calls), calls)             # never reached the model
        got = self.p.corrections.store.corrections()
        self.assertEqual((len(got), got[0]["ref_key"], got[0]["rev"]), (1, "SD-ADV-0001", "2"))

    def test_a_real_request_after_a_dc_answer_routes_as_usual(self):
        for t in ("what went wrong with the pump submittal?", "wrong date on the delivery note, make it 12 Nov",
                  "Wrong time for delivery, reschedule to 3pm", "wrong, remind me tomorrow at 9",
                  "incorrect - draft an email to the consultant", "\u2716 delete the delivery note",
                  "wrong. send me the status of TEC-ZRV-0092", "wrong chat"):
            self.dc_answer()
            self.say(t)
            self.assertNotIn(REPLY["en"], self.texts(), t)             # not swallowed: routed as usual (model / gate pass)
        self.assertEqual(self.p.corrections.store.corrections(), [])

    def test_any_other_message_closes_the_window(self):
        self.dc_answer()
        self.say("thanks")
        self.say("wrong")
        self.assertNotIn(REPLY["en"], self.texts())

    def test_the_owner_can_switch_it_off(self):
        for value in ({"enabled": False}, {"enabled": 0}, {"enabled": "false"}, {"enabled": "off"}, False, "off"):
            self.cfg["dc"] = {"corrections": value}
            self.assertIsNone(self.make_pilot().corrections, value)
        self.cfg["dc"] = {}
        self.assertIsNotNone(self.make_pilot().corrections)

    def test_a_photo_edit_or_approval_word_closes_the_window(self):
        for step in (lambda: self.photo(), lambda: self.say("edit"), lambda: self.say("ok")):
            self.dc_answer()
            step()
            before = len(self.texts())
            self.say("wrong")
            self.assertNotIn(REPLY["en"], self.texts()[before:])
        self.assertEqual(self.p.corrections.store.corrections(), [])

    def test_a_safe_minimum_answer_is_remembered_too(self):
        svc = self.service("adv2")
        ref = svc._resolved("SD-ADV-0001", svc._start("x", "admin", "dc_lookup")[1]).latest["ref"]
        bad = {"tool": "dc_lookup", "status": "found", "display": "*X: submitted, not returned yet*",
               "matches": [{"ref": ref, "rev": "3", "status": "Not recorded yet"}]}
        svc._route = lambda *a, **k: dict(bad)
        key = self.p.responder.sender_key(OWNER)
        self.assertEqual(svc.lookup("SD-ADV-0001", "admin", key).get("guard"), "safe_minimum")
        self.assertEqual(svc.brain.recall_answer(key, 60)["ref_key"], "SD-ADV-0001")

    def test_a_non_owner_correction_goes_on_as_usual(self):
        self.dc_answer(SECOND)
        self.say("wrong", who=SECOND)
        self.assertNotIn(REPLY["en"], self.texts(SECOND))
        self.assertEqual(self.p.corrections.store.corrections(), [])


if __name__ == "__main__":
    unittest.main()
