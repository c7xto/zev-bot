"""Owner additions: company stamp exactly once, owners playing CM / RE in test mode, late delivery after PC-off."""
from __future__ import annotations

import pymupdf

from zevbot.approvals import engine as E
from zevbot.approvals import glue
from zevbot.approvals import stamp as S
from zevbot.approvals.engine import Engine
from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import CM, OWNER2, RE, REQ, REQ2, Env, at

H = 60  # minutes


def images(path):
    with pymupdf.open(path) as d:
        return {x[0] for x in d[0].get_images()}


class TestCompanyStamp(Base):
    def test_stamp_exactly_once_and_before_cm_signature(self):
        n, _ = self.new(0)
        draft = self.rec(n)["files"]["draft"]
        base = images(draft)
        self.send(REQ2, "yes", 1)
        r = self.rec(n)
        self.assertEqual(len(images(r["files"]["stamped"]) - base), 1, "stamp added once")
        self.assertEqual([x["role"] for x in S.pdf_log(r["files"]["stamped"])], ["company_stamp"])
        self.send(CM, "approve", 2)
        self.send(RE, "approve", 3)
        final = self.rec(n)["files"]["final"]
        self.assertEqual(len(images(final) - base), 3, "stamp + CM + RE, no second stamp")
        self.assertEqual([x["role"] for x in S.pdf_log(final)], ["company_stamp", "cm", "re"])

    def test_no_stamp_unless_going_for_approval(self):
        n1, _ = self.new(0)
        n2, _ = self.new(0, meta={"expired": ["vehicle_registration"]})
        n3, _ = self.new(0)
        self.send(REQ2, f"no {n1}", 1)                    # cancelled
        self.send(REQ2, "yes", 1)                   # held: expired licence
        self.e.due_actions(at(25 * H))                    # n3 expires untouched
        for n in (n1, n2, n3):
            r = self.rec(n)
            self.assertIsNone(r["files"]["stamped"], n)
            from pathlib import Path
            self.assertFalse(Path(r["files"]["draft"]).with_name(f"GP-{n}__stamped.pdf").exists())

    def test_stamper_refuses_second_stamp(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        with self.assertRaises(S.StampRefused):
            S.stamp_company(self.rec(n)["files"]["stamped"], self.env.tmp / "twice.pdf",
                            self.env.sigs / "stamp_dummy.png")


class TestOwnersPlayApprovers(Base):
    """Test phase: the owner (REQ) plays the CM, the second owner (OWNER2) plays the RE."""

    def setUp(self):
        super().setUp()
        self.env.cleanup()
        self.env = Env(mode="test", cm_jid=REQ, re_jid=OWNER2, approvers={
            "cm": {"jids": [CM], "name": "CM Test", "first_name_ar": "سامر", "signature_file": "cm_dummy.png"},
            "re": {"jids": [RE], "name": "RE Test", "first_name_ar": "خالد", "signature_file": "re_dummy.png"}})
        self.addCleanup(self.env.cleanup)
        self.e = Engine(self.env.cfg, clock=lambda: at(0))

    def test_test_mode_uses_only_owner_numbers(self):
        self.assertEqual(self.e.roles_of(REQ), ["cm"])
        self.assertEqual(self.e.roles_of(OWNER2), ["re"])
        self.assertEqual(self.e.roles_of(CM), [], "a non-owner number never approves in test mode")

    def test_owner_who_is_requester_and_cm(self):
        n, _ = self.new(0, req=REQ)
        c, a = self.send(REQ, "yes", 1)
        self.assertTrue(any(x["to"] == REQ and x["file"] for x in a), "the CM copy goes to the owner playing CM")
        c, a = self.send(REQ, "what is the status of the shop drawings?", 2, role="admin")
        self.assertFalse(c, "other text from an owner-approver still goes to the model")
        self.assertEqual(a, [])
        c, a = self.send(CM, "approve", 2)
        self.assertEqual(self.state(n), E.AWAIT_CM, "the configured-but-not-active CM number is ignored")
        c, a = self.send(REQ, "approve", 3, role="admin")
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        c, a = self.send(OWNER2, "ok", 4, role="admin")
        self.assertEqual(self.state(n), E.DONE)

    def test_interceptor_routes_only_approval_words(self):
        glue._engines.clear()
        self.addCleanup(glue._engines.clear)
        n, _ = self.new(0, req=REQ2)
        eng = glue.engine_for(self.env.cfg)
        ev = lambda chat, text, m, mid: {"chat_jid": chat, "message_id": mid, "content": text,  # noqa: E731
                                         "timestamp": at(m), "is_from_me": False}
        eng.clock = lambda: at(1)
        glue.interceptor(ev(REQ2, "yes", 1, "a"), "site", self.env.cfg)
        eng.clock = lambda: at(2)
        self.assertIsNone(glue.interceptor(ev(REQ, "good morning, any update?", 2, "b"), "admin", self.env.cfg))
        r = glue.interceptor(ev(REQ, "approve", 2, "c"), "admin", self.env.cfg)
        self.assertTrue(r["handled"])
        self.assertEqual(eng.store.get(n)["state"], E.AWAIT_RE)


class TestLateDelivery(Base):
    def _at_cm(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        return n

    def test_late_delivered_reply_counts(self):
        n = self._at_cm()
        c, a = self.send(CM, "approve", 10 * H, ts=at(3 * H))   # written at 3 h, delivered at 10 h
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_RE)
        self.assertEqual(self.rec(n)["approved"]["cm"]["at"], at(3 * H), "signed with the reply's own time")
        self.assertFalse(any("تذكير" in x["text"] and x["to"] == CM for x in a), "no stale reminder to the CM")

    def test_reply_written_before_expiry_delivered_after_counts(self):
        n = self._at_cm()
        self.send(CM, "ok", 26 * H, ts=at(23 * H))
        self.assertEqual(self.state(n), E.AWAIT_RE)

    def test_reply_written_after_expiry_does_not_count(self):
        n = self._at_cm()
        c, a = self.send(CM, "approve", 26 * H, ts=at(25 * H))
        self.assertEqual(self.state(n), E.EXPIRED)
        self.assertIsNone(self.rec(n)["files"]["cm"])
        self.assertTrue(any("انتهت مدته" in x["text"] for x in a if x["to"] == CM))

    def test_message_older_than_request_is_replay(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 2 * H)
        c, a = self.send(CM, "approve", 9 * H, ts=at(H))
        self.assertEqual(self.state(n), E.AWAIT_CM)

    def test_timers_due_while_off_fire_once_on_startup(self):
        n = self._at_cm()
        boot = Engine(self.env.cfg, clock=lambda: at(0))                                  # process starts after 7 h off
        first = boot.due_actions(at(7 * H))
        self.assertEqual(len([x for x in first if x["to"] == CM]), 1)
        self.assertEqual(len([x for x in first if x["to"] in (REQ, OWNER2)]), 2)
        self.assertEqual(boot.due_actions(at(7 * H + 5)), [])
        self.assertEqual(Engine(self.env.cfg, clock=lambda: at(0)).due_actions(at(7 * H + 10)), [])
