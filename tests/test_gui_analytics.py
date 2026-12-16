"""Unit tests for the desktop UI helpers in gui/analytics.py."""
import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gui import analytics  # noqa: E402


class DetectLanguageTests(unittest.TestCase):
    def test_unique_letters(self):
        self.assertEqual(analytics.detect_language("Дякую, дуже гарні фото!"), "uk")
        self.assertEqual(analytics.detect_language("Это просто класс"), "ru")
        self.assertEqual(analytics.detect_language("love this"), "en")

    def test_cyrillic_without_unique_letters_uses_word_lists(self):
        self.assertEqual(analytics.detect_language("как красиво"), "ru")
        self.assertEqual(analytics.detect_language("так гарно"), "uk")

    def test_no_letters(self):
        self.assertIsNone(analytics.detect_language("🔥🔥🔥"))
        self.assertIsNone(analytics.detect_language(""))
        self.assertIsNone(analytics.detect_language(None))

    def test_language_shares(self):
        shares = analytics.language_shares(["Дякую", "дуже гарно", "nice", "🔥"])
        self.assertEqual(shares[0], {"lang": "uk", "count": 2, "percent": 67})
        self.assertEqual(shares[1]["lang"], "en")
        self.assertEqual(analytics.language_shares(["🔥"]), [])


class CommentsByMonthTests(unittest.TestCase):
    def test_groups_by_post_month_and_fills_gaps(self):
        posts = pd.DataFrame({
            "shortcode": ["a", "b", "c"],
            "post_date": ["2026-01-10T10:00:00", "2026-03-02T10:00:00", "2026-03-20T10:00:00"],
        })
        comm = pd.DataFrame({"shortcode": ["a", "a", "b", "c", "c", "c"]})
        result = analytics.comments_by_month(posts, comm, months=3)
        self.assertEqual([b["month"] for b in result["bars"]], ["2026-01", "2026-02", "2026-03"])
        self.assertEqual([b["count"] for b in result["bars"]], [2, 0, 4])
        self.assertEqual(result["bars"][0]["label"], "Jan")
        self.assertIsNone(result["change"])  # previous month had no comments

    def test_change_percent_and_year_boundary(self):
        posts = pd.DataFrame({"shortcode": ["a", "b"], "post_date": ["2025-12-05", "2026-01-05"]})
        comm = pd.DataFrame({"shortcode": ["a", "a", "b", "b", "b"]})
        result = analytics.comments_by_month(posts, comm, months=2)
        self.assertEqual([b["month"] for b in result["bars"]], ["2025-12", "2026-01"])
        self.assertEqual(result["change"], 50)

    def test_empty_input(self):
        self.assertEqual(analytics.comments_by_month(pd.DataFrame(), pd.DataFrame()), {"bars": [], "change": None})


class ParsePostUrlTests(unittest.TestCase):
    def test_links_and_codes(self):
        self.assertEqual(analytics.parse_post_url("https://www.instagram.com/p/DAbc_12-x/?igsh=1"),
                         ("instagram", "DAbc_12-x"))
        self.assertEqual(analytics.parse_post_url("instagram.com/reel/Cxyz123/"), ("instagram", "Cxyz123"))
        self.assertEqual(analytics.parse_post_url("https://www.threads.com/@someone/post/DQwerty12"),
                         ("threads", "DQwerty12"))
        self.assertEqual(analytics.parse_post_url("  DAbc123  "), (None, "DAbc123"))
        self.assertEqual(analytics.parse_post_url("not a link"), (None, ""))


class GiveawayTests(unittest.TestCase):
    COMMENTS = [
        {"author": "anna", "comment_text": "Хочу! @olya @ira"},
        {"author": "anna", "comment_text": "ще раз хочу @max @ira"},
        {"author": "bohdan", "comment_text": "хочу @anna"},
        {"author": "user1234567", "comment_text": "хочу @a @b"},
        {"author": "spam1", "comment_text": "Win now"},
        {"author": "spam2", "comment_text": "win now"},
        {"author": "spam3", "comment_text": "WIN   now"},
        {"author": "", "comment_text": "хочу @x @y"},
    ]

    def test_rules(self):
        pool = analytics.giveaway_pool(self.COMMENTS, required_word="хочу", min_tags=2)
        self.assertEqual([c["author"] for c in pool], ["anna"])  # bohdan has one tag, digits look like a bot

    def test_one_entry_per_user_switch(self):
        pool = analytics.giveaway_pool(self.COMMENTS, required_word="хочу", min_tags=2, one_per_user=False)
        self.assertEqual([c["author"] for c in pool], ["anna", "anna"])

    def test_bot_filter(self):
        pool = analytics.giveaway_pool(self.COMMENTS, filter_bots=True)
        self.assertNotIn("user1234567", {c["author"] for c in pool})
        self.assertFalse({"spam1", "spam2", "spam3"} & {c["author"] for c in pool})
        pool = analytics.giveaway_pool(self.COMMENTS, filter_bots=False)
        self.assertTrue({"user1234567", "spam1"} <= {c["author"] for c in pool})

    def test_self_mention_does_not_count_as_tag(self):
        pool = analytics.giveaway_pool([{"author": "kate", "comment_text": "@kate @lena"}], min_tags=2)
        self.assertEqual(pool, [])

    def test_draw_is_reproducible_and_respects_exclusions(self):
        pool = analytics.giveaway_pool(self.COMMENTS, filter_bots=False)
        first = analytics.draw_winner(pool, "seed-1")
        reordered = analytics.giveaway_pool(list(reversed(self.COMMENTS)), filter_bots=False)
        self.assertEqual(first, analytics.draw_winner(reordered, "seed-1"))  # input order does not matter
        others = analytics.draw_winner(pool, "seed-1", exclude={first["author"].upper()})
        self.assertNotEqual(others["author"].lower(), first["author"].lower())
        self.assertIsNone(analytics.draw_winner([], "seed"))


class SignInHelperTests(unittest.TestCase):
    def test_bare_sessionid(self):
        self.assertEqual(analytics.parse_cookie_string(' "123%3Aabc" '), {"sessionid": "123%3Aabc"})

    def test_cookie_header(self):
        cookies = analytics.parse_cookie_string("csrftoken=tok; ds_user_id=42; sessionid=42%3Axyz; =junk; flag")
        self.assertEqual(cookies, {"csrftoken": "tok", "ds_user_id": "42", "sessionid": "42%3Axyz"})

    def test_empty(self):
        self.assertEqual(analytics.parse_cookie_string("   "), {})

    def test_batch_key_matches_console_format(self):
        self.assertEqual(analytics.batch_key("instagram", "dyvo"), "dyvo")
        self.assertEqual(analytics.batch_key("threads", "dyvo"), "threads:dyvo")


class ImportFrameTests(unittest.TestCase):
    def test_known_columns_are_mapped_and_cleaned(self):
        raw = pd.DataFrame({"Username": [" anna ", "bo", "bo", "cid"], "Text": ["hi", " ok ", " ok ", None],
                            "Post": ["P1", "", "", "P2"]})
        df = analytics.normalize_import_frame(raw, "DEF")
        self.assertEqual(list(df.columns), ["shortcode", "author", "comment_text"])
        self.assertEqual(df.to_dict("records"), [
            {"shortcode": "P1", "author": "anna", "comment_text": "hi"},
            {"shortcode": "DEF", "author": "bo", "comment_text": "ok"},  # blank code -> default, duplicate dropped
        ])  # cid has no text

    def test_unknown_columns_use_last_column_as_text(self):
        df = analytics.normalize_import_frame(pd.DataFrame({"a": [1], "whatever": ["nice post"]}), "X")
        self.assertEqual(df.to_dict("records"), [{"shortcode": "X", "author": "unknown_user",
                                                  "comment_text": "nice post"}])

    def test_empty_frame(self):
        self.assertTrue(analytics.normalize_import_frame(pd.DataFrame(), "X").empty)


class AnalyzeTextsTests(unittest.TestCase):
    def test_counts(self):
        texts = ["Дякую за подарунок @shop_ua", "дякую за подарунок", "@shop_ua @lena супер", None, "  "]
        r = analytics.analyze_texts(texts)
        self.assertEqual(r["texts"], 3)
        self.assertEqual(r["mentioned_accounts"], 2)
        self.assertEqual(r["mentions_total"], 3)
        self.assertEqual(r["mentions"][0], ("shop_ua", 2))
        self.assertEqual(r["pairs_2plus"], sum(1 for _, n in r["pairs"] if n >= 2))
        self.assertTrue(r["lemmas"] and r["lemmas"][0][1] >= r["lemmas"][-1][1])
        self.assertEqual(r["unique_lemmas"], len(r["cloud"]))

    def test_nothing_to_analyse(self):
        r = analytics.analyze_texts([])
        self.assertEqual((r["texts"], r["unique_lemmas"], r["lemmas"]), (0, 0, []))


class AnalyzeTextsLanguageTests(unittest.TestCase):
    """Other languages are left out of the word counts, but their @mentions still count."""

    def test_analysis_skips_them_but_keeps_their_mentions(self):
        result = analytics.analyze_texts(["slava ukraini", "slava ukraine", "si es verdad @someone"])
        self.assertEqual(result["texts"], 2)
        self.assertEqual(dict(result["lemmas"]), {"slava": 2, "ukraine": 2})
        self.assertEqual([n for _, n in result["pairs"]], [2])
        self.assertEqual(result["mentions_total"], 1)


if __name__ == "__main__":
    unittest.main()
