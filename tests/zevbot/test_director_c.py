"""Lane D-C (director questions): question words (STOP and SOFT_STOP), the drop-unknown-words retry, director synonyms, Arabic article
stripping, Arabic count questions and topic words, the Arabic out-of-scope line."""
from __future__ import annotations

import unittest

from zevbot.dc import arabic as A
from zevbot.dc import topic as T

TITLES = [
    ("SD-LAN-0043", "EPS Layout (ZONE-03)", "SD"),
    ("MAT-CIV-0036", "Geofoam Supply and Installation", "MAT"),
    ("SD-LAN-0008", "Play Equipment Shop Drawings", "SD"),
    ("MAT-LAN-0020", "Playground Equipment (PE01 - PE28)", "MAT"),
    ("RFI-LAN-0033", "Art Wall Details", "RFI"),
    ("SD-LAN-0009", "Artwork Panel Fixing", "SD"),
    ("SD-LAN-0005", "Paving Layout Zone 2", "SD"),
    ("PRQ-LAN-0002", "Pre-Qualification Softscape and Irrigation Works", "PRQ"),
    ("MAT-LAN-0030", "Softscape Trees and Shrubs Supply", "MAT"),          # no title says "planting"
    ("MIR-STR-0001", "Stand Pipe Inspection", "MIR"),
    ("SD-ARC-0002", "Overall Layout Plan", "SD"),
    ("TEC-GEN-0003", "3 Month Look Ahead Programme", "TEC"),
    ("SD-LAN-0070", "Bike Rack Layout", "SD"),
    ("MS-STR-0004", "Method Statement for Concrete Pour Sequence", "MS"),
    ("RFI-LAN-0011", "Backfilling Material Type and Drainage", "RFI"),
    ("RFI-LAN-0008", "Irrigation Pump Room Location", "RFI"),
    ("RFI-LAN-0035", "Typical Irrigation Chamber Details", "RFI"),
    ("MS-LAN-0023", "Soakaway Installation", "MS"),
]


def idx(extra=()):
    return T.TitleIndex(list(TITLES) + list(extra))


def hits(index, q):
    return set(index.match(q)[0])


class TestQuestionWords(unittest.TestCase):
    def test_question_words_are_not_title_words(self):
        syn = T.syn_map()
        for q, want in (("backfilling material - what did the consultant say?", ["backfilling"]),
                        ("irrigation pump room - where does it stand?", ["irrigation", "pump", "room", "stand"]),
                        ("RFI on irrigation chamber details answered?", ["irrigation", "chamber"]),
                        ("how many materials approved so far?", []),
                        ("how are we doing on softscape", ["synplanting"]),
                        ("what's the overall status of the plaza", ["overall", "plaza"]),
                        ("what is the cost of x", ["cost"])):
            self.assertEqual(T.content_tokens(q, syn), want, q)

    def test_stop_additions_and_soft_stop(self):
        for w in ("say", "said", "answered", "far", "doing", "doe"):          # "doe" is "does" after plural folding
            self.assertIn(w, T.STOP)
        for w in ("stand", "overall", "month", "week", "cost", "price", "budget"):   # real title words / out-of-scope words
            self.assertNotIn(w, T.STOP)
        for w in ("stand", "stands", "overall", "month", "week"):
            self.assertIn(w, T.SOFT_STOP)

    def test_real_title_words_still_search_first(self):
        i = idx()
        self.assertEqual(hits(i, "stand pipe"), {"MIR-STR-0001"})
        self.assertEqual(hits(i, "overall layout"), {"SD-ARC-0002"})
        self.assertEqual(i.last_dropped, [])
        self.assertEqual(hits(i, "overall"), {"SD-ARC-0002"})
        self.assertEqual(hits(i, "month look ahead"), {"TEC-GEN-0003"})

    def test_a_soft_stop_word_that_is_the_noun_is_never_dropped(self):
        i = idx()
        for q in ("bike stand", "hose stand approved", "overall layout playground", "is the overall layout of the playground approved?"):
            h, closest, _ = i.match(q)
            self.assertEqual(h, [], q)
            self.assertEqual(i.last_dropped, [], q)

    def test_time_phrases_are_no_title_words(self):
        syn = T.syn_map()
        for q in ("anything rejected this week?", "how are we doing this month", "next month"):
            self.assertEqual(T.content_tokens(q, syn), [], q)
        self.assertEqual(hits(idx(), "month look ahead"), {"TEC-GEN-0003"})

    def test_misspelt_status_and_statement_words(self):
        syn = T.syn_map()
        for q in ("soakaway staus", "soakaway stauts", "soakaway status"):
            self.assertEqual(T.content_tokens(q, syn), ["soakaway"], q)
        i = idx()
        h, _, corrected = i.match("concrete pour sequence method statment staus")
        self.assertEqual(h, ["MS-STR-0004"])
        self.assertFalse(corrected)

    def test_stand_in_a_question_shape_is_left_out_and_the_rest_answers(self):
        i = idx()
        for q, want in (("irrigation pump room - where does it stand?", ["RFI-LAN-0008"]),
                        ("where does the pump room stand?", ["RFI-LAN-0008"]),
                        ("where do we stand on the soakaways", ["MS-LAN-0023"]),
                        ("how does the art wall stand", ["RFI-LAN-0033", "SD-LAN-0009"]),
                        ("where does the irrigation chamber stand", ["RFI-LAN-0035"])):
            h, closest, _ = i.match(q)
            self.assertEqual(sorted(h), sorted(want), q)
            self.assertEqual(i.last_dropped, ["stand"], q)
        self.assertEqual(i.match("where does it stand")[:2], ([], []))          # nothing left to search

    def test_overall_status_is_still_only_a_suggestion(self):
        i = idx()
        h, closest, _ = i.match("overall status of the soakaway")
        self.assertEqual(h, [])
        self.assertEqual([k for k, _ in closest], ["MS-LAN-0023"])
        self.assertEqual(i.last_dropped, ["overall"])

    def test_stand_is_a_question_word_only_in_the_question_shapes(self):
        for q in ("where does it stand", "where do we stand on screed", "where does the plaza stand?", "how does the work stand",
                  "where we stand", "how are we standing"):
            self.assertTrue(T.soft_question_word("stand", q), q)
        for q in ("where is the bike stand?", "where is the hose stand", "where is the stand", "bike stand", "stand pipe",
                  "where can I find the hose stand"):
            self.assertFalse(T.soft_question_word("stand", q), q)

    def test_where_is_the_noun_gets_no_answer_and_no_retry(self):
        i = idx([("SD-LAN-0071", "Hose Reel Cabinet", "SD")])
        for q in ("where is the bike stand?", "where is the hose stand", "where is the stand pipe approved"):
            h, closest, _ = i.match(q)
            self.assertEqual([k for k in h if k in ("SD-LAN-0070", "SD-LAN-0071")], [], q)
            self.assertEqual(i.last_dropped, [], q)

    def test_this_week_look_ahead_is_a_title(self):
        syn = T.syn_map()
        self.assertIn("week", T.content_tokens("this week look ahead", syn))
        self.assertEqual(T.content_tokens("anything this week", syn), [])
        i = idx([("TEC-GEN-0051", "Week Look Ahead", "TEC")])
        self.assertEqual(hits(i, "this week look ahead"), {"TEC-GEN-0051"})

class TestSynonyms(unittest.TestCase):
    def setUp(self):
        self.i = idx()

    def test_eps_is_geofoam(self):
        for q in ("EPS layout zone 3", "any update on geofoam", "expanded polystyrene"):
            self.assertIn("SD-LAN-0043" if "layout" in q else "MAT-CIV-0036", hits(self.i, q), q)
        self.assertEqual(hits(self.i, "geofoam"), {"SD-LAN-0043", "MAT-CIV-0036"})

    def test_play_is_playground(self):
        self.assertEqual(hits(self.i, "playground equipment"), {"SD-LAN-0008", "MAT-LAN-0020"})
        self.assertEqual(hits(self.i, "play equipment"), {"SD-LAN-0008", "MAT-LAN-0020"})
        self.assertNotIn("SD-LAN-0014", hits(idx([("SD-LAN-0014", "Zone 03 PV15 - Play area Rubber Flooring", "SD")]),
                                              "play equipment"))     # "equipment" is still required

    def test_art_wall_is_artwork(self):
        self.assertEqual(hits(self.i, "art wall"), {"RFI-LAN-0033", "SD-LAN-0009"})
        self.assertIn("RFI-LAN-0033", hits(self.i, "artwork"))

    def test_hardscape_is_paving(self):
        self.assertEqual(hits(self.i, "hardscape"), {"SD-LAN-0005"})
        self.assertEqual(hits(self.i, "paving"), {"SD-LAN-0005"})

    def test_softscape_planting_landscape_planting(self):
        want = {"PRQ-LAN-0002", "MAT-LAN-0030"}
        for q in ("softscape", "planting", "landscape planting", "planting status", "tree planting"):
            if q == "tree planting":
                self.assertEqual(hits(self.i, q), {"MAT-LAN-0030"}, q)
            else:
                self.assertEqual(hits(self.i, q), want, q)           # no title says "planting": not corrected to "planing"

    def test_a_long_synonym_phrase_never_hides_a_word_searched_alone(self):
        i = idx([("MAT-LAN-0031", "Landscape Planting Plan", "MAT")])
        for q in ("landscape", "external planting", "landscape planting", "planting", "softscape"):
            self.assertIn("MAT-LAN-0031" if q != "softscape" else "PRQ-LAN-0002",
                          hits(i, q), q)

    def test_other_words_stay_apart(self):
        self.assertNotIn("SD-LAN-0008", hits(self.i, "geofoam"))
        self.assertEqual(hits(self.i, "irrigation"), {"PRQ-LAN-0002", "RFI-LAN-0008", "RFI-LAN-0035"})


class TestDropUnknownWordsRetry(unittest.TestCase):
    """A word no title holds ("mamsha", "price") is never dropped to ANSWER: the rest may be offered as a suggestion."""

    def setUp(self):
        self.i = idx()

    def test_the_rest_is_offered_as_a_suggestion_never_as_a_hit(self):
        h, closest, _ = self.i.match("irrigation pump room zzzqqq")
        self.assertEqual(h, [])
        self.assertEqual([k for k, _ in closest], ["RFI-LAN-0008"])
        self.assertEqual(self.i.last_dropped, ["zzzqqq"])

    def test_out_of_scope_words_are_never_dropped_to_answer(self):
        for w in ("price", "budget", "manpower", "invoice", "mamsha"):
            h, _, _ = self.i.match(f"irrigation pump room {w}")
            self.assertEqual(h, [], w)

    def test_one_remaining_word_is_too_little(self):
        h, closest, _ = self.i.match("backfilling zzzqqq")           # "pipe fittings" is not "fittings"
        self.assertEqual(h, [])
        self.assertEqual(self.i.last_dropped, [])

    def test_a_word_some_title_holds_is_never_dropped(self):
        h, _, _ = self.i.match("backfilling playground")      # both words exist, never together
        self.assertEqual(h, [])
        self.assertEqual(self.i.last_dropped, [])

    def test_a_typo_is_corrected_not_dropped(self):
        h, closest, corrected = self.i.match("irrigaton pump room")
        self.assertTrue(corrected)
        self.assertEqual([k for k, _ in closest], ["RFI-LAN-0008"])
        self.assertEqual(self.i.last_dropped, [])

    def test_several_titles_stay_unanswered(self):
        many = [(f"SD-X-{n:04d}", f"Project Drawing Layout {n}", "SD") for n in range(60)]
        i = idx(many)
        h, closest, _ = i.match("project layout zzzqqq")
        self.assertEqual(h, [])
        self.assertEqual(i.last_dropped, [])

    def test_plain_matches_are_unchanged(self):
        h, _, _ = self.i.match("soakaway")
        self.assertEqual(h, ["MS-LAN-0023"])
        self.assertEqual(self.i.last_dropped, [])


class TestArabic(unittest.TestCase):
    def test_article_on_short_words(self):
        for w, want in (("الري", "ري"), ("للري", "ري"), ("بالري", "ري"), ("والري", "ري"), ("الردم", "ردم"),
                        ("السطح", "سطح"), ("الان", "ان"), ("ال", "ال"), ("الي", "الي")):
            self.assertEqual(A.ar_norm(w), want, w)

    def test_irrigation_with_its_article(self):
        for q in ("حالة الري", "هل تم اعتماد مخططات الري؟", "الري", "للري"):
            self.assertEqual(A.unknown_words(q), [], q)
            self.assertIn("irrigation", A.arabic_topic_query(q), q)

    def test_count_questions_keep_how_many(self):
        self.assertEqual(A.arabic_topic_query("كم مخطط تنفيذي معتمد؟"), "how many shop drawing approved")
        self.assertEqual(A.arabic_topic_query("كم مادة معتمدة"), "how many material approved")
        self.assertTrue(A.arabic_topic_query("كام مخطط معتمد").startswith("how many"))
        self.assertTrue(A.arabic_topic_query("عدد المخططات المعتمد").startswith("how many"))
        self.assertTrue(A.arabic_topic_query("كم تكلفة ألعاب الأطفال؟").startswith("how much cost"))
        self.assertFalse(A.arabic_topic_query("حالة الري").startswith("how"))

    def test_new_topic_words(self):
        for q, word in (("حالة الردم", "backfilling"), ("حالة السكريد", "screed"), ("ألعاب الأطفال", "playground"),
                        ("مواد", "material"), ("تكلفة", "cost"), ("سعر الارضيه", "price"), ("ميزانية", "budget"),
                        ("اطفال", "children")):
            out = A.arabic_topic_query(q)
            self.assertIn(word, out, q)
            self.assertEqual(A.unknown_words(q), [], q)

    def test_the_article_never_makes_a_function_word(self):
        for w in ("الما", "والده", "الفي", "بالما"):
            self.assertGreaterEqual(len(A.ar_norm(w)), 3, w)
        self.assertEqual(A.unknown_words("حالة الما"), ["الما"])

    def test_an_unknown_word_is_still_never_guessed(self):
        self.assertEqual(A.arabic_topic_query("حالة الشبشب"), "حالة الشبشب")
        self.assertEqual(A.unknown_words("حالة الشبشب"), ["الشبشب"])

    def test_out_of_scope_line(self):
        ar = A.out_of_scope_text("ar")
        self.assertEqual(ar, A.OUT_OF_SCOPE_AR)
        for needle in ("3105", "التكلفة", "البرنامج الزمني", "العمالة"):
            self.assertIn(needle, ar)
        self.assertTrue(A.has_arabic(ar))
        self.assertIn("document register", A.out_of_scope_text("en"))
        self.assertNotIn("@", ar)


if __name__ == "__main__":
    unittest.main()
