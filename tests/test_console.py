"""Tests for the console version (console.py): the batch menu, Instagram blocks and HTML graphs."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import pandas as pd

import console
from core import database, osint, scraper

RATE_LIMIT_ERR = ('Query to https://i.instagram.com/api/v1/users/bbc_ua/usernameinfo/ responded with '
                  '"401 Unauthorized": {"message":"Please wait a few minutes before you try again.",'
                  '"require_login":true,"status":"fail"}')
LOGIN_ERR = ('Query to https://i.instagram.com/api/v1/accounts/current_user/ responded with '
             '"403 Forbidden": {"message":"login_required","logout_reason":2,"status":"fail"}')


def _fake_loader(get_iphone_json):
    loader = mock.Mock()
    loader.context.is_logged_in = True
    loader.context.get_iphone_json.side_effect = get_iphone_json
    return loader


def _ig_frames(username: str):
    df_p = pd.DataFrame([{"username": username, "full_name": username, "bio": "", "followers": 1,
                          "posts_count": 1, "profile_url": f"https://www.instagram.com/{username}"}])
    df_ps = pd.DataFrame([{"username": username, "shortcode": f"SC_{username}", "post_caption": "post",
                           "likes": 1, "comments_count": 0, "post_url": f"https://www.instagram.com/p/SC_{username}"}])
    return df_p, df_ps, pd.DataFrame(columns=["shortcode", "author", "comment_text"])


class ConsoleBatchTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(scraper.CURRENT_SESSION, {"logged_in": True, "username": "tester", "last_block": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_batch(self, answers, collect, tmp):
        prog_file = os.path.join(tmp, "batch_progress.json")
        answers = iter(answers)
        buf = io.StringIO()
        with mock.patch.object(scraper, "BATCH_PROGRESS_FILE", prog_file), \
             mock.patch("builtins.input", side_effect=lambda *a: next(answers)), \
             mock.patch.object(console, "configure_collection_settings"), \
             mock.patch.object(database, "is_postgres_available", return_value=True), \
             mock.patch.object(console.time, "sleep"), \
             mock.patch.object(console, "collect_profile", side_effect=collect) as collect_mock, \
             contextlib.redirect_stdout(buf):
            console.run_batch_mode()
        return collect_mock, buf.getvalue()

    def test_batch_not_started_when_session_rejected(self):
        loader = _fake_loader(RuntimeError(LOGIN_ERR))
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(console, "get_instaloader_instance", return_value=loader):
            collect_mock, out = self._run_batch(["https://www.instagram.com/acc1", "", "0", ""],
                                                AssertionError("must not scrape"), tmp)
        self.assertEqual(collect_mock.call_count, 0)
        self.assertIn("login_required", out)
        self.assertIn("Пакет не запущено", out)

    def test_batch_stops_instagram_after_consecutive_blocks(self):
        def blocked(*_a, **_k):
            scraper.CURRENT_SESSION["last_block"] = ("rate_limit", RATE_LIMIT_ERR)
            return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

        urls = ", ".join(f"https://www.instagram.com/acc{i}" for i in range(1, 5))
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(console, "check_instagram_before_batch", return_value=True):
            collect_mock, out = self._run_batch([urls, "", "0"], blocked, tmp)
        self.assertEqual(collect_mock.call_count, scraper.BATCH_MAX_CONSECUTIVE_BLOCKS)
        self.assertIn("Не оброблено через блокування Instagram: @acc3, @acc4", out)
        self.assertIn("Успішно в цьому запуску: 0/4", out)
        self.assertIn("через кілька годин", out)

    def test_batch_progress_per_format_and_db_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            prog_file = os.path.join(tmp, "batch_progress.json")
            with open(prog_file, "w", encoding="utf-8") as f:
                json.dump({"done": ["threads:atb.market.official"],
                           "done_by_fmt": {"1": ["threads:atb.market.official"]}}, f)
            df_p = pd.DataFrame([{"username": "atb.market.official", "full_name": "АТБ", "bio": "Магазин",
                                  "followers": 500, "posts_count": 1,
                                  "profile_url": "https://www.threads.com/@atb.market.official"}])
            df_ps = pd.DataFrame([{"username": "atb.market.official", "shortcode": "TH1", "post_caption": "Акція",
                                   "likes": 10, "comments_count": 1,
                                   "post_url": "https://www.threads.com/@atb.market.official/post/TH1"}])
            df_c = pd.DataFrame([{"shortcode": "TH1", "author": "user1", "comment_text": "Яка ціна?"}])
            answers = iter(["https://www.threads.com/@atb.market.official", "", "2", tmp])
            with mock.patch.object(scraper, "BATCH_PROGRESS_FILE", prog_file), \
                 mock.patch("builtins.input", side_effect=lambda *a: next(answers)), \
                 mock.patch.object(console, "configure_collection_settings"), \
                 mock.patch.object(console, "collect_profile", side_effect=AssertionError("must not re-scrape")), \
                 mock.patch.object(database, "fetch_profile_from_db", return_value=(df_p, df_ps, df_c)), \
                 contextlib.redirect_stdout(io.StringIO()):
                console.run_batch_mode()
            with open(prog_file, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertIn("threads:atb.market.official", saved["done_by_fmt"]["2"])
            self.assertTrue(any(fn.endswith(".docx") for fn in os.listdir(tmp)))

    def test_batch_exports_previous_accounts_missing_from_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "out")
            os.makedirs(folder)
            open(os.path.join(folder, "instagram_report_old_one_2026-12-01_10-00-00.docx"), "w").close()
            prog_file = os.path.join(tmp, "batch_progress.json")
            with open(prog_file, "w", encoding="utf-8") as f:
                json.dump({"done": ["old_one", "old_two"], "done_by_fmt": {"2": ["old_one", "old_two"]}}, f)
            answers = iter(["old_one, old_two", "1", "", "2", folder, "y"])
            fetched = []
            buf = io.StringIO()
            with mock.patch.object(scraper, "BATCH_PROGRESS_FILE", prog_file), \
                 mock.patch("builtins.input", side_effect=lambda *a: next(answers)), \
                 mock.patch.object(console, "configure_collection_settings"), \
                 mock.patch.object(database, "is_postgres_available", return_value=True), \
                 mock.patch.object(database, "fetch_profile_from_db",
                                   side_effect=lambda u, **k: fetched.append(u) or _ig_frames(u)), \
                 mock.patch.object(console, "collect_profile", side_effect=AssertionError("must not re-scrape")), \
                 contextlib.redirect_stdout(buf):
                console.run_batch_mode()
            self.assertEqual(fetched, ["old_two"])  # old_one's report is already in the folder
            self.assertIsNotNone(scraper.find_existing_export(folder, "instagram", "old_two", "2"))
            self.assertIn("Ще 1 акаунтів пропущено", buf.getvalue())


class ConsoleSettingsTests(unittest.TestCase):
    def test_settings_change_the_shared_scraper(self):
        """The console's settings must reach core/scraper.py, which does the collecting."""
        old = (scraper.MAX_COMMENTS_PER_POST, scraper.DOWNLOAD_MEDIA, scraper.DOWNLOAD_VIDEOS)
        self.addCleanup(lambda: setattr(scraper, "MAX_COMMENTS_PER_POST", old[0]) or
                        setattr(scraper, "DOWNLOAD_MEDIA", old[1]) or setattr(scraper, "DOWNLOAD_VIDEOS", old[2]))
        answers = iter(["7", "n", "n", "n", "n", "n"])
        with mock.patch("builtins.input", side_effect=lambda *a: next(answers, "")), \
             contextlib.redirect_stdout(io.StringIO()):
            console.configure_collection_settings()
        self.assertEqual(scraper.MAX_COMMENTS_PER_POST, 7)
        self.assertFalse(scraper.DOWNLOAD_MEDIA)

    def test_large_profiles_are_asked_about_in_the_console(self):
        with mock.patch("builtins.input", side_effect=["n", "300"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(console.ask_large_download(None, 5000), 300)
        self.assertEqual(console.ask_large_download(50, 5000), 50)  # small request: no question


class HtmlGraphTests(unittest.TestCase):
    def test_html_is_utf8_and_trimmed(self):
        comments = pd.DataFrame([
            ("P1", "anna", "Хочу виграти @bo @cid"), ("P1", "bo", "@anna і тобі успіхів"),
            ("P3", "user1234567", "@a1 @a2 @a3 @a4 @a5 @a6 @a7 @a8 @a9 @a10"),
        ], columns=["shortcode", "author", "comment_text"])
        G = osint.build_mention_graph(comments)
        with tempfile.TemporaryDirectory() as tmp:
            path, shown = console.save_graph_html(G, os.path.join(tmp, "g.html"), "Граф згадок", max_nodes=5)
            with open(path, encoding="utf-8") as f:
                page = f.read()
        self.assertEqual(shown, 5)
        self.assertIn("<title>Граф згадок</title>", page)
        self.assertIn("vis-network", page)  # library embedded: works offline


if __name__ == "__main__":
    unittest.main()
