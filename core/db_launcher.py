"""
Brings the PostgreSQL database up. With Docker: starts Docker Desktop, then starts the instagram_postgres
container, creating it on first use (same settings as in README.md). Without Docker: runs a local copy
of PostgreSQL (db_portable.py). Once that local database exists it stays the one in use.
"""
import os
import shutil
import subprocess
import sys
import time

from core import database, db_portable

CONTAINER = "instagram_postgres"
DEFAULT_URL = "postgresql+psycopg2://postgres:postgres@localhost:5433/instagram_nlp"
RUN_ARGS = [
    "run", "--name", CONTAINER,
    "-e", "POSTGRES_USER=postgres", "-e", "POSTGRES_PASSWORD=postgres", "-e", "POSTGRES_DB=instagram_nlp",
    "-p", "5433:5432", "-v", "instagram_pgdata:/var/lib/postgresql/data", "-d", "postgres:16",
]
DOCKER_WAIT = 180    # seconds for Docker Desktop to start
DATABASE_WAIT = 60   # seconds for PostgreSQL to accept connections
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class LaunchError(Exception):
    """A step failed; the message is shown to the person as it is."""


class DownloadNeeded(LaunchError):
    """No Docker and no local database yet: the person has to agree to the download first."""


def _find_docker() -> str | None:
    found = shutil.which("docker")
    if found:
        return found
    path = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                        "Docker", "Docker", "resources", "bin", "docker.exe")
    return path if os.path.isfile(path) else None


def _docker(docker: str, *args: str, timeout: int = 60) -> tuple[bool, str]:
    """Runs one docker command. Returns (succeeded, last line of its output)."""
    try:
        done = subprocess.run([docker, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, f"docker {args[0]} took longer than {timeout} s"
    except OSError as e:
        return False, str(e)
    lines = (done.stdout if done.returncode == 0 else done.stderr).strip().splitlines()
    return done.returncode == 0, lines[-1] if lines else ""


def _start_docker_desktop():
    if sys.platform == "win32":
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")]
        for root in roots:
            exe = os.path.join(root, "Docker", "Docker", "Docker Desktop.exe")
            if os.path.isfile(exe):
                subprocess.Popen([exe], creationflags=NO_WINDOW)
                return
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-a", "Docker"])
        return
    raise LaunchError("Docker is not running and Docker Desktop was not found. Start Docker, then try again.")


def _wait(check, seconds: int) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if check():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(2)


def _ready():
    if not database.init_db():
        raise LaunchError("The database answers, but its tables could not be created.")


def connect(progress=lambda message: None, allow_download: bool = False):
    """Makes the database available and creates the tables. Raises LaunchError when it cannot."""
    if database.is_postgres_available():
        return _ready()
    if database.DEFAULT_DB_URL != DEFAULT_URL:
        raise LaunchError("DATABASE_URL points to your own server, which does not answer. Start that server.")
    docker = None if db_portable.installed() else _find_docker()
    if docker:
        _start_container(docker, progress)
    else:
        _start_portable(progress, allow_download)
    progress("Waiting for the database…")
    if not _wait(database.is_postgres_available, DATABASE_WAIT):
        raise LaunchError("The database was started, but it does not answer.")
    _ready()


def _start_portable(progress, allow_download: bool):
    if not db_portable.installed():
        if not db_portable.supported():
            raise LaunchError("Docker is not installed. Install Docker, then click again.")
        if not db_portable.downloaded() and not allow_download:
            raise DownloadNeeded("PostgreSQL has to be downloaded first.")
    try:
        if not db_portable.installed():
            db_portable.install(progress)
        db_portable.start(progress)
    except db_portable.PortableError as e:
        raise LaunchError(str(e))


def _start_container(docker: str, progress):
    def engine_up() -> bool:
        return _docker(docker, "info", "--format", "{{.ServerVersion}}", timeout=20)[0]

    if not engine_up():
        progress("Starting Docker Desktop…")
        _start_docker_desktop()
        if not _wait(engine_up, DOCKER_WAIT):
            raise LaunchError("Docker Desktop did not start in time. Open it to see why, then try again.")

    if _docker(docker, "container", "inspect", CONTAINER)[0]:
        progress("Starting the database…")
        ok, out = _docker(docker, "start", CONTAINER)
    else:
        progress("Creating the database (the first time downloads PostgreSQL)…")
        ok, out = _docker(docker, *RUN_ARGS, timeout=900)
    if not ok:
        raise LaunchError(f"Docker could not start the database: {out}")
