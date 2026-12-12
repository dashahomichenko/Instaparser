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


RATE_LIMIT_ERR = ('Query to https://i.instagram.com/api/v1/users/bbc_ua/usernameinfo/ responded with '
                  '"401 Unauthorized": {"message":"Please wait a few minutes before you try again.",'
                  '"require_login":true,"status":"fail"}')
LOGIN_ERR = ('Query to https://i.instagram.com/api/v1/accounts/current_user/ responded with '
             '"403 Forbidden": {"message":"login_required","logout_reason":2,"status":"fail"}')
CHECKPOINT_ERR = ('Query to https://i.instagram.com/api/v1/feed/user/1/ responded with "400 Bad Request": '
                  '{"message":"challenge_required","status":"fail"}')


def _fake_loader(get_iphone_json):
    loader = mock.Mock()
    loader.context.is_logged_in = True
    loader.context.get_iphone_json.side_effect = get_iphone_json
    return loader


class InstagramBlockTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(main.CURRENT_SESSION, {"logged_in": True, "username": "tester", "last_block": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_classify_instagram_error(self):
        self.assertEqual(main.classify_instagram_error(RATE_LIMIT_ERR), "rate_limit")
        self.assertEqual(main.classify_instagram_error("429 Too Many Requests when accessing ..."), "rate_limit")
        self.assertEqual(main.classify_instagram_error(LOGIN_ERR), "login")
        self.assertEqual(main.classify_instagram_error(CHECKPOINT_ERR), "checkpoint")
        self.assertIsNone(main.classify_instagram_error("Profile irina_honcharuk does not exist."))
        self.assertIsNone(main.classify_instagram_error("HTTPSConnectionPool: Read timed out."))

    def test_blocked_session_skips_web_fallback_and_shows_real_error(self):
        import contextlib
        import io
        import instaloader
        loader = _fake_loader(instaloader.exceptions.AbortDownloadException(RATE_LIMIT_ERR))
        buf = io.StringIO()
        with mock.patch.object(main, "get_instaloader_instance", return_value=loader), \
             mock.patch.object(database, "is_postgres_available", return_value=True), \
             mock.patch.object(database, "fetch_profile_from_db", return_value=(pd.DataFrame(), pd.DataFrame(), pd.DataFrame())), \
             mock.patch.object(database, "save_to_postgres", return_value=(True, "")), \
             mock.patch.object(instaloader.Profile, "from_username", side_effect=AssertionError("web fallback must not run")), \
             contextlib.redirect_stdout(buf):
            _, posts, _ = main.get_or_sync_profile("bbc_ua")
        out = buf.getvalue()
        self.assertTrue(posts.empty)
        self.assertEqual(main.CURRENT_SESSION["last_block"][0], "rate_limit")
        self.assertIn("Please wait a few minutes", out)
        self.assertIn("@tester", out)

    def test_other_mobile_error_is_printed_before_web_fallback(self):
        import contextlib
        import io
        import instaloader
        loader = _fake_loader(instaloader.exceptions.ConnectionException("Read timed out"))
        buf = io.StringIO()
        with mock.patch.object(main, "get_instaloader_instance", return_value=loader), \
             mock.patch.object(database, "is_postgres_available", return_value=True), \
             mock.patch.object(database, "fetch_profile_from_db", return_value=(pd.DataFrame(), pd.DataFrame(), pd.DataFrame())), \
             mock.patch.object(database, "save_to_postgres", return_value=(True, "")), \
             mock.patch.object(instaloader.Profile, "from_username",
                               side_effect=instaloader.exceptions.ProfileNotExistsException("Profile x does not exist.")) as web, \
             contextlib.redirect_stdout(buf):
            main.get_or_sync_profile("some_user")
        self.assertEqual(web.call_count, 1)
        self.assertIn("Мобільний API не відповів: Read timed out", buf.getvalue())
        self.assertIsNone(main.CURRENT_SESSION["last_block"])

    def test_probe_instagram_session(self):
        ok = _fake_loader(lambda *a: {"status": "ok", "user": {"username": "tester"}})
        self.assertEqual(main.probe_instagram_session(ok), ("tester", None, ""))
        self.assertEqual(main.check_login_via_api(ok), "tester")

        bad = _fake_loader(RuntimeError(LOGIN_ERR))
        name, block, detail = main.probe_instagram_session(bad)
        self.assertIsNone(name)
        self.assertEqual(block, "login")
        self.assertIn("login_required", detail)

    def _run_batch(self, answers, collect, tmp):
        import contextlib
        import io
        prog_file = os.path.join(tmp, "batch_progress.json")
        answers = iter(answers)
        buf = io.StringIO()
        with mock.patch.object(main, "BATCH_PROGRESS_FILE", prog_file), \
             mock.patch("builtins.input", side_effect=lambda *a: next(answers)), \
             mock.patch.object(main, "configure_collection_settings"), \
             mock.patch.object(database, "is_postgres_available", return_value=True), \
             mock.patch.object(main.time, "sleep"), \
             mock.patch.object(main, "collect_profile", side_effect=collect) as collect_mock, \
             contextlib.redirect_stdout(buf):
            main.run_batch_mode()
        return collect_mock, buf.getvalue()

    def test_batch_stops_instagram_after_consecutive_blocks(self):
        def blocked(*_a, **_k):
            main.CURRENT_SESSION["last_block"] = ("rate_limit", RATE_LIMIT_ERR)
            return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

        urls = ", ".join(f"https://www.instagram.com/acc{i}" for i in range(1, 5))
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(main, "check_instagram_before_batch", return_value=True):
            collect_mock, out = self._run_batch([urls, "", "0"], blocked, tmp)
        self.assertEqual(collect_mock.call_count, main.BATCH_MAX_CONSECUTIVE_BLOCKS)
        self.assertIn("Не оброблено через блокування Instagram: @acc3, @acc4", out)
        self.assertIn("Успішно в цьому запуску: 0/4", out)
        self.assertIn("через кілька годин", out)

    def test_batch_not_started_when_session_rejected(self):
        loader = _fake_loader(RuntimeError(LOGIN_ERR))
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(main, "get_instaloader_instance", return_value=loader):
            collect_mock, out = self._run_batch(["https://www.instagram.com/acc1", "", "0", ""],
                                                AssertionError("must not scrape"), tmp)
        self.assertEqual(collect_mock.call_count, 0)
        self.assertIn("login_required", out)
        self.assertIn("Пакет не запущено", out)

    def test_new_sessionid_replaces_old_session_completely(self):
        import instaloader
        loader = instaloader.Instaloader(quiet=True)
        jar = loader.context._session.cookies
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "session.json")
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"username": "tester", "cookies": {"sessionid": "1%3AOLD", "ds_user_id": "1", "mid": "DEVICE"}}, f)
            with mock.patch.object(main, "SESSION_CACHE_FILE", cache):
                main.load_cached_session(loader)
        self.assertEqual([c.value for c in jar if c.name == "sessionid"], ["1%3AOLD"])

        # Instaloader запам'ятовує токен старої сесії з відповіді Instagram
        loader.context.iphone_headers["authorization"] = "Bearer IGT:2:OLD"
        main.reset_instagram_auth(loader)
        jar.set("sessionid", "1%3ANEW", domain=".instagram.com", path="/")

        self.assertEqual([c.value for c in jar if c.name == "sessionid"], ["1%3ANEW"])
        self.assertEqual(jar.get_dict().get("mid"), "DEVICE")
        self.assertNotIn("authorization", loader.context.iphone_headers)

    def test_rate_controller_announces_long_waits(self):
        import contextlib
        import io
        controller = main.VisibleRateController(mock.Mock())
        buf = io.StringIO()
        with mock.patch.object(main.time, "sleep") as sleep, contextlib.redirect_stdout(buf):
            controller.sleep(5)
            self.assertEqual(buf.getvalue(), "")
            controller.sleep(600)
        self.assertIn("Чекаємо 10 хв 0 с", buf.getvalue())
        self.assertEqual(sleep.call_count, 2)


def _ig_frames(username: str):
    df_p = pd.DataFrame([{"username": username, "full_name": username, "bio": "", "followers": 1,
                          "posts_count": 1, "profile_url": f"https://www.instagram.com/{username}"}])
    df_ps = pd.DataFrame([{"username": username, "shortcode": f"SC_{username}", "post_caption": "post",
                           "likes": 1, "comments_count": 0, "post_url": f"https://www.instagram.com/p/SC_{username}"}])
    return df_p, df_ps, pd.DataFrame(columns=["shortcode", "author", "comment_text"])


class BatchFolderExportTests(unittest.TestCase):
    """Accounts exported by an earlier batch must still land in the folder chosen now."""

    def test_find_existing_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("instagram_report_bbc_2026-12-11_19-59-08.docx",
                         "instagram_report_bbc_ua_2026-12-11_19-59-08.docx",
                         "instagram_data_cnn_2026-12-11_19-59-08.xlsx"):
                open(os.path.join(tmp, name), "w").close()
            self.assertTrue(main.find_existing_export(tmp, "instagram", "bbc", "2").endswith(
                "instagram_report_bbc_2026-12-11_19-59-08.docx"))
            self.assertIsNone(main.find_existing_export(tmp, "instagram", "bbc", "3"))
            self.assertIsNone(main.find_existing_export(tmp, "instagram", "bb", "2"))  # no prefix matches
            self.assertIsNotNone(main.find_existing_export(tmp, "instagram", "cnn", "1"))
            self.assertIsNone(main.find_existing_export(tmp, "threads", "cnn", "1"))
            self.assertIsNone(main.find_existing_export(os.path.join(tmp, "missing"), "instagram", "bbc", "2"))

    def test_console_batch_exports_previous_accounts_missing_from_folder(self):
        import contextlib
        import io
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
            with mock.patch.object(main, "BATCH_PROGRESS_FILE", prog_file), \
                 mock.patch("builtins.input", side_effect=lambda *a: next(answers)), \
                 mock.patch.object(main, "configure_collection_settings"), \
                 mock.patch.object(database, "is_postgres_available", return_value=True), \
                 mock.patch.object(database, "fetch_profile_from_db",
                                   side_effect=lambda u, **k: fetched.append(u) or _ig_frames(u)), \
                 mock.patch.object(main, "collect_profile", side_effect=AssertionError("must not re-scrape")), \
                 contextlib.redirect_stdout(buf):
                main.run_batch_mode()
            out = buf.getvalue()
            self.assertEqual(fetched, ["old_two"])  # old_one's report is already in the folder
            self.assertIsNotNone(main.find_existing_export(folder, "instagram", "old_two", "2"))
            self.assertIn("Ще 1 акаунтів пропущено", out)

    def test_app_batch_exports_skipped_accounts_missing_from_folder(self):
        from gui import service
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "out")
            os.makedirs(folder)
            open(os.path.join(folder, "instagram_report_old_one_2026-12-01_10-00-00.docx"), "w").close()
            prog_file = os.path.join(tmp, "batch_progress.json")
            with open(prog_file, "w", encoding="utf-8") as f:
                json.dump({"done": ["old_one", "old_two"], "done_by_fmt": {"2": ["old_one", "old_two"]}}, f)
            accounts = [{"platform": "instagram", "username": u, "state": "skipped",
                         "message": "processed in an earlier batch"} for u in ("old_one", "old_two")]
            job = service.ScrapeJob(accounts, {**service.DEFAULT_OPTIONS, "batch": True, "export_fmt": "2",
                                               "export_folder": folder, "max_posts": 1})
            state = {**service.STATE, "accounts": {}, "runs": [], "recent": []}
            with mock.patch.object(main, "BATCH_PROGRESS_FILE", prog_file), \
                 mock.patch.object(service, "STATE", state), \
                 mock.patch.object(service, "save_state"), \
                 mock.patch.object(database, "get_db_stats", return_value={"connected": False}), \
                 mock.patch.object(database, "fetch_profile_from_db", side_effect=lambda u, **k: _ig_frames(u)), \
                 mock.patch.object(main, "collect_profile", side_effect=AssertionError("must not re-scrape")):
                service._run_job(job)
            one, two = job.accounts
            self.assertEqual(one["state"], "skipped")
            self.assertIn("already in the folder", one["message"])
            self.assertEqual(two["state"], "db")
            self.assertEqual([os.path.basename(f["path"])[:30] for f in job.exported],
                             ["instagram_report_old_two_2026-"])


if __name__ == "__main__":
    unittest.main()
