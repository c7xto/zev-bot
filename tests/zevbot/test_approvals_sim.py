"""Port of the legacy bot's approvals sim.py (20+ flow checks) and sim_glue.py, on synthetic PDFs and DUMMY signatures."""
from __future__ import annotations

import itertools
import os
import unittest

import pymupdf

from zevbot.approvals import engine as E
from zevbot.approvals import glue
from zevbot.approvals.engine import Engine
from tests.fixtures.approvals_synthetic import (CM, CM_FIRST, RE, RE_FIRST, REQ, REQ2, STRANGER, Env, FakeOutbox,
                                                at)

AR = "٠١٢٣٤٥٦٧٨٩"


def ar_digits(n):
    return "".join(AR[int(d)] for d in str(n))


class Base(unittest.TestCase):
    env_over: dict = {}

    def setUp(self):
        self.env = Env(**self.env_over)
        self.addCleanup(self.env.cleanup)
        self.e = Engine(self.env.cfg, clock=lambda: at(0))
        self._ids = itertools.count(1)
        self._n = itertools.count(1001)

    def new(self, m=0, req=REQ2, key="req1", meta=None, lang="en", anchors=True):
        n = next(self._n)
        self.env.draft(n, key, anchors=anchors)
        acts = self.e.create_pass(n, req, key, meta=meta or {"plate": f"P{n}", "driver": "D", "item": "I"},
                                  lang=lang, now=at(m))
        return str(n), acts

    def send(self, jid, text, m, role=None, mid=None, ts=None):
        mid = mid or f"m{next(self._ids)}"
        return self.e.handle(jid, text, mid, at(m) if ts is None else ts, now=at(m), role=role)

    def state(self, n):
        return self.e.store.get(n)["state"]

    def rec(self, n):
        return self.e.store.get(n)


class TestAvaSim(Base):
    def test_happy_path(self):
        n, acts = self.new(0)
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]["to"], REQ2)
        self.assertIn(f"📄 Pass: *GP-{n}*", acts[0]["text"])
        self.assertIn("✅ YES — send for approval", acts[0]["text"])
        c, a = self.send(CM, "approve", 1)
        self.assertTrue(c)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED, "CM cannot approve before the requester says yes")
        self.assertFalse(any(x["to"] == CM for x in a), "nothing waits on the CM: told to the owners, not signed")
        c, a = self.send(STRANGER, "approve", 1)
        self.assertFalse(c)
        self.assertEqual(a, [], "stranger ignored")
        c, a = self.send(REQ2, "yes", 2)
        self.assertTrue(c)
        self.assertTrue(any(x["to"] == CM and x["file"] for x in a))
        self.assertEqual(self.state(n), E.AWAIT_CM)
        c, a = self.send(RE, "approve", 3)
        self.assertEqual(self.state(n), E.AWAIT_CM, "RE cannot approve while it waits for the CM")
        self.assertFalse(any(x["to"] == RE for x in a))
        c, a = self.send(CM, "APPROVE", 4)
        r = self.rec(n)
        self.assertEqual(r["state"], E.AWAIT_RE)
        self.assertTrue(r["files"]["cm"])
        self.assertTrue(any(x["to"] == RE and x["file"] == r["files"]["cm"] for x in a))
        c, a = self.send(CM, "approve", 5)
        self.assertTrue(c)
        self.assertIn("معتمد مسبقاً", a[0]["text"], "CM approving twice gets 'already signed'")
        c, a = self.send(RE, "approve", 6)
        r = self.rec(n)
        self.assertEqual(r["state"], E.DONE)
        self.assertTrue(os.path.exists(r["files"]["final"]))
        self.assertTrue(any(x["to"] == REQ2 and x["file"] == r["files"]["final"] for x in a))
        self.assertEqual([e["event"] for e in self.e.store.events(n) if e["event"] != "late_reply"],
                         ["created", "proceed", "sent_to_cm", "approved", "sent_to_re", "approved", "done"])

    def test_replayed_old_approval_ignored_then_reject_with_reason(self):
        n, _ = self.new(10)
        self.send(REQ2, "yes", 11)
        c, a = self.send(CM, "approve", 12, ts=at(5))   # timestamp before we asked
        self.assertTrue(c)
        self.assertEqual(len(a), 1)                      # never counted, never silent: one short line
        self.assertEqual(a[0]["to"], CM)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        c, a = self.send(CM, f"reject {n} wrong plate", 12)
        r = self.rec(n)
        self.assertEqual(r["state"], E.REJECTED)
        self.assertIn("wrong plate", r["reject_reason"])
        self.assertTrue(any(x["to"] == REQ2 and "wrong plate" in x["text"] for x in a))

    def test_which_pass_and_cancel_and_chat(self):
        n3, _ = self.new(20)
        n4, _ = self.new(20)
        c, a = self.send(REQ2, "yes", 21)                  # two drafts waiting: a bare OK picks none
        self.assertIn("Several passes waiting", a[0]["text"])
        self.assertEqual((self.state(n3), self.state(n4)), (E.AWAIT_PROCEED, E.AWAIT_PROCEED))
        self.send(REQ2, f"no {n4}", 21)                    # a no with the number still targets that pass
        self.assertEqual(self.state(n4), E.CANCELLED)
        self.send(REQ2, "yes", 21)
        self.assertEqual(self.state(n3), E.AWAIT_CM)
        n5, _ = self.new(21)
        self.send(REQ2, "yes", 21.5)
        c, a = self.send(CM, "approve", 22)                # two waiting on the CM: none signed
        self.assertIn("أكثر من تصريح", a[0]["text"])
        self.assertEqual((self.state(n3), self.state(n5)), (E.AWAIT_CM, E.AWAIT_CM))
        self.send(CM, f"reject {n5} wrong plate", 22)
        self.send(CM, "approve", 22)
        self.assertEqual(self.state(n3), E.AWAIT_RE)
        self.assertEqual(self.state(n5), E.REJECTED)
        c, a = self.send(REQ2, "no", 24)
        self.assertFalse(c, "bare NO with nothing waiting is normal chat")
        c, a = self.send(CM, "good morning", 24)
        self.assertTrue(c, "approver chat never reaches the model")
        self.assertTrue(a and all(x["to"] in self.env.cfg["approvals"]["owners"] for x in a))

    def test_arabic_words_why_and_reasons(self):
        n, _ = self.new(40)
        self.send(REQ2, "نعم", 41)
        self.assertEqual(self.state(n), E.AWAIT_CM)
        ask = self.e._ask(self.rec(n), "cm", None)["text"]
        self.assertEqual(ask.count("\n"), 2)
        self.assertIn(f"مهندس {CM_FIRST}", ask)
        self.assertIn(n, ask)
        self.assertIn("هل التصريح معتمد؟", ask)
        c, a = self.send(CM, f"لا {n}", 42)
        self.assertIn("ما سبب", a[0]["text"])
        self.assertEqual(self.rec(n)["awaiting_reason"], "cm")
        self.assertEqual(self.state(n), E.AWAIT_CM)
        c, a = self.send(CM, "الكمية غلط", 43)
        r = self.rec(n)
        self.assertEqual(r["state"], E.REJECTED)
        self.assertEqual(r["reject_reason"], "الكمية غلط")
        self.assertTrue(any(x["to"] == REQ2 and "الكمية غلط" in x["text"] for x in a))

        nb, _ = self.new(50)
        self.send(REQ2, "yes", 51)
        self.send(CM, f"لا {nb} اللوحة غلط", 52)
        self.assertEqual(self.state(nb), E.REJECTED)
        self.assertEqual(self.rec(nb)["reject_reason"], "اللوحة غلط")

    def test_arabic_digits_and_re_which(self):
        nc, _ = self.new(60)
        self.send(REQ2, "yes", 61)
        c, a = self.send(CM, "نعم", 62)
        self.assertEqual(self.state(nc), E.AWAIT_RE)
        self.assertIn(f"شكراً مهندس {CM_FIRST}", a[0]["text"])
        nd, _ = self.new(62)
        self.send(REQ2, "yes", 62)
        self.send(CM, "approve", 62)
        c, a = self.send(RE, "نعم", 63)
        self.assertIn("أكثر من تصريح", a[0]["text"])
        self.send(RE, f"لا {ar_digits(nd)} السائق غير مسجل", 64)    # Arabic digits in a no
        self.assertEqual(self.state(nd), E.REJECTED)
        c, a = self.send(RE, "نعم", 64)
        self.assertEqual(self.state(nc), E.DONE)
        self.assertIn(f"شكراً مهندس {RE_FIRST}", a[0]["text"])

    def test_go_ahead_expires(self):
        n, _ = self.new(70)
        self.e.due_actions(at(70 + 60 * 25))
        self.assertEqual(self.state(n), E.EXPIRED)

    def test_company_stamp_and_final_images(self):
        n, _ = self.new(80)
        c, a = self.send(REQ2, "yes", 81)
        sent = [x for x in a if x["to"] == CM][0]["file"]
        self.assertTrue(sent.endswith("__stamped.pdf"))
        draft = self.rec(n)["files"]["draft"]
        with pymupdf.open(sent) as s, pymupdf.open(draft) as d:
            base = len(d[0].get_images())
            self.assertGreater(len(s[0].get_images()), base)
        self.send(CM, "نعم", 82)
        self.send(RE, "نعم", 83)
        with pymupdf.open(self.rec(n)["files"]["final"]) as f:
            self.assertGreaterEqual(len(f[0].get_images()), base + 3)

    def test_tolerant_approver_words(self):
        for w in ["ok", "Okay", "تمام", "تماااام", "👍", "اوكي", "أوكي", "موافق", "نعم", "yes", "approved", "OK."]:
            with self.subTest(word=w):
                n, _ = self.new(90)
                self.send(REQ2, "yes", 91)
                c, a = self.send(CM, w, 92)
                self.assertTrue(c)
                self.assertEqual(self.state(n), E.AWAIT_RE)
                self.send(RE, "approve", 92)   # clear the queue so the next word has one pass waiting

    def test_other_approver_words_are_not_an_ok(self):
        n, _ = self.new(90)
        self.send(REQ2, "yes", 91)
        for w in ["✅", "tamam", "ايوه", "sure", "approve it", "ok 👍"]:
            self.send(CM, w, 92)
            self.assertEqual(self.state(n), E.AWAIT_CM, w)

    def test_requester_go_ahead_strict(self):
        n, _ = self.new(95)
        for w in ["approve", "approved", "موافق"]:              # approver-only words never send a pass
            c, a = self.send(REQ2, w, 96)
            self.assertEqual(self.state(n), E.AWAIT_PROCEED, w)
        self.send(REQ2, "ok", 97)                               # one-word OK rule: ok is the go-ahead
        self.assertEqual(self.state(n), E.AWAIT_CM)
        for chat in ["good morning", "ok but the plate is wrong", "تمام بس الكمية غلط", "what time is the truck leaving"]:
            c, a = self.send(CM, chat, 98)
            self.assertEqual(self.state(n), E.AWAIT_CM, chat)
            self.assertLessEqual(len([x for x in a if x["to"] == CM]), 1, "at most the one 'reply OK' line")
        c, a = self.send(CM, f"👎 {n}", 99)
        self.assertEqual(self.rec(n)["awaiting_reason"], "cm")

    def test_final_to_requester_only(self):
        n, _ = self.new(100)
        self.send(REQ2, "yes", 101)
        self.send(CM, "ok", 102)
        c, a = self.send(RE, "تمام", 103)
        self.assertEqual({x["to"] for x in a if x["file"]}, {REQ2})

    def test_draft_tamper_blocks(self):
        n, _ = self.new(30)
        with open(self.rec(n)["files"]["draft"], "ab") as f:
            f.write(b"\n%tamper")
        c, a = self.send(REQ2, "yes", 31)
        self.assertIn("changed", a[0]["text"])
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)

    def test_reminder_and_escalation(self):
        n, _ = self.new(0)
        self.send(REQ2, "yes", 1)
        self.send(CM, "approve", 2)
        acts = self.e.due_actions(at(2 + 121))
        self.assertTrue(any(x["to"] == RE and "تذكير" in x["text"] and n in x["text"] and x["file"] for x in acts))
        acts = self.e.due_actions(at(2 + 361))
        self.assertTrue(any(x["to"] == REQ and "waited" in x["text"] for x in acts))

    def test_stamper_refuses_blank_pdf(self):
        from zevbot.approvals import stamp as S
        blank = self.env.tmp / "blank.pdf"
        d = pymupdf.open()
        d.new_page()
        d.save(str(blank))
        d.close()
        with self.assertRaises(S.StampRefused):
            S.stamp_signature(blank, self.env.tmp / "x.pdf", "cm", self.env.sigs / "cm_dummy.png", at(0), "9", "x")


class TestAvaSimGlue(Base):
    def ev(self, chat, text, m, mid):
        return {"type": "message", "chat_jid": chat, "message_id": mid, "sender": chat, "is_from_me": False,
                "content": text, "media_type": "", "timestamp": at(m), "history": False}

    def test_glue(self):
        n, acts = self.new(0)
        out = FakeOutbox()
        res = glue.dispatch(acts, out, at(0))
        self.assertEqual([i["to"] for i in out.items], [REQ2])
        self.assertEqual(res[0]["klass"], "reply")
        glue._engines.clear()
        cfg = self.env.cfg
        eng = glue.engine_for(cfg)
        eng.clock = lambda: at(1)
        r = glue.interceptor(self.ev(REQ2, "yes", 1, "a1"), "site", cfg)
        self.assertTrue(r["handled"])
        self.assertIsNone(glue.interceptor(self.ev(REQ2, "thanks bro", 1, "a2"), "site", cfg), "chat kept")
        self.assertEqual(eng.store.get(n)["state"], E.AWAIT_CM)
        out = FakeOutbox()
        glue.dispatch(r["actions"], out, at(1))
        self.assertTrue(any(i["to"] == CM and i["klass"] == "approver" and i["file"] for i in out.items))
        self.assertTrue(any(i["to"] == REQ2 and i["klass"] == "reply" for i in out.items))
        r2 = glue.interceptor(self.ev(REQ2, "yes", 1, "a1"), "site", cfg)
        self.assertTrue(r2["handled"] and r2["actions"] == [], "same message id never handled twice")
        eng.clock = lambda: at(5)
        r = glue.interceptor(self.ev(CM, "approve", 5, "c1"), "approver", cfg)
        self.assertTrue(r["handled"])
        self.assertEqual(eng.store.get(n)["state"], E.AWAIT_RE)
        r = glue.interceptor(self.ev(RE, "approve", 6, "r1"), "approver", cfg)
        self.assertEqual(eng.store.get(n)["state"], E.DONE)
        self.assertTrue(os.path.exists(eng.store.get(n)["files"]["final"]))
        r = glue.interceptor(self.ev(CM, "hello", 7, "c2"), "approver", cfg)
        self.assertTrue(r["handled"], "approver chat never reaches the model")
        self.assertIsNone(glue.interceptor(self.ev("120363000000000000@g.us", "yes", 7, "g1"), "site", cfg))
        glue._engines.clear()

    def test_register_uses_hooks(self):
        from zevbot import hooks
        fn = glue.register(self.env.cfg)
        self.addCleanup(hooks.unregister_interceptor, fn)
        self.assertIn(fn, hooks.interceptors())

    def test_disabled_does_nothing(self):
        cfg = {"approvals": dict(self.env.cfg["approvals"], enabled=False)}
        self.assertIsNone(glue.interceptor(self.ev(REQ2, "yes", 1, "x1"), "site", cfg))
        self.assertEqual(glue.tick(cfg, FakeOutbox()), [])


if __name__ == "__main__":
    unittest.main()
