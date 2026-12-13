"""Unit tests for lemmatization fixes, the BM25 index (nlp_engine.py) and multi-profile search (corpus_search.py)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import corpus_search  # noqa: E402
from core import nlp_engine  # noqa: E402


class LemmatizationTests(unittest.TestCase):
    def test_every_apostrophe_gives_one_known_lemma(self):
        for ap in ("'", "’", "ʼ", "‘", "`"):
            self.assertEqual(nlp_engine.lemmatize_text(f"пам{ap}яті сім{ap}ї м{ap}яса"), ["пам'ять", "сім'я", "м'ясо"])

    def test_quotes_around_words_are_not_part_of_them(self):
        self.assertEqual(nlp_engine.lemmatize_text("'ціна' ‘доставка’"), ["ціна", "доставка"])

    def test_english_and_russian_filler_words_are_dropped(self):
        self.assertEqual(nlp_engine.lemmatize_text("the best gift that you can find"), ["best", "gift", "find"])
        self.assertEqual(nlp_engine.lemmatize_text("это очень красиво что"), ["красиво"])
        # search keeps every word, so a query of filler words still matches
        self.assertIn("the", nlp_engine.lemmatize_text("the best", remove_stopwords=False))


class BM25IndexTests(unittest.TestCase):
    TEXTS = ["Яка ціна доставки?", "Доставка у Львів швидка", "Ціна, ціна і ще раз ціна", "Гарне фото",
             "", "дякую за доставку і ціну", "Ціни ростуть"]

    def setUp(self):
        self.df = pd.DataFrame({"author": [f"u{i}" for i in range(len(self.TEXTS))], "comment_text": self.TEXTS})

    def test_matches_rank_bm25(self):
        try:
            from rank_bm25 import BM25Okapi
        except ImportError:
            self.skipTest("rank_bm25 is not installed")
        corpus = [nlp_engine.lemmatize_text(t, remove_stopwords=False) for t in self.TEXTS]
        ref = BM25Okapi([d or [""] for d in corpus])
        engine = nlp_engine.BM25Search(self.df)
        for query in ("ціна", "доставка ціна", "ціна ціна львів", "фото"):
            toks = nlp_engine.lemmatize_text(query, remove_stopwords=False)
            expected = [i for i in range(len(corpus)) if set(toks) & set(corpus[i])]
            scores = ref.get_scores(toks)
            res = engine.search(query, top_k=100)
            self.assertEqual(sorted(res.index), expected)
            np.testing.assert_allclose(res["bm25_score"].to_numpy(), scores[res.index].round(3))
            self.assertTrue((np.diff(res["bm25_score"].to_numpy()) <= 0).all())

    def test_pre_tokenized_corpus_and_no_hits(self):
        tokens = [nlp_engine.lemmatize_text(t, remove_stopwords=False) for t in self.TEXTS]
        engine = nlp_engine.BM25Search(self.df, tokens=tokens)
        top = engine.search("доставка", 2)["author"].tolist()
        self.assertEqual(top, ["u0", "u1"])  # the shorter comment ranks higher (BM25 length normalisation)
        empty = engine.search("подарунок")
        self.assertTrue(empty.empty)
        self.assertIn("bm25_score", empty.columns)
        self.assertTrue(nlp_engine.BM25Search(pd.DataFrame()).search("ціна").empty)
        with self.assertRaises(ValueError):
            nlp_engine.BM25Search(self.df, tokens=tokens[:2])


class CorpusCacheTests(unittest.TestCase):
    def frame(self, ids, texts, profile="shop"):
        return pd.DataFrame({"platform": "instagram", "profile": profile, "id": ids, "comment_text": texts})

    def test_cache_is_reused_and_updated(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(corpus_search, "CACHE_DIR", tmp):
            first = corpus_search.corpus_tokens(self.frame([1, 2], ["ціна доставки", "фото"]))
            self.assertEqual(first, [["ціна", "доставка"], ["фото"]])
            self.assertTrue(os.path.exists(corpus_search._cache_path("instagram", "shop")))
            with mock.patch.object(nlp_engine, "lemmatize_text", side_effect=lambda t, **k: ["NEW"]) as lem:
                progress = {}
                again = corpus_search.corpus_tokens(self.frame([2, 1, 3], ["", "", "новий"]), progress)
            self.assertEqual(again, [["фото"], ["ціна", "доставка"], ["NEW"]])  # only id 3 lemmatized
            self.assertEqual(lem.call_count, 1)
            self.assertEqual((progress["done"], progress["total"]), (3, 3))
            self.assertEqual(set(corpus_search._load_cache("instagram", "shop")), {1, 2, 3})

    def test_new_lemmatizer_version_rebuilds(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(corpus_search, "CACHE_DIR", tmp):
            corpus_search.corpus_tokens(self.frame([1], ["ціна"]))
            with mock.patch.object(nlp_engine, "LEMMATIZER_VERSION", 999):
                self.assertEqual(corpus_search._load_cache("instagram", "shop"), {})


class ResolveProfilesTests(unittest.TestCase):
    SAVED = [{"platform": "instagram", "username": "Shop"}, {"platform": "threads", "username": "shop"},
             {"platform": "instagram", "username": "news"}]

    def test_names_links_and_platforms(self):
        found, missing = corpus_search.resolve_profiles("@shop, threads:shop; instagram.com/news/ ghost", self.SAVED)
        self.assertEqual(found, [("instagram", "Shop"), ("threads", "shop"), ("instagram", "news")])
        self.assertEqual(missing, ["ghost"])
        found, _ = corpus_search.resolve_profiles("https://www.threads.com/@shop", self.SAVED)
        self.assertEqual(found, [("threads", "shop")])


if __name__ == "__main__":
    unittest.main()
