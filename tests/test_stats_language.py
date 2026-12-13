"""Word statistics: English word forms are merged, other languages are left out."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import nlp_engine  # noqa: E402
from gui import analytics  # noqa: E402


class EnglishFormsTest(unittest.TestCase):
    def test_plurals_and_transliteration_are_merged(self):
        for word, lemma in (("ukrainians", "ukrainian"), ("ukraini", "ukraine"), ("children", "child"),
                            ("countries", "country"), ("russians", "russian"), ("thanks", "thank")):
            self.assertEqual(nlp_engine.lemmatize_word(word), lemma)

    def test_words_ending_in_s_that_are_not_plurals(self):
        for word in ("russia", "news", "always", "jesus", "crisis", "bless", "this"):
            self.assertEqual(nlp_engine.lemmatize_word(word), word)


class StatsLanguageTest(unittest.TestCase):
    def test_ukrainian_and_english_are_counted(self):
        for text in ("Слава Україні!", "Slava Ukraini 🇺🇦", "God bless the people of Ukraine", "Дякуємо"):
            self.assertTrue(nlp_engine.is_stats_language(text), text)

    def test_other_languages_are_not(self):
        for text in ("Si es verdad", "La culpa es de la cárcel de prisión", "Fuck contra los terrorismos, la culpa",
                     "Das ist nicht gut", "Это что такое", "Он был очень добрый"):
            self.assertFalse(nlp_engine.is_stats_language(text), text)

    def test_analysis_skips_them_but_keeps_their_mentions(self):
        result = analytics.analyze_texts(["slava ukraini", "slava ukraine", "si es verdad @someone"])
        self.assertEqual(result["texts"], 2)
        self.assertEqual(dict(result["lemmas"]), {"slava": 2, "ukraine": 2})
        self.assertEqual([n for _, n in result["pairs"]], [2])
        self.assertEqual(result["mentions_total"], 1)


if __name__ == "__main__":
    unittest.main()
