"""Owner feedback on the live captions (12 Nov): stacked bold layout for every stage, readable file names, and
approval-flow lines that are never dropped by the rate limit."""
import unittest

from zevbot.approvals import engine as E
from zevbot.approvals import texts as T
from zevbot.outbox import SAFE_FILE_NAME

from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER

HEAD_AR = "📄 التصريح: *TEST-4*\n🚚 اللوحة: *DUBAI-Z-90001*\n👤 السائق: *ALPHA TESTER*\n📦 المواد: *خشب 5 قطع*"


class TestCaptionText(unittest.TestCase):
    def card(self, lang, kind, **kw):
        return T.card(lang, kind, "TEST-4", 4, "DUBAI-Z-90001", "ALPHA TESTER",
                      "خشب 5 قطع" if lang == "ar" else "Generator: 1", **kw)

    def test_every_stage_english(self):
        head = "📄 Pass: *TEST-4*\n🚚 Plate: *DUBAI-Z-90001*\n👤 Driver: *ALPHA TESTER*\n📦 Material: *Generator: 1*"
        self.assertEqual(self.card("en", "created"), head + "\n\n✅ YES — send for approval\n"
                         "✏️ EDIT — change material, plate or driver\n❌ NO 4 — cancel")
        self.assertEqual(self.card("en", "ask_cm"), head + "\n🕐 Waiting for CM approval\n\n✅ APPROVE\n❌ REJECT 4 + reason")
        self.assertEqual(self.card("en", "ask_re"),
                         head + "\n✍️ CM approved · waiting for RE\n\n✅ APPROVE\n❌ REJECT 4 + reason")
        self.assertEqual(self.card("en", "done"), head + "\n✅ Approved by CM and RE")
        self.assertEqual(self.card("en", "rejected", role="RE", reason="wrong truck"),
                         head + "\n❌ Rejected by RE: wrong truck")

    def test_every_stage_arabic(self):
        self.assertEqual(self.card("ar", "done"), HEAD_AR + "\n✅ تم الاعتماد من مدير المشروع والمهندس المقيم")
        self.assertEqual(self.card("ar", "rejected", role="مدير المشروع", reason="خطأ"),
                         HEAD_AR + "\n❌ مرفوض من مدير المشروع: خطأ")
        self.assertTrue(self.card("ar", "created").startswith(HEAD_AR + "\n\n✅ YES — إرسال للاعتماد"))

    def test_bold_cannot_be_broken_and_empty_values_are_left_out(self):
        c = T.card("en", "done", "TEST-4", 4, "", "", "pipes *2*")
        self.assertEqual(c, "📄 Pass: *TEST-4*\n📦 Material: *pipes 2*\n✅ Approved by CM and RE")

    def test_file_names(self):
        for stage, word in (("draft", "Draft"), ("for_cm", "For CM"), ("for_re", "For RE"), ("final", "Approved")):
            name = T.file_name("TEST-4", "SHARJAH-55158", stage)
            self.assertEqual(name, f"Gate Pass TEST-4 - SHARJAH-55158 - {word}.pdf")
            self.assertTrue(SAFE_FILE_NAME.match(name))
        odd = T.file_name("TEST-4", "دبي 1234 / x:y", "draft")
        self.assertTrue(SAFE_FILE_NAME.match(odd), odd)            # Windows / outbox-safe
        self.assertEqual(T.file_name("TEST-4", "", "final"), "Gate Pass TEST-4 - Approved.pdf")


class TestApprovalLinesNeverDropped(FlowCase):
    def test_cm_line_and_pdfs_held_by_the_rate_limit_still_arrive(self):
        self.p.outbox.rate_max = 2                 # a tight global limit, like the live 5 / 60 s that ate the line
        logged = []
        self.p.outbox.log = logged.append
        self.photo(caption="gate pass, Wood 5 logs")
        for _ in range(3):
            self.clock.t += 61
            self.p.pump()
        self.say("YES")
        self.say("APPROVE")                        # the owner is the CM in test mode
        for _ in range(4):
            self.clock.t += 61
            self.p.pump()
        self.assertEqual(self.rec(4)["state"], E.AWAIT_RE)
        self.assertIn("✍️ CM approved, now with the RE", self.texts(OWNER))
        rows = self.state.con.execute("SELECT status, reason FROM outbox").fetchall()
        self.assertFalse([r for r in rows if "rate" in (r[1] or "") and r[0] != "deferred" and r[0] != "sent"])
        self.assertEqual(self.p.outbox.deferred, [])
        self.assertTrue(any(x.startswith("outbox deferred:") for x in logged), "the limit really held something")
