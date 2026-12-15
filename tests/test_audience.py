"""Tests for the Audience page data (suspicious accounts, overlap, post topics, dossier) and the giveaway winners."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import scraper  # noqa: E402
from gui import service  # noqa: E402
from tests.test_app_pages import StateTestCase  # noqa: E402

COPY = "the best shop in town, I love it"
POSTS = pd.DataFrame([
    {"shortcode": "p1", "post_caption": "Нова кава з корицею", "post_date": "2026-12-01"},
    {"shortcode": "p2", "post_caption": "Знижки на торти", "post_date": "2026-12-05"},
])
COMMENTS = pd.DataFrame([{"shortcode": sc, "author": a, "comment_text": t} for sc, a, t in [
    ("p1", "anna", "смачна кава @olga"), ("p2", "anna", "торти супер"), ("p1", "olga", "кава топ"),
    ("p2", "olga", "хочу торт"), ("p1", "bot12345", COPY), ("p1", "bot2", COPY), ("p2", "bot3", COPY),
    ("p1", "shop", "дякуємо @anna"),
    ("p2", "tagger", " ".join(f"@friend{i}" for i in range(10))),
]])


class AudienceTests(StateTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(service, "load_dataset", return_value=(pd.DataFrame(), POSTS, COMMENTS))
        patcher.start()
        self.addCleanup(patcher.stop)
        service._audience_cache.clear()
        service._topics_cache.clear()

    def test_suspicious_and_loyal(self):
        d = service.audience("instagram", "Shop")
        self.assertEqual(d["comments"], len(COMMENTS))
        self.assertEqual([t[0] for t in d["tag_farms"]], ["tagger"])
        self.assertEqual(d["copy_paste"], [(COPY.lower(), ["bot12345", "bot2", "bot3"])])
        self.assertEqual(d["digit_names"], ["bot12345"])
        self.assertEqual({r["author"] for r in d["loyal"]}, {"@anna", "@olga"})  # 2 posts each, the shop is left out
        self.assertEqual(d["overlap"][0]["shared"], 2)  # anna and olga comment under both posts
        self.assertEqual((d["overlap"][0]["post_a"], d["overlap"][0]["post_b"]), ("p1", "p2"))

    def test_post_topics_newest_first(self):
        rows = service.post_topics("instagram", "shop")
        self.assertEqual([r["shortcode"] for r in rows], ["p2", "p1"])
        self.assertIn("кава", rows[1]["lemmas"])
        self.assertEqual(rows[0]["caption"], "Знижки на торти")

    def test_dossier_with_other_profiles(self):
        other = pd.DataFrame([{"platform": "instagram", "profile": "shop", "shortcode": "p1", "post_date": None,
                               "comment_text": "x"},
                              {"platform": "threads", "profile": "cafe", "shortcode": "t1", "post_date": None,
                               "comment_text": "y"}])
        with mock.patch.object(service.database, "is_postgres_available", return_value=True), \
                mock.patch.object(service.database, "find_author_comments", return_value=other):
            d = service.dossier("instagram", "shop", "@Anna")
        self.assertEqual(d["comments"], 2)
        self.assertEqual(d["mentions_made"], [("olga", 1)])
        self.assertEqual(d["mentioned_by"], [("shop", 1)])
        self.assertEqual(d["elsewhere"], [("threads", "cafe", 1)])  # this profile itself is not "elsewhere"
        self.assertEqual(d["flags"], [])

    def test_dossier_flags_and_unknown_people(self):
        with mock.patch.object(service.database, "is_postgres_available", return_value=False):
            d = service.dossier("instagram", "shop", "bot12345")
            self.assertEqual(d["flags"], ["5+ digits in the username", "1 comments copied by 3+ accounts"])
            self.assertIsNone(service.dossier("instagram", "shop", "nobody"))
            self.assertIsNone(service.dossier("instagram", "shop", " "))

    def test_mention_graph_groups(self):
        service._mention_cache.clear()
        g = service.mention_graph("instagram", "shop")
        self.assertEqual(g["mutual"], [])
        self.assertTrue(g["groups"])  # the tagger and the 10 friends form one group


class GiveawayWinnersTests(StateTestCase):
    def setUp(self):
        super().setUp()
        rows = [{"author": f"user{i}", "comment_text": f"want {i}"} for i in range(8)]
        patcher = mock.patch.object(service, "_comments_for_post", return_value=("instagram", rows))
        patcher.start()
        self.addCleanup(patcher.stop)

    def draw(self, **kw):
        return service.giveaway("https://www.instagram.com/p/ABC/", "", 0, True, False, **kw)

    def test_several_winners_from_a_seed(self):
        r = self.draw(count=3, seed="party")
        names = [w["author"] for w in r["winners"]]
        self.assertEqual(len(set(names)), 3)
        self.assertEqual(r["winner"], r["winners"][0])
        self.assertEqual(names, [w["author"] for w in self.draw(count=3, seed="party")["winners"]])
        reserve = self.draw(count=1, seed="party/reserve 3", exclude=names)["winners"]
        self.assertNotIn(reserve[0]["author"], names)
        self.assertEqual(len(self.draw(count=50)["winners"]), 8)

    def test_follow_check_skips_people_for_every_winner(self):
        with mock.patch.dict(scraper.CURRENT_SESSION, {"logged_in": True}), \
                mock.patch.object(service, "follows_account", side_effect=lambda u, a: u not in ("user1", "user2")):
            r = self.draw(count=4, seed="s", must_follow="shop")
        self.assertEqual(len(r["winners"]), 4)
        self.assertFalse({"user1", "user2"} & {w["author"] for w in r["winners"]})

    def test_save_to_excel(self):
        r = self.draw(count=2, seed="s")
        with tempfile.TemporaryDirectory() as tmp:
            path = service.save_giveaway(r, tmp)
            sheets = pd.read_excel(path, sheet_name=None)
        self.assertEqual(list(sheets), ["Rules", "Winners", "Participants"])
        self.assertEqual(len(sheets["Winners"]), 2)
        self.assertEqual(len(sheets["Participants"]), 8)
        self.assertIn("s", sheets["Rules"]["value"].astype(str).tolist())

    def test_giveaway_excel_keeps_formula_like_comments_as_text(self):
        import openpyxl
        r = self.draw(count=1, seed="s")
        r["pool"] = r["pool"] + [{"author": "eq_fan", "comment_text": "=)) хочу виграти"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = service.save_giveaway(r, tmp)
            book = openpyxl.load_workbook(path)
            formulas = [c.value for ws in book.worksheets for row in ws.iter_rows() for c in row if c.data_type == "f"]
            book.close()
            texts = pd.read_excel(path, sheet_name="Participants")["comment_text"].tolist()
        self.assertEqual(formulas, [])
        self.assertIn("=)) хочу виграти", texts)


if __name__ == "__main__":
    unittest.main()
