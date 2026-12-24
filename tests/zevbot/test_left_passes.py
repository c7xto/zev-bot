"""Leftover findings about gate passes and approvals (24 Dec). All names, plates and passes are synthetic."""
from __future__ import annotations

from zevbot.gatepass import flow as F
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.test_gp_identity import SmartChat, drafts

_P, _M = "plate DUBAI Z 90001", "cement 20 bags"


class TestDriverAfterAHarmlessWord(SmartChat):
    ASK = (f"driver reached, Bravo Sample, {_P}, {_M}", f"driver reached, {_P}, Bravo Sample, {_M}",
           f"Bravo Sample, driver reached, {_P}, {_M}", f"driver reached, Bravo, {_P}, {_M}",
           f"chauffeur Bravo Sample, {_P}, {_M}", f"chauffeur is Bravo Sample from night shift, {_P}, {_M}")

    def setUp(self):
        super().setUp()
        self.reader.name = ""                       # no name on any card photo

    def test_the_other_name_never_brings_the_stored_driver(self):
        for text in self.ASK:
            got = F.split_text(text, known=lambda n: n.lower().startswith("bravo"))     # a registered driver
            self.assertTrue(got["unread"] or got["driver"] == "Bravo Sample", text)
        self.photo(run=False)
        mark = self.mark()
        self.say(self.ASK[0])
        self.settle()
        self.assertEqual(drafts(self, mark), [])
        self.assertIn("Confirm the driver", str(self.texts(start=mark)))

    def test_no_name_stays_quiet(self):
        for text in (f"driver reached, {_P}", f"driver reached, {_P}, {_M}", f"driver reached, please, {_P}, thanks",
                     f"السائق وصل، {_P}، {_M}"):
            self.assertFalse(F.split_text(text)["unread"], text)


class TestNameOrLoad(SmartChat):
    def test_a_material_without_a_quantity_is_not_a_name(self):
        for text in (f"driver reached, {_P}, wood", f"driver reached, {_P}, scaffolding pipes"):
            self.assertFalse(F.split_text(text)["unread"], text)

    def test_a_name_glued_to_the_load_is_asked(self):
        for text in (f"driver reached, Bravo Sample {_P} {_M}", f"driver reached, Bravo Sample {_M}, {_P}"):
            self.assertTrue(F.split_text(text)["unread"], text)


class TestOnlyANameIsAsked(SmartChat):
    def test_loads_and_status_words_are_quiet(self):
        for word in ("debris", "scrap", "waste material", "soil", "furniture", "AC units", "urgent", "main gate",
                     "اسمنت", "خشب", "حديد", "مضخة"):
            self.assertFalse(F.split_text(f"driver reached, {_P}, {word}")["unread"], word)

    def test_a_said_or_two_word_name_is_asked(self):
        for text in (f"driver reached, {_P}, his name is Bravo Sample", f"driver reached, name: Bravo Sample, {_P}",
                     f"driver reached, {_P}, {_M} Bravo Sample"):
            got = F.split_text(text)
            self.assertTrue(got["unread"] or got["driver"] == "Bravo Sample", text)


class TestOldFlowDriverQuestion(FlowCase):
    """Smart read off: the answer to the driver question is always taken or asked about, never looped or dropped."""
    def _start(self, text):
        self.photo(plate_text="", run=False)
        self.say(text)
        self.settle()

    def _after(self, text) -> str:
        mark = self.mark()
        self.say(text)
        self.settle()
        return str(self.transcript(start=mark))

    def test_another_drivers_name_does_not_loop_on_driver_needed(self):
        self._start("gate pass, plate DUBAI Z 90001, cement 20 bags, driver Alp")
        said = self._after("Bravo Sample")
        self.assertIn("Confirm the driver", said)
        self.assertNotIn("Driver needed", said)
        self.assertIn("Driver ID needed", self._after("NO"))             # the card leads on, never back to the question

    def test_a_registered_name_with_an_ordinary_word_is_taken(self):
        self._start("gate pass, plate DUBAI K 55555, cement 20 bags")
        self.assertIn("HOTEL ONE", self._after("Hotel One"))

    def test_a_new_name_after_the_confirm_card_is_answered(self):
        self._start("gate pass, plate DUBAI Z 90001, cement 20 bags, driver Alp")
        self.assertIn("Confirm the driver", self._after("driver Charlie Newman"))
