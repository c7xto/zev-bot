"""Router rules added from the benchmark misses (v1.0): submittal phrasings / typos / refs / Arabic, DC topic
names, gate pass typos, chat about the bot. Gate pass precision: material lines in an open request stay GATEPASS."""
import unittest

from zevbot import router as RT


class TestMoreRules(unittest.TestCase):
    def setUp(self):
        self.r = RT.Router({}, classify=None, learned={"version": 0})

    def intent(self, text, role="owner", open_request=False):
        return self.r.route(text, "", role, open_request=open_request).intent

    def test_submittal_phrasings_route_to_dc(self):
        for t in ("staus of MAT-ZLA-0042", "mat-zla-0042", "any news on SD-GEO-0001", "is MS-CIV-0003 responded",
                  "did the consultant respond to RFI-STR-0007", "what happened with the paving joint",
                  "whats happening with quillcel slope", "irrigation valve chamber status", "open NCRs",
                  "which RFIs are still under review", "planter wall shop drawing",
                  "concrete pour sequence method statment staus", "check gmail again", "timeline of WIR-ELE-0012",
                  "so the consultant uh did they return the quillcell thing or not yet",
                  "شو صار على MAT-ZLA-0042", "وش صار على الكويلسل", "في تحديث على الانارة الخارجية",
                  "حالة اعتماد العشب الصناعي", "mark SD-GEO-0001 as approved"):
            self.assertEqual(self.intent(t), RT.DC_LOOKUP, t)

    def test_topic_name_alone_outside_a_request(self):
        for t in ("quillcel", "quillcell", "artificial turf", "luminaire"):
            self.assertEqual(self.intent(t), RT.DC_LOOKUP, t)
        self.assertNotEqual(self.intent("Doka"), RT.DC_LOOKUP)

    def test_open_request_material_lines_stay_gatepass(self):
        for t in ("quillcell 75 rolls", "quillcel 75 rolls", "artificial grass 40 rolls on this one",
                  "light fittings 12 boxes", "Steel bending mechine - 1 number", "Doka 450", "tower crane parts",
                  "remove the (quantity not stated) and one image of the truck in the 2nd page is enough"):
            self.assertEqual(self.intent(t, open_request=True), RT.GATEPASS, t)

    def test_gate_pass_typos(self):
        for t in ("gatepas for the trailer pls", "gate pss for doka shuttering", "need a get pass for the truck",
                  "Do the pass", "can u prepare the pass for the cuplock", "جيت باس للتريلا اللي برا",
                  "pass for the generator going back to the rental company", "any update on the gate pass?"):
            self.assertEqual(self.intent(t), RT.GATEPASS, t)
        self.assertEqual(self.intent("gatepas for the trailer", role="director"), RT.CHAT)   # no gate pass rights

    def test_chat_about_the_bot_is_not_a_submittal_question(self):
        for t in ("?", "??????", "so?", "Ur back?", "Can u reply faster?", "Hey can u respond?", "Whats the issue?",
                  "can u read the images and text above?"):
            self.assertEqual(self.intent(t), RT.CHAT, t)
        self.assertEqual(self.intent("is quillcell approved?"), RT.DC_LOOKUP)

    def test_no_dc_rights_means_chat(self):
        self.assertEqual(self.intent("staus of MAT-ZLA-0042", role="site"), RT.CHAT)

    def test_cancel_with_open_request_is_the_gate_pass_flow_in_the_bench_adapter(self):
        r = self.r.classify_message("cancel", [], {"open_gatepass": True})
        self.assertEqual(r["intent"], RT.GATEPASS)
        r = self.r.classify_message("no 1016", [], {"open_gatepass": True})
        self.assertEqual(r["intent"], RT.APPROVAL_COMMAND)
        r = self.r.classify_message("cancel", [], {"open_gatepass": True, "pending_approval": True})
        self.assertEqual(r["intent"], RT.APPROVAL_COMMAND)
