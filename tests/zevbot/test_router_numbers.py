"""Router: a message that is only an item number with item cues, a document type and status words ("item 12", "رقم 12 معتمد")
is a document-control question, in English and Arabic alike (zevbot.dc.numbers.asks_about_item). Everything else with a
number (trucks, plates, POs, quantities, approval words) keeps its old route."""
import unittest

from zevbot import router as RT


class TestItemNumberRoute(unittest.TestCase):
    def setUp(self):
        self.r = RT.Router({}, classify=None, learned={"version": 0})

    def route(self, text, role="owner", **kw):
        return self.r.route(text, "", role, **kw)

    def test_item_cues_take_the_new_rule_in_both_languages(self):
        for t in ("item 12", "ref 12", "رقم 12", "بند 12", "البند 12", "رقم 12 معتمد", "المرجع 12"):
            r = self.route(t)
            self.assertEqual((r.intent, r.rule), (RT.DC_LOOKUP, "item_number"), t)

    def test_other_phrasings_still_route_to_dc(self):
        for t in ("SD 12", "MAT 3", "is item 12 pending?", "هل البند 12 معلق؟", "12 رجع؟", "رقم 33 معتمد؟"):
            self.assertEqual(self.route(t).intent, RT.DC_LOOKUP, t)

    def test_arabic_matches_english(self):
        for en, ar in (("item 12", "بند 12"), ("ref 12", "المرجع 12"), ("is item 12 pending?", "هل البند 12 معلق؟"),
                       ("12 returned?", "12 رجع؟"), ("item 12 approved", "رقم 12 معتمد")):
            a, b = self.route(en), self.route(ar)
            self.assertEqual((a.intent, a.rule), (b.intent, b.rule), (en, ar))

    def test_gate_pass_and_other_messages_with_numbers_are_not_taken(self):
        for t in ("Truck no 4521 leaving with 20 bags", "truck no 4521", "plate no 12345", "vehicle number 54321",
                  "سيارة رقم 12345", "شاحنة رقم 4521 طالعة", "need material 12 bags", "material 20 pcs going out",
                  "I request 12 bags of cement", "request 5 trucks", "sample 3 pieces", "item 3 pallets leaving site",
                  "رقم 12 كيس", "PO no 4500", "PO # 4500", "LPO #4500", "invoice no 123", "villa no 12", "floor no 3",
                  "mobile number 55512", "about 12", "it is 12", "done 12", "A 5", "وصل 12", "12", "#12", "#1014",
                  "CM 12", "PO 4500", "12 pcs", "I need 12 bags"):
            self.assertNotEqual(self.route(t).rule, "item_number", t)

    def test_approval_shaped_messages_keep_their_route(self):
        for t in ("approve 12", "no 12", "NO 1014", "status 12", "حالة 12", "edit 12", "ok 12"):
            self.assertEqual(self.route(t).intent, RT.APPROVAL_COMMAND, t)
        for t in ("#12 ok", "item 12 ok", "approve item 12", "gp no 1014"):
            self.assertNotEqual(self.route(t).rule, "item_number", t)
            r = self.route(t, pending_approval=True)
            self.assertNotEqual(r.rule, "item_number", t)

    def test_a_role_without_dc_rights_is_not_forced_to_chat_by_this_rule(self):
        for t in ("item 12", "رقم 12", "number 4521", "material 20"):
            self.assertNotEqual(self.route(t, role="site").rule, "item_number", t)

    def test_status_only_weak_noun_and_plate_sized_messages_are_left_to_the_classifier(self):
        for t in ("1016 status", "1016 approved", "1016 pending", "12 pending", "12 open and 3 closed", "open 24",
                  "accepted 20", "material 20", "material request 5", "request 1016", "sample 3", "drawing 4", "doc 2",
                  "number 54321", "num 4521", "رقم 54321", "الرقم 55512", "MT 12", "MT 4521", "1016 حالة"):
            self.assertNotEqual(self.route(t).rule, "item_number", t)

    def test_an_open_request_owns_the_next_message(self):
        for t in ("item 12", "رقم 12", "ref 12"):
            r = self.route(t, open_request=True)
            self.assertNotEqual(r.rule, "item_number", t)
            self.assertEqual(r.intent, RT.GATEPASS, t)


if __name__ == "__main__":
    unittest.main()
