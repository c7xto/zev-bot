"""Safety, timer and wording checks for the approval flow (synthetic data, DUMMY signatures)."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from zevbot.approvals import engine as E
from zevbot.approvals import glue
from zevbot.approvals import texts as T
from zevbot.approvals.engine import ApprovalError, Engine
from zevbot.config import REPO
from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import CM, OWNER2, RE, REQ, REQ2, STRANGER, Env, FakeOutbox, PlainOutbox, at

H = 60  # minutes


class TestCasualOk(Base):
    def _at_cm(self, m=0):
        n, _ = self.new(m)
        self.send(REQ2, "yes", m + 1)
        return n

    def test_one_waiting_after_request_counts(self):
        n = self._at_cm()
        c, a = self.send(CM, "ok", 5)
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_two_waiting_asks_which(self):
        n1, n2 = self._at_cm(), self._at_cm()
        c, a = self.send(CM, "ok", 5)
        self.assertTrue(c)
        self.assertIn("أكثر من تصريح", a[0]["text"])
        self.assertIn(n1, a[0]["text"])
        self.assertIn(n2, a[0]["text"])
        self.assertEqual((self.state(n1), self.state(n2)), (E.AWAIT_CM, E.AWAIT_CM))

    def test_ok_older_than_request_never_counts(self):
        n = self._at_cm(10)
        c, a = self.send(CM, "ok", 20, ts=at(9))
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertEqual([x["to"] for x in a], [CM])     # one short line, never silence

    def test_ok_without_timestamp_never_counts(self):
        n = self._at_cm()
        self.e.handle(CM, "ok", "x-no-ts", None, now=at(5))
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_ok_while_other_approver_pass_waits_still_single(self):
        n1 = self._at_cm()
        self.send(CM, "approve", 3)          # n1 now waits for the RE, not for the CM
        n2 = self._at_cm(4)
        self.send(CM, "ok", 6)
        self.assertEqual(self.state(n2), E.AWAIT_RE)
        self.assertEqual(self.state(n1), E.AWAIT_RE)


class TestApproveAllRemoved(Base):
    """'approve all' / 'موافق الكل' were removed with the one-word OK rule (2026-11-13): never an approval."""

    def test_approve_all_signs_nothing(self):
        a1, = (self.new(0)[0],)
        self.send(REQ2, "yes", 1)
        for i, t in enumerate(("approve all", "موافق الكل", "اعتمد الكل")):
            self.send(CM, t, 2 + i)
            self.assertEqual(self.state(a1), E.AWAIT_CM, t)
        self.assertIsNone(self.rec(a1)["approved"].get("cm"))


class TestIdentityAndReplay(Base):
    def test_wrong_number_approval_refused(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        for jid in (REQ2, STRANGER, OWNER2, RE):
            self.send(jid, "approve", 2)
            self.assertEqual(self.state(n), E.AWAIT_CM, jid[-8:])
        self.assertIsNone(self.rec(n)["files"]["cm"])
        self.assertFalse(Path(self.rec(n)["files"]["draft"]).with_name(f"GP-{n}__cm.pdf").exists())

    def test_duplicate_message_id_ignored(self):
        n1, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2, mid="dup")
        self.assertEqual(self.state(n1), E.AWAIT_RE)
        n2, _ = self.new(2)
        self.send(REQ2, "yes", 2.5)
        c, a = self.send(CM, "approve", 3, mid="dup")
        self.assertTrue(c)
        self.assertEqual(a, [])
        self.assertEqual(self.state(n2), E.AWAIT_CM)

    def test_seen_store_survives_restart(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1, mid="r1")
        self.e = Engine(self.env.cfg, clock=lambda: at(0))               # fresh process
        self.send(REQ2, f"no {n}", 2, mid="r1")
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_seen_store_holds_no_numbers(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        raw = (Path(self.env.cfg["approvals"]["store_dir"]) / "seen_ids.json").read_text(encoding="utf-8")
        self.assertNotIn("000000000005", raw)


class TestFileIntegrity(Base):
    def test_sha_mismatch_blocks_cm_stamp(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        with open(self.rec(n)["files"]["stamped"], "ab") as f:
            f.write(b"\n%x")
        c, a = self.send(CM, "approve", 2)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertIsNone(self.rec(n)["files"]["cm"])
        self.assertTrue(any(x["to"] in (REQ, OWNER2) and "blocked" in x["text"] for x in a))

    def test_sha_mismatch_blocks_re_stamp(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2)
        with open(self.rec(n)["files"]["cm"], "ab") as f:
            f.write(b"\n%x")
        self.send(RE, "approve", 3)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertIsNone(self.rec(n)["files"]["final"])

    def test_missing_anchors_block_before_sending(self):
        n, _ = self.new(0, anchors=False)
        c, a = self.send(REQ2, "yes", 1)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.assertFalse(any(x["to"] == CM for x in a))
        self.assertIn("cannot be sent", a[0]["text"])

    def test_signatures_inside_repo_refused(self):
        env = Env(signatures_dir=str(REPO / "signatures"))
        self.addCleanup(env.cleanup)
        self.env, self.e = env, Engine(env.cfg, clock=lambda: at(0))
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED, "stamp image refused too: never sent")
        self.assertIsNone(self.rec(n)["files"]["cm"])

    def test_ledger_checked_when_configured(self):
        led = self.env.tmp / "ledger.json"
        led.write_text(json.dumps({"issued": [{"number": 1001}]}), encoding="utf-8")
        cfg = dict(self.env.cfg, gatepass={"ledger_path": str(led)})
        e = Engine(cfg, clock=lambda: at(0))
        self.env.draft(1001)
        self.env.draft(1002)
        e.create_pass(1001, REQ2, "req1", now=at(0))
        with self.assertRaises(ApprovalError):
            e.create_pass(1002, REQ2, "req1", now=at(0))
        with self.assertRaises(ApprovalError):
            e.create_pass(1001, REQ2, "req1", now=at(0))   # duplicate
        with self.assertRaises(ApprovalError):
            e.create_pass(1003, REQ2, "../x", now=at(0))


class TestTimers(Base):
    def _at_cm(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        return n

    def test_pc_off_gap_fires_each_step_once(self):
        n = self._at_cm()
        acts = self.e.due_actions(at(1 + 7 * H))                     # PC was off for 7 h
        kinds = sorted(("remind" if x["to"] == CM else "owner") for x in acts)
        self.assertEqual(kinds, ["owner", "owner", "remind"])
        self.assertEqual(self.e.due_actions(at(1 + 7 * H + 10)), [])
        self.assertEqual(Engine(self.env.cfg, clock=lambda: at(0)).due_actions(at(1 + 8 * H)), [], "restart does not refire")
        acts = self.e.due_actions(at(1 + 24 * H))
        self.assertEqual(self.state(n), E.EXPIRED)
        self.assertTrue(any(x["to"] == REQ2 and "expired" in x["text"] for x in acts))
        self.assertEqual(self.e.due_actions(at(1 + 30 * H)), [])

    def test_gap_beyond_expiry_only_expires(self):
        n = self._at_cm()
        acts = self.e.due_actions(at(1 + 30 * H))
        self.assertEqual(self.state(n), E.EXPIRED)
        self.assertFalse(any("تذكير" in x["text"] or "waited" in x["text"] for x in acts))

    def test_expiry_exactly_at_24h(self):
        n = self._at_cm()
        self.e.due_actions(at(1 + 24 * H) - 1)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.e.due_actions(at(1 + 24 * H))
        self.assertEqual(self.state(n), E.EXPIRED)

    def test_go_ahead_after_24h_is_not_sent(self):
        n, _ = self.new(0)
        c, a = self.send(REQ2, "yes", 24 * H + 5)
        self.assertEqual(self.state(n), E.EXPIRED)
        self.assertFalse(any(x["to"] == CM for x in a))

    def test_approver_wait_expiry(self):
        n = self._at_cm()
        self.send(CM, "approve", 2)
        acts = self.e.due_actions(at(2 + 24 * H))
        self.assertEqual(self.state(n), E.EXPIRED)
        self.assertTrue(any(x["to"] == REQ2 for x in acts))
        self.assertTrue(any(x["to"] == OWNER2 and "expired" in x["text"] for x in acts))
        c, a = self.send(RE, "approve", 2 + 25 * H)
        self.assertIn("انتهت مدته", a[0]["text"])
        self.assertIsNone(self.rec(n)["files"]["re"])

    def test_go_ahead_reminder_to_requester(self):
        n, _ = self.new(0)
        acts = self.e.due_actions(at(2 * H))
        self.assertTrue(any(x["to"] == REQ2 and x["text"] == f"⏰ GP-{n} is waiting for your YES" for x in acts))


class TestWordingAndPolicy(Base):
    def _done(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2)
        self.send(RE, "approve", 3)
        return n

    def test_late_reply_gets_already_signed(self):
        n = self._done()
        for jid, text in ((RE, "ok"), (RE, "approve"), (CM, "تمام")):
            c, a = self.send(jid, text, 30)
            self.assertTrue(c)
            self.assertIn(f"التصريح رقم {n} معتمد مسبقاً", a[0]["text"])
            self.assertNotIn("not", a[0]["text"].lower())

    def test_expired_licence_refused_until_owner_override(self):
        n, made = self.new(0, meta={"plate": "X", "expired": ["vehicle_registration"]})
        # I7: the owners are told once when the draft is made, not when the requester says YES
        self.assertTrue(any(x["to"] == OWNER2 and f"OVERRIDE {n}" in x["text"] for x in made))
        c, a = self.send(REQ2, "yes", 1)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.assertTrue(any(x["to"] == REQ2 and "expired" in x["text"] for x in a))
        self.assertFalse(any(x["to"] == OWNER2 for x in a), "no second ping at YES")
        c, a = self.send(REQ2, "yes", 2)
        self.assertFalse(any(x["to"] == OWNER2 for x in a), "and none on a repeated YES")
        c, a = self.send(REQ2, f"override {n}", 2)      # not an owner
        self.assertIsNone(self.rec(n)["override"])
        c, a = self.send(OWNER2, f"OVERRIDE {n}", 3)
        self.assertTrue(self.rec(n)["override"])
        self.assertTrue(any(x["to"] == REQ2 for x in a))
        self.send(REQ2, "yes", 4)
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_expired_licence_warn_policy_routes(self):
        env = Env(expired_licence_policy="warn")
        self.addCleanup(env.cleanup)
        self.env, self.e = env, Engine(env.cfg, clock=lambda: at(0))
        n, _ = self.new(0, meta={"expired": ["vehicle_registration"]})
        c, a = self.send(REQ2, "yes", 1)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        self.assertTrue(any(x["text"] == f"⚠️ GP-{n}: licence expired" for x in a))

    def test_rejection_reason_flow(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2)
        c, a = self.send(RE, f"no {n}", 3)
        self.assertIn("ما سبب", a[0]["text"])
        self.assertIn(n, a[0]["text"])
        c, a = self.send(RE, "missing item list", 4)
        self.assertEqual(self.state(n), E.REJECTED)
        self.assertEqual(self.rec(n)["reject_reason"], "missing item list")
        self.assertTrue(any(x["to"] == REQ2 and "missing item list" in x["text"] for x in a))
        self.assertTrue(any(x["to"] == OWNER2 and "missing item list" in x["text"] for x in a))
        n2, _ = self.new(5)
        self.send(REQ2, "yes", 6)
        self.send(CM, f"REJECT {n2} wrong driver", 7)
        self.assertEqual(self.rec(n2)["reject_reason"], "wrong driver")

    def test_approver_texts_rules(self):
        emoji = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
        for key, tmpl in T.APPROVER.items():
            with self.subTest(key=key):
                self.assertFalse(emoji.search(tmpl))
                self.assertNotIn("يا ", tmpl)
                self.assertIn("{first}" if key in ("which", "pick", "which_one", "pick_one") else "{n}", tmpl)
                self.assertIn("{eng}", tmpl)
        self.assertEqual(T.APPROVER["ask"].count("\n"), 2)
        self.assertEqual(set(T.REQUESTER["en"]), set(T.REQUESTER["ar"]))

    def test_arabic_requester_profile(self):
        n, acts = self.new(0, lang="ar")
        self.assertIn("📄 التصريح", acts[0]["text"])
        self.assertIn("✅ YES — إرسال للاعتماد", acts[0]["text"])


class TestSignaturesNeverLogged(Base):
    def test_no_signature_trace_in_state_logs_or_messages(self):
        out = FakeOutbox()
        n, acts = self.new(0)
        allacts = list(acts)
        for jid, text, m in ((REQ2, "yes", 1), (CM, "approve", 2), (RE, "approve", 3)):
            allacts += self.send(jid, text, m)[1]
        glue.dispatch(allacts, out, at(3))
        bad = ["secure_sigs", "cm_dummy", "re_dummy", "stamp_dummy", str(self.env.sigs)]
        sig_bytes = (self.env.sigs / "cm_dummy.png").read_bytes()[:64]
        state = Path(self.env.cfg["approvals"]["store_dir"])
        blobs = [p.read_bytes() for p in state.rglob("*") if p.is_file()]
        blobs.append(json.dumps(allacts, ensure_ascii=False).encode("utf-8"))
        blobs.append(json.dumps(out.items, ensure_ascii=False).encode("utf-8"))
        from zevbot.approvals.stamp import pdf_log
        blobs.append(json.dumps(pdf_log(self.rec(n)["files"]["final"]), ensure_ascii=False).encode("utf-8"))
        for b in blobs:
            for s in bad:
                self.assertNotIn(s.encode("utf-8"), b)
            self.assertNotIn(sig_bytes, b)
        log = pdf_log(self.rec(n)["files"]["final"])
        self.assertEqual([x["role"] for x in log], ["company_stamp", "cm", "re"])
        self.assertFalse(any(i["file"] and "sig" in Path(i["file"]).name for i in out.items))


class TestDispatch(Base):
    def test_outbox_without_classes_is_refused(self):
        n, acts = self.new(0)
        out = PlainOutbox()
        res = glue.dispatch(acts, out)
        self.assertEqual([r["status"] for r in res], ["refused"])
        self.assertEqual(out.items, [])

    def test_pdfs_only_through_approver_class(self):
        n, _ = self.new(0)
        c, acts = self.send(REQ2, "yes", 1)
        out = FakeOutbox()
        glue.dispatch(acts, out, at(1))
        for i in out.items:
            if i["file"]:
                self.assertEqual(i["klass"], "approver")
            if i["to"] == REQ2 and not i["file"]:
                self.assertEqual(i["klass"], "reply")


if __name__ == "__main__":
    unittest.main()
