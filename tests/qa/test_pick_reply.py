"""A choice the bot offers in free text is a real numbered pick (owner, live 24 Nov 08:00, 1:1 chat; branch claude/pick-reply).

The owner's voice note asked about a water-features submittal and said hello. The chat model answered with ONE card headed
by the first candidate, an "Answer:" row for the greeting, two documents and "Which one should I send, 0003 or 0006?".
No pick was recorded, so the owner's "003" reached the router, which asked "Gate pass or submittal status?".

  * the card: a neutral heading while it still asks which one, the greeting is not an "Answer:" row;
  * the responder path records the offered refs as a TopicPicks entry (owner / admin only);
  * a short reply resolves it: 003, 0003, 3, PRQ-LAN-0003, LAN-0003, the first, the second, a swipe-reply;
  * a number that matches none of the refs is an ordinary message; an expired pick resolves nothing;
  * a ref-like reply with a live pick never gets the router's gate-pass question.

Synthetic references, titles and numbers only; no WhatsApp send, no network, no `claude -p`."""
from __future__ import annotations

import unittest

from zevbot import housestyle as HS
from zevbot import responder as RS
from zevbot import transmittals as TX
from tests.zevbot import test_responder_pilot as RP
from tests.zevbot import test_transmittals as T0
from tests.zevbot.helpers import OWNER, SECOND
from tests.qa import test_chat_acts as CA

CS = T0.CS
R3, R6 = "HVP-PLAZA-PRQ-LAN-NGB-KES-0003", "HVP-PLAZA-PRQ-LAN-NGB-KES-0006"
PRQ_ROWS = [(R3, "PRQ-LAN-0003", "PRQ", "LAN", "Water Features Supply", 1, "2026-11-10", "2026-11-24", "B"),
            (R6, "PRQ-LAN-0006", "PRQ", "LAN", "Water Features Works", 1, "2026-10-20", "2026-10-31", "D")]
OFFER = ("Doing fine, thanks!\nPRQ-LAN-0003 Water Features Supply, Rev 01 returned 24 Nov, Code B.\n"
         "PRQ-LAN-0006 Water Features Works, Rev 01 returned 31 Oct, Code D.\nWhich one should I send, 0003 or 0006?")
ASK = "hi how are you, any news on the water features submittals?"      # a chat sentence: the model answers it


class TestTheCard(unittest.TestCase):
    def test_a_choice_card_has_a_neutral_heading_and_names_no_candidate(self):
        card = RS.style_card(OFFER, ASK)
        lines = card.split("\n")
        self.assertEqual(lines[0], "\U0001F4C4 *Two matches*")
        self.assertNotIn("PRQ-LAN-0003", lines[0])
        self.assertEqual(lines[-1], "_Which one should I send, 0003 or 0006?_")
        self.assertEqual(HS.problems(card, 1000, strict=True), [])

    def test_the_greeting_is_its_own_line_not_an_answer_row(self):
        card = RS.style_card(OFFER, ASK)
        self.assertNotIn("Answer:", card)
        self.assertIn("\n• Doing fine, thanks!\n", card)
        mixed = RS.style_card("Hello! Rev 0 is approved with code B.", "hi")
        self.assertIn("• Hello!", mixed)
        self.assertIn("*Answer:* Rev 0 is approved with code B.", mixed)

    def test_a_greeting_alone_or_with_an_offer_keeps_the_old_layout(self):
        self.assertIn("*Answer:* Sure thing!", RS.style_card("Sure thing!", "hi"))
        card = RS.style_card("Hello! How can I help?", "hi")
        self.assertIn("*Answer:* Hello!", card)
        self.assertEqual(card.split("\n")[-1], "_How can I help?_")

    def test_one_reference_or_no_question_keeps_its_own_heading(self):
        one = RS.style_card("PRQ-LAN-0003 is Rev 01, code B. Want the full copy?", "status of prq 3")
        self.assertTrue(one.startswith("\U0001F4C4 *PRQ-LAN-0003*"), one)
        two = RS.style_card("PRQ-LAN-0003 is code B. PRQ-LAN-0006 is code D.", "status")
        self.assertFalse(two.startswith("\U0001F4C4 *Two matches*"), two)

    def test_offered_refs(self):
        self.assertEqual(RS.offered_refs(OFFER), ["PRQ-LAN-0003", "PRQ-LAN-0006"])
        self.assertEqual(RS.offered_refs("PRQ-LAN-0003 and PRQ-LAN-0006 are both code B."), [])
        self.assertEqual(RS.offered_refs("Is PRQ-LAN-0003 the one?"), [])


class TestTheRealResponder(RP.ResponderCase):
    def test_the_responder_hands_over_the_neutral_card(self):
        runner = RP.FakeRunner((0, RP.stream_out(OFFER)))
        ans = self.responder(runner, roles={OWNER: "owner"}).answer(OWNER, ASK)
        self.assertEqual(ans.status, "ok")
        self.assertEqual(ans.reply.splitlines()[0], "\U0001F4C4 *Two matches*")
        self.assertNotIn("Answer:", ans.reply)
        self.assertEqual(RS.offered_refs(ans.reply), ["PRQ-LAN-0003", "PRQ-LAN-0006"])


class TestTheReplyWords(unittest.TestCase):
    REFS = ["PRQ-LAN-0003", "PRQ-LAN-0006"]

    def test_every_way_to_say_the_first(self):
        for text in ("003", "0003", "3", "PRQ-LAN-0003", "LAN-0003", "prq-lan-0003", "the first", "first", "1",
                     "the first one", "HVP-PLAZA-PRQ-LAN-NGB-KES-0003", "send 0003", "٠٠٣", "الاول"):
            self.assertEqual(TX.topic_pick_ref(text, self.REFS), 1, text)

    def test_every_way_to_say_the_second(self):
        for text in ("006", "0006", "6", "2", "PRQ-LAN-0006", "LAN-0006", "the second", "second", "الثاني"):
            self.assertEqual(TX.topic_pick_ref(text, self.REFS), 2, text)

    def test_a_number_that_matches_neither_falls_through(self):
        for text in ("0042", "042", "PRQ-LAN-0042", "SD-LAN-0003", "hello", "thanks 003 please", "", "3 days"):
            self.assertIsNone(TX.topic_pick_ref(text, self.REFS), text)

    def test_a_position_past_the_list_is_asked_again(self):
        self.assertEqual(TX.topic_pick_ref("9", self.REFS), 9)                # the existing "pick again" answer

    def test_the_old_words_still_work_without_refs(self):
        self.assertEqual(TX.topic_pick("the second one"), 2)


class PickCase(CA.ChatCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._rows = CA.ROWS
        CA.ROWS = list(CA.ROWS) + PRQ_ROWS

    @classmethod
    def tearDownClass(cls):
        CA.ROWS = cls._rows
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        for ref, num in ((R3, 3), (R6, 6)):
            f = T0.make_form(self.tmp / f"p{num}.pdf", ref, 1, "commented")
            self.cache.put(("PRQ", "LAN", num), 1, CS.COMMENTED, f.read_bytes(), 1, TX.RANK_LOCAL, str(f), f.stat().st_mtime)
        self.hkey = self.p.state.hid(OWNER)

    def offer(self, who=OWNER):
        self.model.queue = [RS.style_card(OFFER, ASK)]          # what the Responder hands the pilot
        before = len(self.model.calls)
        out = self.typed(ASK, who=who)
        self.assertEqual(len(self.model.calls), before + 1, "the model must answer the chat sentence")
        return out


class TestTheOfferIsAPick(PickCase):
    def test_the_card_is_one_message_with_a_neutral_heading_and_a_pick_is_recorded(self):
        out = self.offer()
        self.assertEqual(len(out), 1, out)
        msg = out[0]["payload"]["message"]
        self.assertEqual(msg.split("\n")[0], "\U0001F4C4 *Two matches*")
        self.assertNotIn("Answer:", msg)
        self.assertEqual(self.p.style_problems, [])
        ent = self.p.topic_picks.latest(self.hkey)
        self.assertEqual(ent["refs"], ["PRQ-LAN-0003", "PRQ-LAN-0006"])

    def test_each_short_reply_serves_the_document_and_never_the_router_question(self):
        for text, ref in (("003", "0003"), ("0003", "0003"), ("3", "0003"), ("PRQ-LAN-0003", "0003"), ("LAN-0003", "0003"),
                          ("the first", "0003"), ("first", "0003"), ("1", "0003"), ("the second", "0006"), ("0006", "0006"),
                          ("2", "0006"), ("٠٠٣", "0003")):
            self.clock.t += 1500                                              # the outbox paces a chat's file sends
            self.offer()
            done = self.typed(text)
            self.assertEqual(len(self.files(done)), 1, (text, done))
            self.assertIn(ref, done[0]["payload"]["message"], text)
            for t in self.texts(done):
                self.assertNotIn("Gate pass", t)

    def test_a_swipe_reply_to_the_card_resolves_it(self):
        out = self.offer()
        bot = self.stored(out)
        done = self.typed("006", reply_to=bot)
        self.assertEqual(len(self.files(done)), 1, done)
        self.assertIn("0006", done[0]["payload"]["message"])

    def test_the_kind_the_sender_asked_for_survives_the_pick(self):
        self.model.queue = [RS.style_card(OFFER, ASK)]
        self.typed("hi how are you, I need the comment sheet of the water features submittals if you can?")
        ent = self.p.topic_picks.latest(self.hkey)
        self.assertIsNotNone(ent)

    def test_a_number_that_matches_neither_is_an_ordinary_message(self):
        self.offer()
        out = self.typed("0042")
        self.assertEqual(self.files(out), [])
        self.assertNotIn(TX.pick_again_text("en"), self.texts(out))

    def test_a_position_past_the_list_asks_again(self):
        self.offer()
        out = self.typed("9")
        self.assertEqual(self.files(out), [])
        self.assertEqual(self.texts(out), [TX.pick_again_text("en")])

    def test_an_expired_pick_resolves_nothing(self):
        self.offer()
        self.clock.t += TX.PICK_PLAIN_S + 60
        self.assertIsNone(self.p.topic_picks.latest(self.hkey))
        out = self.typed("003")
        self.assertEqual(self.files(out), [])

    def test_other_text_ends_the_pick(self):
        self.offer()
        self.typed("thanks, one moment")
        out = self.typed("003")
        self.assertEqual(self.files(out), [])

    def test_a_second_pick_is_not_served_twice(self):
        self.offer()
        self.assertEqual(len(self.files(self.typed("003"))), 1)
        self.clock.t += 1500
        self.assertEqual(self.files(self.typed("003")), [])

    def test_a_non_admin_gets_no_pick(self):
        self.model.queue = [RS.style_card(OFFER, ASK)]
        self.typed(ASK, who=SECOND)
        self.assertIsNone(self.p.topic_picks.latest(self.p.state.hid(SECOND)))

    def test_one_reference_offers_no_pick(self):
        self.model.queue = ["PRQ-LAN-0003 is Rev 01, code B. Which copy do you want, fresh or commented?"]
        self.typed(ASK)
        self.assertIsNone(self.p.topic_picks.latest(self.hkey))


class TestReviewFixes(unittest.TestCase):
    def test_a_content_sentence_that_starts_with_a_greeting_word_is_kept_in_place(self):
        card = RS.style_card("Hi! Sure, the water feature plan was approved on 3 Nov.\nPRQ-LAN-0003 status: Approved.",
                             "hi, status of 0003?")
        self.assertIn("Sure, the water feature plan was approved on 3 Nov.", card)
        self.assertIn("*Answer:* Sure, the water feature plan was approved on 3 Nov.", card)
        card = RS.style_card("Of course, the submittal was approved on 3 Nov. Want the full copy?", "status")
        self.assertIn("*Answer:* Of course, the submittal was approved on 3 Nov.", card)
        self.assertNotIn("\u2022 Of course", card)

    def test_no_small_talk_sentence_is_dropped_and_order_is_kept(self):
        card = RS.style_card("Hello! Hello again!\nRev 1 is approved with code B.\nThanks!", "hi")
        for x in ("Hello!", "Hello again!", "Rev 1 is approved with code B.", "Thanks!"):
            self.assertIn(x, card)
        self.assertLess(card.index("Hello again!"), card.index("Rev 1 is approved"))
        self.assertLess(card.index("Rev 1 is approved"), card.index("Thanks!"))
        for small in ("Doing fine, thanks!", "Good morning!", "You're welcome.", "No problem", "Of course!"):
            c = RS.style_card(small + "\nRev 1 is approved with code B.", "hi")
            self.assertIn("\u2022 " + small, c)
            self.assertNotIn("Answer:* " + small, c)

    def test_a_single_document_card_is_unchanged(self):
        card = RS.style_card("Rev 0 was returned on 12 Oct with code C. Want the comment sheet too?", "status of quillcell")
        self.assertEqual(card.split("\n")[1], "\U0001F4AC *Answer:* Rev 0 was returned on 12 Oct with code C.")

    def test_a_chat_choice_needs_which_or_two_numbers(self):
        for no in ("PRQ-LAN-0003 and PRQ-LAN-0006 are in. Anything else, or shall I check another submittal?",
                   "PRQ-LAN-0003 and PRQ-LAN-0006 are in. Want me to send one?",
                   "PRQ-LAN-0003 and PRQ-LAN-0006 are in. What is your رأيك?"):
            self.assertEqual(RS.offered_refs(no), [], no)
        for yes in ("PRQ-LAN-0003, PRQ-LAN-0006. Which one?", "PRQ-LAN-0003, PRQ-LAN-0006. Send 0003 or 0006?",
                    "PRQ-LAN-0003, PRQ-LAN-0006. أيهما تبي؟"):
            self.assertEqual(len(RS.offered_refs(yes)), 2, yes)

    def test_offer_mode_prefers_the_item_number(self):
        refs = ["PRQ-LAN-0002", "PRQ-LAN-0005"]
        self.assertEqual(TX.topic_pick_ref("2", refs), 2)                      # code-built list: position first
        self.assertEqual(TX.topic_pick_ref("2", refs, offer=True), 1)          # chat offer shows 0002 or 0005: the item
        self.assertEqual(TX.topic_pick_ref("1", refs, offer=True), 1)
        self.assertEqual(TX.topic_pick_ref("the second", refs, offer=True), 2)

    def test_a_revision_suffix_is_not_a_pick(self):
        refs = ["PRQ-LAN-0003", "PRQ-LAN-0006"]
        for t in ("PRQ-LAN-0003 rev 1", "3 rev 2", "0003 revision 1"):
            self.assertIsNone(TX.topic_pick_ref(t, refs), t)


class TestReviewFixesInThePilot(PickCase):
    def test_a_voice_composed_text_gives_the_kind(self):
        self.model.queue = [RS.style_card(OFFER, ASK)]
        self.typed("hi how are you, I need the comment sheet of the water features submittals")
        ent = self.p.topic_picks.latest(self.hkey)
        self.assertEqual(ent["kind"], "comment_sheet")
        self.assertTrue(ent["offer"])
        self.assertEqual(self.p._topic_number(self.hkey, "003"), 1)
        # a data line around the transcript does not hide the request
        self.p._register_offer(OWNER, "owner", "[07:40] hi how are you, I need the comment sheet of the water features "
                               "submittals\n[The sender attached 1 voice note.]", RS.style_card(OFFER, ASK))
        self.assertEqual(self.p.topic_picks.latest(self.hkey)["kind"], "comment_sheet")

    def test_no_pick_without_the_cache(self):
        self.p._tx_cache = lambda: None
        self.p._register_offer(OWNER, "owner", ASK, RS.style_card(OFFER, ASK))
        self.assertIsNone(self.p.topic_picks.latest(self.hkey))

    def test_a_swipe_reply_number_goes_to_the_list_it_quotes_not_the_offer(self):
        old = "\U0001F50E *Submittals matching x*\n1. *PRQ-LAN-0003*\n2. *PRQ-LAN-0006*\n3. *MAT-LAN-0042*\n4. *SD-LAN-0060*\n\n_Reply with the number._"
        self.p.topic_picks.put(self.hkey, "en", "", ["PRQ-LAN-0003", "PRQ-LAN-0006", "MAT-LAN-0042", "SD-LAN-0060"])
        quoted = {"is_from_me": True, "text": old}
        self.clock.t += 5
        self.offer()                                     # a newer chat offer is the newest live list
        self.assertEqual(self.p._topic_number(self.hkey, "3", quoted), 3)     # the 4-option card: position 3, not offer item 0003
        self.assertEqual(self.p._topic_number(self.hkey, "3", None), 1)       # no quote: the offer owns it (item 0003)


class TestApprovalFollowUps(unittest.TestCase):
    TWO = "PRQ-LAN-0003 Water Features Supply approved.\nPRQ-LAN-0006 Water Features Works under review.\n"

    def test_arabic_anything_else_is_no_choice(self):
        no = "PRQ-LAN-0003 معتمد و PRQ-LAN-0006 قيد المراجعة.\nهل تحتاج أي شيء آخر؟"
        self.assertEqual(RS.offered_refs(no), [])
        self.assertEqual(RS.offered_refs(self.TWO + "هل تحتاج اي شيء آخر؟"), [])
        self.assertEqual(RS.offered_refs(self.TWO + "ما رأيك؟"), [])

    def test_arabic_which_one_is_a_choice(self):
        for q in ("أيهما تبي؟", "ايهما تريد؟", "أي واحد منهم؟", "اي منهما تبي؟"):
            self.assertEqual(len(RS.offered_refs(self.TWO + q)), 2, q)

    def test_or_needs_both_numbers_to_be_offered_items(self):
        self.assertEqual(RS.offered_refs(self.TWO + "Anything else on rev 01 or 02?"), [])
        self.assertEqual(RS.offered_refs(self.TWO + "Send 0003 or 0042?"), [])
        self.assertEqual(len(RS.offered_refs(self.TWO + "Send 0003 or 0006?")), 2)
        self.assertEqual(len(RS.offered_refs(self.TWO + "Send 3 or 6?")), 2)

    def test_an_ordinal_word_with_a_digit_is_a_position_in_an_offer(self):
        refs = ["PRQ-LAN-0002", "PRQ-LAN-0005"]
        self.assertEqual(TX.topic_pick_ref("2nd", refs, offer=True), 2)
        self.assertEqual(TX.topic_pick_ref("1st", refs, offer=True), 1)
        self.assertEqual(TX.topic_pick_ref("2", refs, offer=True), 1)           # a bare digit is still the item
        self.assertEqual(TX.topic_pick_ref("الثاني", refs, offer=True), 2)


if __name__ == "__main__":
    unittest.main()
