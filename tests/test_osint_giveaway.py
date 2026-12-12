"""Unit tests for the OSINT analytics (osint.py) and the giveaway module (giveaway.py)."""
import os
import sys
import tempfile
import unittest

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import giveaway  # noqa: E402
import osint  # noqa: E402

COMMENTS = pd.DataFrame([
    # shortcode, author, text
    ("P1", "owner", "@anna дякую! @bo"),            # the profile owner replying
    ("P1", "anna", "Хочу виграти @bo @cid"),
    ("P1", "bo", "@anna і тобі успіхів"),
    ("P1", "cid", "Неймовірна сукня, де купити таку?"),
    ("P2", "anna", "Знову я тут @bo"),
    ("P2", "bo", "Супер образ"),
    ("P2", "cid", "Неймовірна сукня, де купити таку?"),
    ("P2", "spam1", "Заходьте на мій профіль за знижками"),
    ("P3", "spam2", "Заходьте на мій профіль за знижками"),
    ("P3", "spam3", "Заходьте на мій профіль за знижками"),
    ("P3", "user1234567", "@a1 @a2 @a3 @a4 @a5 @a6 @a7 @a8 @a9 @a10"),
], columns=["shortcode", "author", "comment_text"])

POSTS = pd.DataFrame({
    "shortcode": ["P1", "P2", "P3"],
    "post_caption": ["Нова сукня до свята", "Образ на вечір", "Знижки тижня"],
    "post_date": ["2026-12-01", "2026-12-05", "2026-12-03"],
})


class MentionGraphTests(unittest.TestCase):
    def setUp(self):
        self.G = osint.build_mention_graph(COMMENTS, owner="owner")

    def test_edges_and_weights(self):
        self.assertEqual(self.G["anna"]["bo"]["weight"], 2)  # tagged in two comments
        self.assertTrue(self.G.has_edge("bo", "anna"))
        self.assertFalse(self.G.has_node("cid") and self.G.out_degree("cid"))  # cid never tags anyone
        self.assertEqual(self.G.nodes["owner"]["color"], osint.COLOR_OWNER)

    def test_summary(self):
        s = osint.mention_summary(self.G)
        self.assertEqual(s["most_mentioned"][0], ("bo", 3))  # by anna twice and by the owner
        self.assertEqual(s["top_taggers"][0][0], "user1234567")  # 10 distinct accounts
        self.assertIn(("anna", "bo"), s["mutual"])
        self.assertTrue(all(len(c) >= 3 for c in s["communities"]))

    def test_empty_graph(self):
        s = osint.mention_summary(osint.build_mention_graph(pd.DataFrame()))
        self.assertEqual((s["nodes"], s["edges"], s["most_mentioned"]), (0, 0, []))

    def test_suspicious_accounts(self):
        sus = osint.suspicious_accounts(COMMENTS, self.G, owner="owner")
        self.assertEqual([n for n, _, _ in sus["tag_farms"]], ["user1234567"])
        texts = {t: authors for t, authors in sus["copy_paste"]}
        self.assertEqual(texts["заходьте на мій профіль за знижками"], ["spam1", "spam2", "spam3"])
        self.assertNotIn("неймовірна сукня, де купити таку?", texts)  # only 1 author (cid twice)
        self.assertEqual(sus["digit_names"], ["user1234567"])

    def test_owner_is_never_a_tag_farm(self):
        many = pd.DataFrame([("P", "owner", " ".join(f"@u{i}" for i in range(20)))],
                            columns=["shortcode", "author", "comment_text"])
        self.assertEqual(osint.suspicious_accounts(many, owner="owner")["tag_farms"], [])
        self.assertEqual(len(osint.suspicious_accounts(many)["tag_farms"]), 1)


class OverlapAndDossierTests(unittest.TestCase):
    def test_audience_overlap_skips_owner(self):
        df = osint.audience_overlap(COMMENTS, POSTS, owner="owner")
        self.assertEqual(df.iloc[0][["post_a", "post_b", "shared"]].tolist(), ["P1", "P2", 3])  # anna, bo, cid
        self.assertEqual(df.iloc[0]["jaccard_%"], 75.0)  # 3 shared of 4 (+spam1)
        self.assertEqual(df.iloc[0]["date_b"], "05.12.2026")
        self.assertEqual(len(df), 1)  # P3 shares nobody

    def test_loyal_commenters(self):
        df = osint.loyal_commenters(COMMENTS, owner="owner")
        self.assertEqual(df.iloc[0].tolist(), ["@anna", 2, 2])
        self.assertNotIn("@owner", df["author"].tolist())

    def test_dossier(self):
        d = osint.user_dossier("@Anna", POSTS, COMMENTS)
        self.assertEqual(d["comments"], 2)
        self.assertEqual([p["shortcode"] for p in d["posts"]], ["P2", "P1"])  # newest first
        self.assertEqual(dict(d["mentions_made"]), {"bo": 2, "cid": 1})
        self.assertEqual(dict(d["mentioned_by"]), {"owner": 1, "bo": 1})
        self.assertEqual(d["flags"], [])

    def test_dossier_flags_and_unknown(self):
        self.assertTrue(osint.user_dossier("spam2", POSTS, COMMENTS)["flags"])  # copy-paste
        self.assertTrue(osint.user_dossier("user1234567", POSTS, COMMENTS)["flags"])  # digits
        self.assertIsNone(osint.user_dossier("nobody", POSTS, COMMENTS))
        only_tagged = osint.user_dossier("a5", POSTS, COMMENTS)
        self.assertEqual((only_tagged["comments"], only_tagged["mentioned_by"]), (0, [("user1234567", 1)]))


class KeywordMapTests(unittest.TestCase):
    def test_tfidf_prefers_post_specific_words(self):
        docs = {"A": ["сукня", "сукня", "дякувати"], "B": ["образ", "дякувати"], "C": ["знижка", "дякувати"]}
        keys = osint.key_lemmas_by_post(docs, top_k=1)
        self.assertEqual({sc: k[0][0] for sc, k in keys.items()}, {"A": "сукня", "B": "образ", "C": "знижка"})

    def test_graph_and_limit(self):
        docs = osint.post_documents(POSTS, COMMENTS, max_posts=2)
        self.assertEqual(set(docs), {"P2", "P3"})  # two newest
        G = osint.build_keyword_graph(POSTS, osint.key_lemmas_by_post(docs), max_posts=1)
        posts = [n for n in G if n.startswith("post:")]
        self.assertEqual(posts, ["post:P2"])
        self.assertTrue(any(n.startswith("lemma:") for n in G))

    def test_html_is_utf8_and_trimmed(self):
        G = osint.build_mention_graph(COMMENTS, owner="owner")
        with tempfile.TemporaryDirectory() as tmp:
            path, shown = osint.save_graph_html(G, os.path.join(tmp, "g.html"), "Граф згадок", max_nodes=5)
            with open(path, encoding="utf-8") as f:
                page = f.read()
        self.assertEqual(shown, 5)
        self.assertIn("<title>Граф згадок</title>", page)
        self.assertIn("vis-network", page)  # library embedded: works offline


class GiveawayTests(unittest.TestCase):
    RECORDS = COMMENTS.to_dict("records")

    def test_rules_and_reasons(self):
        pool, rejected = giveaway.screen_comments(self.RECORDS, required_word="хочу", min_tags=2, exclude={"@Owner"})
        self.assertEqual([c["author"] for c in pool], ["anna"])
        self.assertEqual(pool[0]["shortcode"], "P1")
        self.assertEqual(rejected["excluded"], 1)
        self.assertEqual(sum(rejected.values()) + len(pool), len(self.RECORDS))

    def test_bots_and_repeats(self):
        pool, rejected = giveaway.screen_comments(self.RECORDS)
        authors = [c["author"] for c in pool]
        self.assertEqual(len(authors), len(set(authors)))
        self.assertFalse({"spam1", "spam2", "spam3", "user1234567"} & set(authors))
        self.assertEqual(rejected["bot"], 4)
        self.assertEqual(rejected["repeat"], 3)  # second comments of anna, bo, cid

    def test_draw_winners_is_reproducible_and_unique(self):
        pool, _ = giveaway.screen_comments(self.RECORDS, one_per_user=False, filter_bots=False)
        first = giveaway.draw_winners(pool, "seed", 3)
        self.assertEqual(first, giveaway.draw_winners(pool, "seed", 3))
        self.assertEqual(len({w["author"] for w in first}), 3)
        self.assertEqual(len(giveaway.draw_winners(pool, "seed", 99)), len({c["author"] for c in pool}))
        reserve = giveaway.draw_winners(pool, "seed/1", 1, exclude={w["author"] for w in first})
        self.assertNotIn(reserve[0]["author"], {w["author"] for w in first})
        self.assertEqual(giveaway.draw_winners([], "seed", 1), [])

    def test_result_tables(self):
        pool, _ = giveaway.screen_comments(self.RECORDS)
        winners = giveaway.draw_winners(pool, "s", 2)
        t = giveaway.result_tables(pool, winners, {"Зерно": "s"})
        self.assertEqual(list(t), ["Rules", "Winners", "Participants"])
        self.assertEqual(t["Winners"]["place"].tolist(), [1, 2])
        self.assertEqual((t["Participants"]["winner"] != "").sum(), 2)
        self.assertEqual(t["Rules"].iloc[0].tolist(), ["Зерно", "s"])


if __name__ == "__main__":
    unittest.main()
