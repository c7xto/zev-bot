"""Test mode: every copy sent to the CM / RE and the final signed copy carries 'TEST – NOT VALID' on every page,
on top of stamp and signatures, with TEST in the PDF title; no clean signed copy stays on disk. Live: none."""
from __future__ import annotations

from pathlib import Path

import pymupdf

from zevbot.approvals import engine as E
from zevbot.approvals import stamp as S
from zevbot.approvals.engine import ApprovalError, Engine
from zevbot.approvals.store import sha256_file
from tests.zevbot.test_approvals_sim import Base
from tests.fixtures.approvals_synthetic import OWNER2, REQ, REQ2, Env, at

WM = "TEST – NOT VALID"


def title(path):
    with pymupdf.open(path) as d:
        return d.metadata.get("title") or ""


def wm_drawn_last(path):
    """On every page all watermark spans (semi-transparent text) are drawn after the last image (stamp and
    signatures), i.e. on top of them. Uses the content sequence numbers of get_bboxlog / get_texttrace."""
    with pymupdf.open(path) as d:
        for p in d:
            ops = [op[0] for op in p.get_bboxlog()]
            last_img = max([i for i, o in enumerate(ops) if "image" in o], default=-1)
            wm = [t["seqno"] for t in p.get_texttrace() if t.get("opacity", 1) < 1]
            if not wm or min(wm) <= last_img:
                return False
    return True


class TestModeWatermark(Base):
    def setUp(self):
        super().setUp()
        self.env.cleanup()
        self.env = Env(mode="test", cm_jid=REQ, re_jid=OWNER2)
        self.addCleanup(self.env.cleanup)
        self.e = Engine(self.env.cfg, clock=lambda: at(0))

    def _new(self, n, pages=2):
        self.env.draft(n, pages=pages)
        self.e.create_pass(n, REQ2, "req1", now=at(0))
        return str(n)

    def test_cm_re_and_final_copies_watermarked_on_every_page(self):
        n = self._new(1101)
        c, a = self.send(REQ2, "yes", 1)
        to_cm = [x["file"] for x in a if x["to"] == REQ and x["file"]]
        self.assertEqual(len(to_cm), 1)
        self.assertTrue(to_cm[0].endswith("__TEST.pdf"))
        self.assertEqual(S.has_watermark(to_cm[0]), [True, True])
        self.assertIn("TEST", title(to_cm[0]))
        c, a = self.send(REQ, "approve", 2, role="admin")
        to_re = [x["file"] for x in a if x["to"] == OWNER2 and x["file"]][0]
        self.assertEqual(S.has_watermark(to_re), [True, True])
        self.assertTrue(wm_drawn_last(to_re), "watermark on top of stamp and CM signature")
        c, a = self.send(OWNER2, "approve", 3, role="admin")
        r = self.rec(n)
        final = r["files"]["final"]
        self.assertEqual(r["state"], E.DONE)
        self.assertTrue(any(x["file"] == final for x in a))
        self.assertEqual(S.has_watermark(final), [True, True])
        self.assertIn("TEST", title(final))
        self.assertTrue(wm_drawn_last(final))
        self.assertEqual(S.missing_anchors(final), [], "anchors still found under the watermark")
        self.assertEqual([x["role"] for x in S.pdf_log(final)], ["company_stamp", "cm", "re"])

    def test_no_clean_signed_copy_left_on_disk(self):
        n = self._new(1102, pages=1)
        self.send(REQ2, "yes", 1)
        self.send(REQ, "approve", 2, role="admin")
        self.send(OWNER2, "approve", 3, role="admin")
        r = self.rec(n)
        self.assertEqual([r["files"][k] for k in ("stamped", "cm", "re")], [None, None, None])
        folder = Path(r["files"]["draft"]).parent
        for pdf in folder.glob("*.pdf"):
            if S.pdf_log(pdf):                                  # carries a stamp or a signature
                self.assertTrue(all(S.has_watermark(pdf)), pdf.name)
        self.assertIn("test_clean_copies_deleted", [e["event"] for e in self.e.store.events(n)])

    def test_rejected_and_expired_test_passes_leave_no_clean_stamp(self):
        n1 = self._new(1103, 1)
        self.send(REQ2, "yes", 1)
        n2 = self._new(1104, 1)
        self.send(REQ2, "yes", 1)
        self.send(REQ, f"reject {n1} wrong plate", 2, role="admin")
        self.e.due_actions(at(1 + 24 * 60))
        for n in (n1, n2):
            stamped = Path(self.rec(n)["files"]["draft"]).with_name(f"GP-{n}__stamped.pdf")
            self.assertFalse(stamped.exists(), n)
            self.assertTrue(all(S.has_watermark(self.rec(n)["files"]["stamped_test"])))

    def test_reminder_sends_the_watermarked_copy(self):
        n = self._new(1105, 1)
        self.send(REQ2, "yes", 1)
        acts = self.e.due_actions(at(1 + 121))
        f = [x["file"] for x in acts if x["to"] == REQ and x["file"]][0]
        self.assertTrue(all(S.has_watermark(f)))

    def test_recorded_sha_matches_every_sent_copy(self):
        n = self._new(1106, 1)
        self.send(REQ2, "yes", 1)
        self.send(REQ, "approve", 2, role="admin")
        r = self.rec(n)
        for kind in ("stamped_test", "cm_test"):
            self.assertEqual(sha256_file(r["files"][kind]), r["sha"][kind], kind)

    def test_sidecar_and_sha_rules_still_hold(self):
        self.env.draft(1107, signed=True)
        with self.assertRaises(ApprovalError):
            self.e.create_pass(1107, REQ2, "req1", now=at(0))
        n = self._new(1108, 1)
        with open(self.rec(n)["files"]["draft"], "ab") as f:
            f.write(b"\n%x")
        self.send(REQ2, "yes", 1)
        self.assertEqual(self.state(n), E.AWAIT_PROCEED)
        self.send(REQ2, f"no {n}", 1)                         # one draft waiting at a time: the OK has no number
        n2 = self._new(1109, 1)
        self.send(REQ2, "yes", 1)
        with open(self.rec(n2)["files"]["stamped"], "ab") as f:      # clean working file changed
            f.write(b"\n%x")
        self.send(REQ, "approve", 2, role="admin")
        self.assertEqual(self.state(n2), E.AWAIT_CM)
        self.assertIsNone(self.rec(n2)["files"]["cm"])


class LiveModeNoWatermark(Base):
    def test_live_copies_have_no_watermark(self):
        self.env.draft(1201, pages=2)
        self.e.create_pass(1201, REQ2, "req1", now=at(0))
        c, a = self.send(REQ2, "yes", 1)
        from tests.fixtures.approvals_synthetic import CM, RE
        sent = [x["file"] for x in a if x["file"]]
        self.send(CM, "approve", 2)
        self.send(RE, "approve", 3)
        r = self.rec("1201")
        for f in sent + [r["files"]["cm"], r["files"]["final"]]:
            self.assertEqual(S.has_watermark(f), [False, False], f)
            self.assertNotIn("TEST", title(f))
        self.assertFalse(list(Path(r["files"]["draft"]).parent.glob("*__TEST.pdf")))
        self.assertTrue(Path(r["files"]["stamped"]).exists(), "live keeps its working files")
