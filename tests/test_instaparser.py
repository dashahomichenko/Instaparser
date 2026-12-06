"""Модульні тести для виправлень із MyWork.docx та існуючого NLP/BM25 функціоналу."""
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import pandas as pd
from docx import Document
from PIL import Image

import database
import main
import nlp_engine
import threads_parser


class ReviewFixesTests(unittest.TestCase):
    def test_format_duration(self):
        self.assertEqual(main.format_duration(0), "0 с")
        self.assertEqual(main.format_duration(42), "42 с")
        self.assertEqual(main.format_duration(65), "1 хв 5 с")
        self.assertEqual(main.format_duration(3725), "1 год 02 хв 05 с")
        self.assertEqual(threads_parser._fmt_duration(125), "2 хв 5 с")

    def test_split_account_tokens(self):
        raw = """
        1. https://www.instagram.com/silpoua?utm=1
        2.https://www.instagram.com/zendaya
        3) @monobank.ua, 4)@diia.gov.ua;
        5.
        12)
        https://www.threads.com/@foxtrot_com_ua
        """
        tokens = main.split_account_tokens(raw)
        self.assertEqual(tokens, [
            "https://www.instagram.com/silpoua?utm=1",
            "https://www.instagram.com/zendaya",
            "@monobank.ua",
            "@diia.gov.ua",
            "https://www.threads.com/@foxtrot_com_ua",
        ])

    def test_docx_photo_before_caption(self):
        user = "__test_photo__"
        media_dir = os.path.join(main.MEDIA_DIR, user)
        os.makedirs(media_dir, exist_ok=True)
        img_path = os.path.join(media_dir, "Post_1.jpg")
        with tempfile.TemporaryDirectory() as tmp:
            try:
                Image.new("RGB", (60, 60), color=(168, 50, 135)).save(img_path, "JPEG")
                df_p = pd.DataFrame([{
                    "username": user, "full_name": "Photo Test", "bio": "Bio",
                    "followers": 100, "posts_count": 1, "profile_url": f"https://www.instagram.com/{user}/",
                }])
                df_ps = pd.DataFrame([{
                    "username": user, "shortcode": "Post_1", "post_caption": "Унікальний текст підпису",
                    "likes": 12, "comments_count": 1, "post_url": "https://www.instagram.com/p/Post_1/",
                }])
                df_c = pd.DataFrame([{"shortcode": "Post_1", "author": "olena", "comment_text": "Тест коментар"}])

                files = main.export_data(df_p, df_ps, df_c, fmt="2", folder=tmp)
                self.assertEqual(len(files), 1)
                doc = Document(files[0])
                elements = list(doc.element.body)
                img_idx = caption_idx = comm_idx = None
                for idx, el in enumerate(elements):
                    txt = "".join(el.itertext())
                    if img_idx is None and el.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}inline"):
                        img_idx = idx
                    if caption_idx is None and "Унікальний текст підпису" in txt:
                        caption_idx = idx
                    if comm_idx is None and "Тест коментар" in txt:
                        comm_idx = idx
                self.assertIsNotNone(img_idx)
                self.assertIsNotNone(caption_idx)
                self.assertIsNotNone(comm_idx)
                self.assertLess(img_idx, caption_idx)
                self.assertLess(caption_idx, comm_idx)
            finally:
                shutil.rmtree(media_dir, ignore_errors=True)

    def test_excel_export_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            df_p = pd.DataFrame([{"username": "u1", "full_name": "Bad\x00Name\x0b", "bio": "Ok\x1f", "followers": 1, "posts_count": 1, "profile_url": "https://www.instagram.com/u1/"}])
            df_ps = pd.DataFrame([{"username": "u1", "shortcode": "SC1", "post_caption": "Hi\x07there", "likes": 5, "comments_count": 0, "post_url": "https://www.instagram.com/p/SC1/", "post_date": datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)}])
            df_c = pd.DataFrame([{"shortcode": "SC1", "author": "a\x02b", "comment_text": "Test\x0ccomment"}])
            files = main.export_data(df_p, df_ps, df_c, fmt="1", folder=tmp)
            self.assertEqual(len(files), 4)
            for fp in files:
                self.assertTrue(os.path.exists(fp))

    def test_batch_progress_per_format_and_db_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog_file = os.path.join(tmp, "batch_progress.json")
            with open(prog_file, "w", encoding="utf-8") as f:
                json.dump({"done": ["threads:atb.market.official"], "done_by_fmt": {"1": ["threads:atb.market.official"]}}, f)

            df_p = pd.DataFrame([{"username": "atb.market.official", "full_name": "АТБ", "bio": "Магазин", "followers": 500, "posts_count": 1, "profile_url": "https://www.threads.com/@atb.market.official"}])
            df_ps = pd.DataFrame([{"username": "atb.market.official", "shortcode": "TH1", "post_caption": "Акція", "likes": 10, "comments_count": 1, "post_url": "https://www.threads.com/@atb.market.official/post/TH1"}])
            df_c = pd.DataFrame([{"shortcode": "TH1", "author": "user1", "comment_text": "Яка ціна?"}])

            answers = iter(["https://www.threads.com/@atb.market.official", "", "2", tmp])
            with mock.patch.object(main, "BATCH_PROGRESS_FILE", prog_file), \
                 mock.patch("builtins.input", side_effect=lambda *a: next(answers)), \
                 mock.patch.object(main, "configure_collection_settings"), \
                 mock.patch.object(main, "collect_profile", side_effect=AssertionError("Must not re-scrape when in DB!")), \
                 mock.patch.object(database, "fetch_profile_from_db", return_value=(df_p, df_ps, df_c)):
                main.run_batch_mode()

            with open(prog_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertIn("threads:atb.market.official", saved["done_by_fmt"]["2"])
            self.assertTrue(any(fn.endswith(".docx") for fn in os.listdir(tmp)))

    def test_standalone_empty_fallback_no_keyerror(self):
        with mock.patch.object(database, "fetch_profile_from_db", return_value=(pd.DataFrame(), pd.DataFrame(), pd.DataFrame())), \
             mock.patch.object(database, "save_to_postgres", return_value=(False, "offline")), \
             mock.patch.object(main, "get_instaloader_instance", side_effect=RuntimeError("offline")):
            dp, dps, dc = main.get_or_sync_profile("some_user")
            self.assertTrue(dp.empty)
            self.assertTrue(dps.empty)
            self.assertTrue(dc.empty)

        with mock.patch.object(database, "fetch_profile_from_db", return_value=(pd.DataFrame(), pd.DataFrame(), pd.DataFrame())), \
             mock.patch.object(database, "save_to_postgres", return_value=(False, "offline")), \
             mock.patch.object(threads_parser, "_import_playwright", side_effect=RuntimeError("offline")):
            dp, dps, dc = threads_parser.get_or_sync_threads_profile("some_user")
            self.assertTrue(dp.empty)
            self.assertTrue(dps.empty)
            self.assertTrue(dc.empty)

    def test_database_safe_int(self):
        self.assertEqual(database._safe_int(None), 0)
        self.assertEqual(database._safe_int(float("nan")), 0)
        self.assertEqual(database._safe_int(""), 0)
        self.assertEqual(database._safe_int("42"), 42)
        self.assertEqual(database._safe_int(15.7), 15)

    def test_week2_nlp_and_bm25(self):
        _, _, df_comm = main.load_demo_data()
        lemmas = nlp_engine.lemmatize_text("Яка ціна та доставка у Львів?")
        self.assertIn("ціна", lemmas)
        self.assertIn("доставка", lemmas)
        self.assertGreater(len(nlp_engine.get_word_frequencies(df_comm["comment_text"].tolist())), 0)
        self.assertGreater(len(nlp_engine.get_bigram_frequencies(df_comm["comment_text"].tolist())), 0)
        self.assertEqual(nlp_engine.extract_mentions("Привіт @anya.tvtv і @bohdan_k!"), ["anya.tvtv", "bohdan_k"])

        bm = nlp_engine.BM25Search(df_comm)
        hits = bm.search("ціни доставкою", top_k=5)
        self.assertFalse(hits.empty)
        self.assertEqual(hits.iloc[0]["author"], "anya.tvtv")

        with tempfile.TemporaryDirectory() as tmp:
            wc = nlp_engine.generate_wordcloud({"кава": 10, "ціна": 6}, os.path.join(tmp, "wc.png"))
            self.assertIsNotNone(wc)
            self.assertTrue(os.path.exists(wc))

    def test_db_offline_warning_instead_of_missing_profile(self):
        import contextlib
        import io
        buf1 = io.StringIO()
        with mock.patch.object(database, "is_postgres_available", return_value=False), \
             mock.patch.object(database, "save_to_postgres", return_value=(False, "offline")), \
             mock.patch.object(main, "get_instaloader_instance", side_effect=RuntimeError("offline")), \
             contextlib.redirect_stdout(buf1):
            main.get_or_sync_profile("some_user")
        out1 = buf1.getvalue()
        self.assertIn("PostgreSQL не запущено", out1)
        self.assertNotIn("у базі відсутній", out1)

        buf2 = io.StringIO()
        with mock.patch.object(database, "is_postgres_available", return_value=False), \
             mock.patch.object(database, "save_to_postgres", return_value=(False, "offline")), \
             mock.patch.object(threads_parser, "_import_playwright", side_effect=RuntimeError("offline")), \
             contextlib.redirect_stdout(buf2):
            threads_parser.get_or_sync_threads_profile("some_user")
        out2 = buf2.getvalue()
        self.assertIn("PostgreSQL не запущено", out2)
        self.assertNotIn("у базі відсутній", out2)


if __name__ == "__main__":
    unittest.main()
