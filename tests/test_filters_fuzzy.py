"""Tests for the giveaway bot checks, filler words in text statistics and the similar-spelling search."""
import os
import sys
import unittest
from collections import Counter

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import giveaway  # noqa: E402
from core import nlp_engine  # noqa: E402


class BotCheckTests(unittest.TestCase):
    COMMENTS = [
        {"author": "anna", "comment_text": "Хочу! @kate @lena"},
        {"author": "user48291734", "comment_text": "Хочу участь @a @b"},             # digits
        {"author": "copy1", "comment_text": "Супер розіграш"},
        {"author": "copy2", "comment_text": "супер   розіграш"},
        {"author": "copy3", "comment_text": "Супер розіграш"},                     # copies x3
        {"author": "emoji", "comment_text": "🔥🔥🔥 @kate"},                        # no letters
        {"author": "linker", "comment_text": "Дивіться тут https://spam.example"},  # link
        {"author": "promo", "comment_text": "Пасивний дохід, пиши в дірект"},      # promo
    ] + [{"author": "flooder", "comment_text": f"коментар {i}"} for i in range(5)]  # flood

    def screen(self, checks):
        details = Counter()
        pool, rejected = giveaway.screen_comments(self.COMMENTS, one_per_user=False, filter_bots=checks,
                                                  bot_details=details)
        return {c["author"] for c in pool}, rejected, details

    def test_each_check_on_its_own(self):
        expected = {"digits": {"user48291734"}, "copies": {"copy1", "copy2", "copy3"}, "no_letters": {"emoji"},
                    "links": {"linker"}, "promo": {"promo"}, "flood": {"flooder"}}
        everyone = {c["author"] for c in self.COMMENTS}
        for check, bots in expected.items():
            with self.subTest(check=check):
                authors, rejected, details = self.screen([check])
                self.assertEqual(everyone - authors, bots)
                self.assertEqual(details[check], rejected["bot"])

    def test_true_keeps_the_old_two_checks_and_false_turns_the_filter_off(self):
        self.assertEqual(self.screen(True)[0], self.screen(["digits", "copies"])[0])
        self.assertEqual(self.screen(False)[0], {c["author"] for c in self.COMMENTS})
        self.assertEqual(self.screen([])[0], {c["author"] for c in self.COMMENTS})

    def test_all_checks_together(self):
        authors, rejected, details = self.screen(list(giveaway.BOT_CHECKS))
        self.assertEqual(authors, {"anna"})
        self.assertEqual(sum(details.values()), rejected["bot"])
        self.assertEqual(sum(rejected.values()) + 1, len(self.COMMENTS))

    def test_unknown_check_names_are_ignored(self):
        self.assertEqual(giveaway.bot_checks(["links", "nonsense"]), ("links",))


class FillerWordTests(unittest.TestCase):
    TEXTS = [
        "Свій будинок такий гарний, вул. Шевченка, р-н Франківський",
        "Ну це просто жах, всі люди знають",
        "like this so much lol, love Kyiv",
        "Зараз серед людей паніка через війни",
    ]

    def test_filler_words_are_not_counted(self):
        words = {w for w, _ in nlp_engine.get_word_frequencies(self.TEXTS, top_n=100)}
        for filler in ("свій", "такий", "вул", "р-н", "ну", "просто", "всі", "знати", "like", "lol", "much",
                       "зараз", "зараза", "серед", "середа"):
            self.assertNotIn(filler, words)
        for content in ("будинок", "жах", "love", "паніка", "людина", "війна"):
            self.assertIn(content, words)

    def test_pairs_do_not_jump_over_removed_words(self):
        pairs = {p for p, _ in nlp_engine.get_bigram_frequencies(["Місто, яке ми любимо", "гарне місто Львів"])}
        self.assertNotIn("місто любити", pairs)  # «яке ми» stood between these words
        self.assertIn("місто львів", pairs)
        self.assertEqual(len(pairs), 2)  # only the pairs of the second text

    def test_pairs_have_no_filler_words(self):
        pairs = [p for p, _ in nlp_engine.get_bigram_frequencies(self.TEXTS, top_n=100)]
        for pair in pairs:
            for word in pair.split():
                self.assertNotIn(word, nlp_engine.STOPWORDS)

    def test_pairs_are_shown_as_people_wrote_them(self):
        texts = ["Вічна пам'ять", "вічна пам'ять героям", "Вічної пам'яті", "Щирі співчуття рідним"]
        pairs = dict(nlp_engine.get_bigram_frequencies(texts))
        self.assertEqual(pairs["вічна пам'ять"], 3)  # «вічної пам'яті» counts as the same pair
        self.assertIn("щирі співчуття", pairs)
        self.assertNotIn("вічний пам'ять", pairs)

    def test_wrong_dictionary_lemmas_are_fixed(self):
        for word, lemma in (("героям", "герой"), ("рік", "рік"), ("людина", "людина"), ("щирі", "щирий"),
                            ("молодці", "молодець")):
            self.assertEqual(nlp_engine.lemmatize_word(word), lemma)
        self.assertEqual(nlp_engine.lemmatize_word("війни"), "війна")
        self.assertEqual(nlp_engine.lemmatize_word("людей"), "людина")
        self.assertEqual(nlp_engine.lemmatize_word("років"), "рік")

    def test_search_still_keeps_every_word(self):
        self.assertIn("такий", nlp_engine.lemmatize_text("такий гарний", remove_stopwords=False))


class SimilarSpellingSearchTests(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame({"comment_text": ["one word here", "a wood table", "доставка швидка",
                                                 "дуже швидка доставка", "nothing else"]})
        self.engine = nlp_engine.BM25Search(self.df)

    def test_exact_word_needs_no_suggestions(self):
        res, similar = self.engine.search_with_suggestions("word")
        self.assertEqual(similar, {})
        self.assertEqual(res["comment_text"].tolist(), ["one word here"])

    def test_typo_is_searched_by_similar_spelling(self):
        res, similar = self.engine.search_with_suggestions("wotd")
        self.assertEqual(similar["wotd"][0], "word")
        self.assertIn("one word here", res["comment_text"].tolist())

    def test_typo_in_ukrainian_word(self):
        res, similar = self.engine.search_with_suggestions("доствака")
        self.assertIn("доставка", similar["доствака"])
        self.assertEqual(len(res), 2)

    def test_known_word_and_typo_together(self):
        res, similar = self.engine.search_with_suggestions("швидка wotd")
        self.assertEqual(list(similar), ["wotd"])
        self.assertIn("one word here", res["comment_text"].tolist())

    def test_nothing_similar(self):
        res, similar = self.engine.search_with_suggestions("xqzvy")
        self.assertEqual(similar, {})
        self.assertTrue(res.empty)

    def test_edit_distance(self):
        self.assertEqual(nlp_engine._edit_distance("wotd", "word", 2), 1)
        self.assertEqual(nlp_engine._edit_distance("доствака", "доставка", 2), 1)  # swapped letters
        self.assertEqual(nlp_engine._edit_distance("abc", "xyz", 1), 2)


if __name__ == "__main__":
    unittest.main()
