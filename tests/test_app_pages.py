"""Tests for the app's Mention Graph, Database and Settings pages, dialogs, sample data and the follow check."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import database, scraper  # noqa: E402
from gui import service  # noqa: E402


def fresh_state() -> dict:
    return {"platform": "instagram", "options": dict(service.DEFAULT_OPTIONS), "accounts": {}, "runs": [],
            "recent": [], "current": None, "queue": []}


class StateTestCase(unittest.TestCase):
    """Every test gets its own STATE and never writes gui_state.json."""

    def setUp(self):
        for patcher in (mock.patch.object(service, "STATE", fresh_state()),
                        mock.patch.object(service, "save_state"),
                        mock.patch.dict(service._memory, clear=True),
                        mock.patch.object(service, "SAMPLE_KEYS", set())):
            patcher.start()
            self.addCleanup(patcher.stop)


def comments(rows) -> pd.DataFrame:
    return pd.DataFrame([{"shortcode": "p1", "author": a, "comment_text": t} for a, t in rows])


class LargeDownloadTests(StateTestCase):
    def test_console_hook(self):
        with mock.patch.object(scraper, "LARGE_DOWNLOAD_ASK", lambda requested, available: 7):
            self.assertEqual(scraper.confirm_large_download(None, 5000), 7)

    def job(self, **options):
        job = service.ScrapeJob([{"platform": "instagram", "username": "big"}], options)
        job.index = 0
        return job

    def test_small_profiles_and_batches_are_not_asked(self):
        service.STATE["large_threshold"] = 100
        self.assertEqual(self.job().ask_large(None, 80), None)
        self.assertEqual(self.job(batch=True).ask_large(None, 5000), None)
        service.STATE["large_threshold"] = 0  # 0 = never ask
        self.assertEqual(self.job().ask_large(50, 5000), 50)

    def ask(self, job, answer):
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("v", job.ask_large(None, 5000)))
        t.start()
        for _ in range(100):
            if job.question:
                break
            time.sleep(0.02)
        self.assertEqual(job.question["posts"], 5000)
        self.assertEqual(job.question["default"], 100)
        job.answer_question(answer)
        t.join(2)
        self.assertIsNone(job.question)
        return result["v"]

    def test_answers(self):
        service.STATE["large_threshold"] = 100
        self.assertIsNone(self.ask(self.job(), "all"))
        self.assertEqual(self.ask(self.job(), 250), 250)
        job = self.job()
        self.assertIsNone(self.ask(job, "stop"))
        self.assertTrue(job.should_stop())


class MentionGraphTests(StateTestCase):
    def graph(self):
        comm = comments([("anna", "@shop @olga look"), ("anna", "@shop again"), ("olga", "@anna hi"),
                         ("ivan", "@shop"), ("shop", "thanks @anna")])
        with mock.patch.object(service, "load_dataset", return_value=(pd.DataFrame(), pd.DataFrame(), comm)):
            service._mention_cache.clear()
            return service.mention_graph("instagram", "Shop")

    def test_counts_and_details(self):
        g = self.graph()
        self.assertEqual(g["owner"], "shop")
        self.assertEqual(g["edges"][0], ("anna", "shop", 2))
        self.assertEqual(g["counts"], {1: 5, 2: 1, 5: 0})
        self.assertEqual(g["nodes"]["shop"]["mentioned"], 3)
        self.assertEqual(g["nodes"]["anna"]["mentions"], 3)
        self.assertEqual(g["nodes"]["anna"]["partner"], "shop")  # 2 tags to + 1 from the shop

    def test_view_filters_and_limits(self):
        g = self.graph()
        self.assertEqual(service.mention_view(g, 2)["edges"], [("anna", "shop", 2)])
        small = service.mention_view(g, 1, max_nodes=2)
        self.assertEqual(set(small["nodes"]), {"anna", "shop"})
        self.assertEqual(small["accounts"], 4)

    def test_save_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = service.save_png("data:image/png;base64,iVBORw0KGgo=", os.path.join(tmp, "g.png"))
            with open(out, "rb") as f:
                self.assertEqual(f.read(), b"\x89PNG\r\n\x1a\n")
        with self.assertRaises(ValueError):
            service.save_png("data:text/plain;base64,aGk=", "x.png")


class SettingsTests(StateTestCase):
    def test_save_and_reset(self):
        service.STATE["batch_options"] = {"export_fmt": "1"}
        service.save_settings({"max_posts": 20, "comments_per_post": 30, "large_threshold": 300,
                               "export_folder": "D:/reports", "save_photos": False, "save_videos": True,
                               "skip_in_db": True, "warn_anon": False})
        s = service.collection_settings()
        self.assertEqual((s["max_posts"], s["comments_per_post"], s["large_threshold"]), (20, 30, 300))
        self.assertEqual(service.reports_dir(), "D:/reports")
        self.assertTrue(service.STATE["skip_anon_warning"])
        self.assertEqual(service.STATE["batch_options"],
                         {"export_fmt": "1", "max_posts": 20, "comments_per_post": 30, "save_photos": False,
                          "save_videos": True, "export_folder": "D:/reports"})
        s = service.reset_settings()
        self.assertEqual(s["max_posts"], service.DEFAULT_OPTIONS["max_posts"])
        self.assertEqual(s["large_threshold"], scraper.LARGE_DOWNLOAD_THRESHOLD)
        self.assertEqual(service.reports_dir(), service.EXPORT_DIR)
        self.assertTrue(s["warn_anon"])


class SampleDataTests(StateTestCase):
    def test_sample_profile_stays_out_of_the_database(self):
        r = service.load_sample_data()
        key = service.key_of("instagram", r["username"])
        self.assertIn(key, service.SAMPLE_KEYS)
        self.assertEqual(service.STATE["current"], {"platform": "instagram", "username": r["username"]})
        with mock.patch.object(service.database, "save_to_postgres") as save:
            self.assertEqual(service.save_memory_to_db(), 0)
            save.assert_not_called()
        with mock.patch.object(service.database, "is_postgres_available", return_value=True), \
                mock.patch.object(service.database, "list_profiles", return_value=[]):
            self.assertEqual([p["key"] for p in service.list_profiles()], [key])
        self.assertTrue(service.delete_profile("instagram", r["username"])[0])
        self.assertNotIn(key, service._memory)
        self.assertIsNone(service.STATE["current"])

    def test_sample_wins_over_an_old_copy_in_the_database(self):
        r = service.load_sample_data()
        old = {"username": r["username"], "platform": "instagram", "full_name": "", "followers": 0, "posts_count": 2,
               "stored_posts": 2, "stored_comments": 6, "latest_post_date": None, "profile_url": ""}
        service._dataset_cache.clear()
        with mock.patch.object(service.database, "is_postgres_available", return_value=True), \
                mock.patch.object(service.database, "list_profiles", return_value=[old]), \
                mock.patch.object(service.database, "fetch_profile_from_db") as fetch:
            rows = service.list_profiles()
            d = service.profile_detail("instagram", r["username"])
        fetch.assert_not_called()
        self.assertEqual([p["status"] for p in rows], ["SAMPLE"])  # listed once
        self.assertEqual(d["comments"], 4)
        self.assertTrue(d["sample"])
        with self.assertRaises(RuntimeError):
            service.start_scrape([{"platform": "instagram", "username": r["username"]}], {})

    def test_add_to_queue(self):
        self.assertTrue(service.add_to_queue("instagram", "anna"))
        self.assertFalse(service.add_to_queue("instagram", "ANNA"))
        self.assertEqual(service.STATE["queue"], [{"platform": "instagram", "username": "anna"}])


class FollowCheckTests(StateTestCase):
    def setUp(self):
        super().setUp()
        rows = [{"author": f"user{i}", "comment_text": "want"} for i in range(6)]
        for patcher in (mock.patch.object(service, "_comments_for_post", return_value=("instagram", rows)),
                        mock.patch.dict(scraper.CURRENT_SESSION, {"logged_in": True})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def draw(self, follows, account="shop"):
        with mock.patch.object(service, "follows_account", side_effect=follows):
            return service.giveaway("https://www.instagram.com/p/ABC/", "", 0, True, False, must_follow=account)

    def test_redraws_until_someone_follows(self):
        calls = []
        r = self.draw(lambda user, account: calls.append(user) or len(calls) == 3)
        self.assertEqual(r["winner"]["author"], calls[-1])
        self.assertEqual(r["not_following"], calls[:2])
        self.assertEqual(r["must_follow"], "shop")

    def test_gives_up_after_the_limit(self):
        with mock.patch.object(service, "MAX_FOLLOW_CHECKS", 3):
            r = self.draw(lambda user, account: False)
        self.assertIsNone(r["winner"])
        self.assertEqual(len(r["not_following"]), 3)

    def test_needs_sign_in_and_an_instagram_post(self):
        with mock.patch.dict(scraper.CURRENT_SESSION, {"logged_in": False}), self.assertRaises(ValueError):
            self.draw(lambda u, a: True)
        with self.assertRaises(ValueError):
            service.giveaway("https://www.threads.com/@x/post/ABC", "", 0, True, False, must_follow="x")

    def test_empty_account_means_the_post_author(self):
        with mock.patch.object(service, "post_owner", return_value="owner"):
            self.assertEqual(self.draw(lambda u, a: a == "owner", account="")["must_follow"], "owner")

    def test_follows_account_searches_the_follower_list(self):
        answers = {"api/v1/users/shop/usernameinfo/": {"status": "ok", "user": {"pk": 42}},
                   "api/v1/friendships/42/followers/": {"status": "ok", "users": [{"username": "Anna"}]}}
        loader = mock.Mock()
        loader.context.get_iphone_json.side_effect = lambda path, params: answers[path]
        with mock.patch.object(scraper, "get_instaloader_instance", return_value=loader), \
                mock.patch.dict(service._account_ids, clear=True):
            self.assertTrue(service.follows_account("@anna", "@Shop"))
            self.assertFalse(service.follows_account("olga", "shop"))
            loader.context.get_iphone_json.side_effect = RuntimeError("429 Too Many Requests")
            with self.assertRaises(ValueError):
                service.follows_account("olga", "other")


class DatabasePageTests(StateTestCase):
    def test_overview_tables_and_sizes(self):
        ov = {"db": True, "profiles": 3, "posts": 10, "comments": 50, "last_run": None,
              "instagram": {"profiles": 2, "posts": 8, "comments": 40},
              "threads": {"profiles": 1, "posts": 2, "comments": 10}}
        service.STATE["runs"] = [{"at": "2026-12-01T10:00:00"}] * 10
        with mock.patch.object(service, "overview", return_value=ov), \
                mock.patch.object(service.database, "get_db_size", return_value=5 * 1024 ** 2):
            d = service.database_overview()
        self.assertEqual([(t["name"], t["rows"]) for t in d["tables"]],
                         [("profiles", 2), ("posts", 8), ("comments", 40),
                          ("threads_profiles", 1), ("threads_posts", 2), ("threads_comments", 10)])
        self.assertEqual(service.human_size(d["size"]), "5 MB")
        self.assertEqual(len(d["runs"]), 8)
        self.assertEqual(service.human_size(None), "—")
        self.assertEqual(service.human_size(3 * 1024 ** 3), "3.0 GB")

    def test_blocked_accounts(self):
        job = service.ScrapeJob([{"platform": "instagram", "username": u} for u in ("a", "b", "c")]
                                + [{"platform": "threads", "username": "t"}], {})
        job.accounts[0]["state"] = "limited"
        job.accounts[1].update(state="skipped", message="Instagram is blocking requests, try again later")
        job.accounts[2]["state"] = "done"
        job.accounts[3]["state"] = "limited"
        self.assertEqual([a["username"] for a in service.blocked_accounts(job)], ["a", "b"])


def _ig_frames(username: str):
    df_p = pd.DataFrame([{"username": username, "full_name": username, "bio": "", "followers": 1,
                          "posts_count": 1, "profile_url": f"https://www.instagram.com/{username}"}])
    df_ps = pd.DataFrame([{"username": username, "shortcode": f"SC_{username}", "post_caption": "post",
                           "likes": 1, "comments_count": 0, "post_url": f"https://www.instagram.com/p/SC_{username}"}])
    return df_p, df_ps, pd.DataFrame(columns=["shortcode", "author", "comment_text"])


class AppBatchExportTests(unittest.TestCase):
    """Accounts exported by an earlier batch must still land in the folder chosen now."""

    def test_app_batch_exports_skipped_accounts_missing_from_folder(self):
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
            with mock.patch.object(scraper, "BATCH_PROGRESS_FILE", prog_file), \
                 mock.patch.object(service, "STATE", state), \
                 mock.patch.object(service, "save_state"), \
                 mock.patch.object(database, "get_db_stats", return_value={"connected": False}), \
                 mock.patch.object(database, "fetch_profile_from_db", side_effect=lambda u, **k: _ig_frames(u)), \
                 mock.patch.object(scraper, "collect_profile", side_effect=AssertionError("must not re-scrape")):
                service._run_job(job)
            one, two = job.accounts
            self.assertEqual(one["state"], "skipped")
            self.assertIn("already in the folder", one["message"])
            self.assertEqual(two["state"], "db")
            self.assertEqual([os.path.basename(f["path"])[:30] for f in job.exported],
                             ["instagram_report_old_two_2026-"])


class StopTests(StateTestCase):
    """Stop ends the run at once, drops the accounts that never started and forgets the queue."""

    def test_waits_and_retries_end_as_soon_as_stop_is_pressed(self):
        with mock.patch.object(scraper, "STOP_REQUESTED", lambda: True):
            started = time.time()
            scraper.wait(30)
            self.assertLess(time.time() - started, 1)
            L = mock.Mock()
            L.context.get_iphone_json.side_effect = ConnectionError("timeout")
            with self.assertRaises(ConnectionError):
                scraper.iphone_json_with_retry(L, "api/v1/x/", {})
            self.assertEqual(L.context.get_iphone_json.call_count, 1)  # no 30 s wait and no second try

    def test_stop_drops_the_accounts_that_did_not_start(self):
        accounts = [{"platform": "instagram", "username": u} for u in ("first", "second", "third")]
        job = service.ScrapeJob(accounts, dict(service.DEFAULT_OPTIONS))

        def collect(platform, username, max_posts, progress_cb=None, should_stop=None):
            self.assertEqual(scraper.STOP_REQUESTED, job.should_stop)
            job.stop()  # pressed while the first account is being scraped
            return _ig_frames(username)

        with mock.patch.object(database, "get_db_stats", return_value={"connected": False}), \
             mock.patch.object(scraper, "collect_profile", side_effect=collect) as collect_mock:
            started = time.time()
            service._run_job(job)
        self.assertLess(time.time() - started, 5)  # no 15-30 s pause before the next account
        self.assertEqual(collect_mock.call_count, 1)
        self.assertEqual([a["username"] for a in job.accounts], ["first"])
        self.assertEqual(job.status, "stopped")
        self.assertIsNone(scraper.STOP_REQUESTED)

    def test_stop_button_forgets_the_queue(self):
        service.STATE["queue"] = [{"platform": "instagram", "username": "a"},
                                  {"platform": "threads", "username": "b"}]
        job = service.ScrapeJob(service.STATE["queue"], {})
        with mock.patch.object(service, "JOB", job):
            self.assertTrue(service.stop_scrape_and_clear_queue())
        self.assertEqual(service.STATE["queue"], [])
        self.assertTrue(job.should_stop())


if __name__ == "__main__":
    unittest.main()
