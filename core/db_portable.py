"""
PostgreSQL without Docker (Windows): downloads the server binaries once into postgres_local/
and runs them from there on port 5433, with the same user, password and database as the Docker setup.

The binaries are the ones published for the embedded-postgres project on Maven Central.
"""
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

import psycopg2

VERSION = "16.16.0"
URL = ("https://repo1.maven.org/maven2/io/zonky/test/postgres/embedded-postgres-binaries-windows-amd64/"
       f"{VERSION}/embedded-postgres-binaries-windows-amd64-{VERSION}.jar")
SHA256 = "f9244f7a47415f8b777b6113b59209033de598965340926d992a70dcf3f557ad"
SIZE_MB = 24
PORT = 5433

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "postgres_local")
BIN_ROOT = os.path.join(ROOT, "pg")
DATA = os.path.join(ROOT, "data")
LOG_FILE = os.path.join(ROOT, "server.log")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class PortableError(Exception):
    """A step failed; the message is shown to the person as it is."""


def supported() -> bool:
    return sys.platform == "win32"


def _tool(name: str) -> str:
    return os.path.join(BIN_ROOT, "bin", f"{name}.exe")


def downloaded() -> bool:
    return os.path.isfile(_tool("pg_ctl"))


def installed() -> bool:
    """True once a local database exists: from then on it is the one the app uses."""
    return downloaded() and os.path.isfile(os.path.join(DATA, "PG_VERSION"))


def _download(progress) -> bytes:
    data, digest = io.BytesIO(), hashlib.sha256()
    try:
        with urllib.request.urlopen(URL, timeout=30) as response:
            total = int(response.headers.get("Content-Length") or 0)
            shown = -1
            while chunk := response.read(256 * 1024):
                data.write(chunk)
                digest.update(chunk)
                percent = data.tell() * 100 // total if total else 0
                if percent != shown:
                    shown = percent
                    progress(f"Downloading PostgreSQL… {percent}%")
    except OSError as e:
        raise PortableError(f"The download failed: {e}. Check your internet connection and try again.")
    if digest.hexdigest() != SHA256:
        raise PortableError("The downloaded file is damaged or not the expected one, so it was not used.")
    return data.getvalue()


def _unpack(jar: bytes):
    """The .jar is a zip holding one .txz with bin/, lib/ and share/."""
    partial = BIN_ROOT + ".partial"
    shutil.rmtree(partial, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(jar)) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".txz"))
        with tarfile.open(fileobj=io.BytesIO(archive.read(name)), mode="r:xz") as tar:
            tar.extractall(partial, filter="data")
    shutil.rmtree(BIN_ROOT, ignore_errors=True)
    os.rename(partial, BIN_ROOT)


def _run(*args: str, timeout: int = 180) -> bool:
    # Output is discarded on purpose: the server started by pg_ctl would keep a pipe open forever.
    try:
        done = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _create_cluster():
    partial = DATA + ".partial"
    shutil.rmtree(partial, ignore_errors=True)
    password_file = os.path.join(ROOT, "password.txt")
    with open(password_file, "w", encoding="ascii") as f:
        f.write("postgres")
    try:
        ok = _run(_tool("initdb"), "-D", partial, "-U", "postgres", "--encoding=UTF8",
                  "--auth=scram-sha-256", f"--pwfile={password_file}")
    finally:
        os.remove(password_file)
    if not ok:
        raise PortableError(f"PostgreSQL could not set up its data folder in {ROOT}.")
    os.rename(partial, DATA)


def install(progress):
    """Downloads the server if it is missing and creates the data folder."""
    os.makedirs(ROOT, exist_ok=True)
    if not downloaded():
        jar = _download(progress)
        progress("Unpacking PostgreSQL…")
        _unpack(jar)
    if not installed():
        progress("Setting up the database…")
        _create_cluster()


def _create_database():
    conn = psycopg2.connect(host="localhost", port=PORT, user="postgres", password="postgres",
                            dbname="postgres", connect_timeout=5)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = 'instagram_nlp'")
            if not cur.fetchone():
                cur.execute("CREATE DATABASE instagram_nlp")
    finally:
        conn.close()


def start(progress):
    progress("Starting the database…")
    if not _run(_tool("pg_ctl"), "status", "-D", DATA):
        if not _run(_tool("pg_ctl"), "start", "-D", DATA, "-l", LOG_FILE, "-o", f"-p {PORT}", "-w"):
            raise PortableError(f"The local database did not start (is port {PORT} taken?). See {LOG_FILE}")
    try:
        _create_database()
    except psycopg2.Error as e:
        raise PortableError(f"The local database started but refused the connection: {e}")
