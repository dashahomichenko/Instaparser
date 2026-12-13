"""db_launcher: which docker commands run in each situation (no real Docker is used)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db_launcher  # noqa: E402


class ConnectTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(db_launcher.db_portable, "installed", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_connect(self, available, commands=None, docker="docker"):
        """`available` are the successive answers of is_postgres_available; `commands` maps verb -> result."""
        calls = []

        def fake_docker(_docker, *args, **kwargs):
            calls.append(args[0])
            return (commands or {}).get(args[0], (True, ""))

        with mock.patch.object(db_launcher.database, "is_postgres_available", side_effect=available), \
                mock.patch.object(db_launcher.database, "init_db", return_value=True), \
                mock.patch.object(db_launcher.database, "DEFAULT_DB_URL", db_launcher.DEFAULT_URL), \
                mock.patch.object(db_launcher, "_find_docker", return_value=docker), \
                mock.patch.object(db_launcher, "_docker", side_effect=fake_docker), \
                mock.patch.object(db_launcher.time, "sleep"):
            db_launcher.connect()
        return calls

    def test_already_running_does_not_touch_docker(self):
        self.assertEqual(self.run_connect([True]), [])

    def test_starts_existing_container(self):
        self.assertEqual(self.run_connect([False, True]), ["info", "container", "start"])

    def test_creates_missing_container(self):
        calls = self.run_connect([False, False, True], {"container": (False, "no such container")})
        self.assertEqual(calls, ["info", "container", "run"])

    def test_starts_docker_desktop_when_engine_is_down(self):
        answers = iter([(False, ""), (True, "")])
        with mock.patch.object(db_launcher, "_start_docker_desktop") as desktop, \
                mock.patch.object(db_launcher.database, "is_postgres_available", side_effect=[False, True]), \
                mock.patch.object(db_launcher.database, "init_db", return_value=True), \
                mock.patch.object(db_launcher.database, "DEFAULT_DB_URL", db_launcher.DEFAULT_URL), \
                mock.patch.object(db_launcher, "_find_docker", return_value="docker"), \
                mock.patch.object(db_launcher, "_docker",
                                  side_effect=lambda _d, *a, **k: next(answers) if a[0] == "info" else (True, "")), \
                mock.patch.object(db_launcher.time, "sleep"):
            db_launcher.connect()
        desktop.assert_called_once()

    def test_reports_docker_error(self):
        with self.assertRaisesRegex(db_launcher.LaunchError, "port is already allocated"):
            self.run_connect([False], {"start": (False, "port is already allocated")})


class PortableTest(unittest.TestCase):
    def connect(self, installed=False, downloaded=False, docker=None, allow_download=False):
        portable = db_launcher.db_portable
        with mock.patch.object(db_launcher.database, "is_postgres_available", side_effect=[False, True]), \
                mock.patch.object(db_launcher.database, "init_db", return_value=True), \
                mock.patch.object(db_launcher.database, "DEFAULT_DB_URL", db_launcher.DEFAULT_URL), \
                mock.patch.object(db_launcher, "_find_docker", return_value=docker), \
                mock.patch.object(db_launcher, "_start_container") as container, \
                mock.patch.object(portable, "installed", return_value=installed), \
                mock.patch.object(portable, "downloaded", return_value=downloaded), \
                mock.patch.object(portable, "supported", return_value=True), \
                mock.patch.object(portable, "install") as install, \
                mock.patch.object(portable, "start") as start:
            db_launcher.connect(allow_download=allow_download)
        return container.called, install.called, start.called

    def test_asks_before_downloading(self):
        with self.assertRaises(db_launcher.DownloadNeeded):
            self.connect()

    def test_downloads_once_agreed(self):
        self.assertEqual(self.connect(allow_download=True), (False, True, True))

    def test_existing_local_database_wins_over_docker(self):
        self.assertEqual(self.connect(installed=True, docker="docker"), (False, False, True))

    def test_docker_is_preferred_for_a_new_setup(self):
        self.assertEqual(self.connect(docker="docker"), (True, False, False))

    def test_damaged_download_is_rejected(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        response.read.side_effect = [b"not postgres", b""]
        with mock.patch.object(db_launcher.db_portable.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(db_launcher.db_portable.PortableError, "damaged"):
                db_launcher.db_portable._download(lambda message: None)


if __name__ == "__main__":
    unittest.main()
