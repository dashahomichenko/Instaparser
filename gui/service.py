"""
Service layer between the NiceGUI screens and the core modules
(core/scraper.py, database.py, threads_parser.py, nlp_engine.py).

The desktop app has a single window, so the state here is module-level on purpose.
Everything that touches the network or the database is blocking: call it through
`await run.io_bound(...)` from the UI, never directly in an event handler.
"""
import base64
import io
import json
import os
import random
import re
import sys
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime

import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core import scraper  # noqa: E402  (reconfigures stdout to UTF-8, so import before the log capture below)
from core import corpus_search, database, db_launcher, nlp_engine, osint, threads_parser  # noqa: E402
from core import giveaway as giveaway_core  # noqa: E402

from gui import analytics  # noqa: E402

from core.paths import APP_DIR  # noqa: E402  (after the sys.path line above)

STATE_FILE = os.path.join(APP_DIR, "gui_state.json")
EXPORT_DIR = os.path.join(APP_DIR, "exports")
PLATFORMS = ("instagram", "threads")


# ---------------------------------------------------------------- log capture
class LogBuffer:
    """Keeps the last lines printed by the parser. Lines overwritten with '\\r' (progress bars) are dropped."""

    def __init__(self, maxlen: int = 800):
        self._lines: deque[tuple[int, str]] = deque(maxlen=maxlen)
        self._seq = 0
        self._partial = ""
        self._partial_is_progress = False
        self._lock = threading.Lock()
        self.on_line = None  # callback(line) for markers such as rate-limit waits

    def write(self, text: str):
        with self._lock:
            for part in re.split(r"(\r|\n)", text):
                if part == "\r":
                    self._partial, self._partial_is_progress = "", True
                elif part == "\n":
                    if self._partial.strip() and not self._partial_is_progress:
                        self._commit(self._partial)
                    self._partial, self._partial_is_progress = "", False
                else:
                    self._partial += part

    def _commit(self, line: str):
        self._seq += 1
        self._lines.append((self._seq, line.rstrip()))
        if self.on_line:
            try:
                self.on_line(line)
            except Exception:
                pass

    def since(self, seq: int) -> tuple[list[str], int]:
        with self._lock:
            return [line for s, line in self._lines if s > seq], self._seq


class _Tee(io.TextIOBase):
    def __init__(self, buffer: LogBuffer, original):
        self._buffer, self._original = buffer, original

    @property
    def encoding(self):
        return "utf-8"

    def write(self, s):
        self._buffer.write(s)
        if self._original is not None:
            try:
                self._original.write(s)
            except Exception:
                pass
        return len(s)

    def flush(self):
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:
                pass

    def reconfigure(self, *args, **kwargs):
        pass


LOG = LogBuffer()
if not isinstance(sys.stdout, _Tee):
    sys.stdout = _Tee(LOG, sys.stdout)


# ---------------------------------------------------------------- persisted UI state
_state_lock = threading.Lock()
DEFAULT_OPTIONS = {
    "mode": "all",            # all | posts | profile
    "max_posts": 50,          # 0 = all posts
    "comments_per_post": 50,
    "skip_in_db": False,
    "save_photos": True,
    "save_videos": False,
}


def _load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    data.setdefault("platform", "instagram")
    data.setdefault("options", {})
    data["options"] = {**DEFAULT_OPTIONS, **data["options"]}
    data.setdefault("accounts", {})   # "platform:username" -> last result
    data.setdefault("runs", [])       # finished scrape runs
    data.setdefault("recent", [])     # recent tasks for the Home side panel
    data.setdefault("current", None)  # {"platform", "username"} shown in the Home profile card
    data.setdefault("queue", [])      # usernames listed in step 1
    return data


STATE = _load_state()
SIGNIN_SHOWN = False  # the app opens on the sign-in page once per launch


def save_state():
    with _state_lock:
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(STATE, f, ensure_ascii=False, indent=2, default=str)
        except OSError:
            pass


def add_recent(kind: str, title: str, tone: str, badge: str, path: str | None = None):
    STATE["recent"].insert(0, {"kind": kind, "title": title, "tone": tone, "badge": badge, "path": path,
                               "at": datetime.now().isoformat(timespec="seconds")})
    del STATE["recent"][8:]
    save_state()


def set_current(platform: str, username: str):
    STATE["current"] = {"platform": platform, "username": username}
    save_state()


def key_of(platform: str, username: str) -> str:
    return f"{platform}:{username.lower()}"


# ---------------------------------------------------------------- data in memory (when PostgreSQL is offline)
_memory: dict[str, tuple] = {}
SAMPLE_KEYS: set[str] = set()  # sample profiles: kept in memory only, never written to the database


_dataset_cache: dict[str, tuple[float, tuple]] = {}


def _remember(platform: str, username: str, frames: tuple):
    prof, posts, comm = frames
    if (prof is not None and not prof.empty) or (posts is not None and not posts.empty):
        _memory[key_of(platform, username)] = frames
    forget_dataset(platform, username)


DATA_VERSION = 0  # grows whenever saved data changes (scrape, import, delete): search indexes are rebuilt


def forget_dataset(platform: str, username: str):
    global DATA_VERSION
    _dataset_cache.pop(key_of(platform, username), None)
    DATA_VERSION += 1


def load_dataset(platform: str, username: str, max_age: float = 20.0) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Profile, posts and comments: from PostgreSQL when it is online, otherwise from this session's memory.
    Kept for `max_age` seconds, because one page asks for the same profile several times.
    """
    key = key_of(platform, username)
    hit = _dataset_cache.get(key)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    frames = None
    if key in SAMPLE_KEYS:  # sample data is always the clean copy in memory, even if the database has that name
        frames = _memory.get(key)
    elif database.is_postgres_available():
        frames = database.fetch_profile_from_db(username, platform=platform)
        if frames[0].empty:
            frames = None
    if frames is None:
        frames = _memory.get(key, (pd.DataFrame(), pd.DataFrame(), pd.DataFrame()))
    _dataset_cache[key] = (time.time(), frames)
    return frames


# ---------------------------------------------------------------- connecting the database
class DbConnectJob:
    """Runs db_launcher in a thread, so it goes on while the person moves between pages."""

    def __init__(self, allow_download: bool = False):
        self.allow_download = allow_download
        self.download_needed = False
        self.message = "Connecting…"
        self.error = ""
        self.unsaved = 0  # profiles from memory that could not be written to the database
        self.active = True
        threading.Thread(target=self._run, daemon=True).start()

    def _progress(self, message: str):
        self.message = message

    def _run(self):
        try:
            db_launcher.connect(self._progress, self.allow_download)
            self.unsaved = save_memory_to_db()
        except db_launcher.DownloadNeeded:
            self.download_needed = True
        except db_launcher.LaunchError as e:
            self.error = str(e)
        except Exception as e:
            self.error = f"Could not connect the database: {e}"
        finally:
            self.active = False


DB_JOB: DbConnectJob | None = None


def start_db_connect(allow_download: bool = False) -> DbConnectJob:
    """Returns the running job if there is one, so two clicks never start Docker twice."""
    global DB_JOB
    if not (DB_JOB and DB_JOB.active):
        DB_JOB = DbConnectJob(allow_download)
    return DB_JOB


def start_local_db():
    """On launch: the local database (no Docker) does not start by itself, so the app starts it."""
    if db_launcher.db_portable.installed():
        start_db_connect()


def save_memory_to_db() -> int:
    """Writes what was collected while the database was offline. Returns how many profiles failed."""
    failed = 0
    for key, (prof, posts, comm) in list(_memory.items()):
        if key in SAMPLE_KEYS:
            continue
        ok, msg = database.save_to_postgres(prof, posts, comm, platform=key.split(":", 1)[0])
        if not ok:
            failed += 1
            print(f"[БД] {key}: {msg}")
    _dataset_cache.clear()
    return failed


# ---------------------------------------------------------------- overview / status
def instagram_session() -> dict:
    scraper.get_instaloader_instance()  # loads instagram_session.json once (no network)
    name = scraper.CURRENT_SESSION.get("username") or ""
    known = bool(name) and not name.startswith("невідомий")
    return {"logged_in": bool(scraper.CURRENT_SESSION.get("logged_in")), "username": name if known else ""}


LAST_DB_ONLINE: bool | None = None  # result of the latest overview() call, for quick checks in the UI


def overview() -> dict:
    """Database status and totals for the stat cards and the sidebar."""
    global LAST_DB_ONLINE
    stats = database.get_db_stats()
    LAST_DB_ONLINE = stats["connected"]
    if not stats["connected"]:
        mem_posts = sum(len(f[1]) for f in _memory.values())
        mem_comm = sum(len(f[2]) for f in _memory.values())
        stats.update(profiles=len(_memory), posts=mem_posts, comments=mem_comm)
    runs = STATE["runs"]
    last = runs[0] if runs else None
    return {
        "db": stats["connected"],
        "profiles": stats["profiles"], "posts": stats["posts"], "comments": stats["comments"],
        "instagram": stats.get("instagram", {}), "threads": stats.get("threads", {}),
        "last_run": last,
        "ig": instagram_session(),
        "threads_login": threads_parser.has_threads_profile(),
    }


# ---------------------------------------------------------------- step 1: usernames
def parse_accounts(raw: str, default_platform: str) -> list[dict]:
    """Splits the text from step 1 into unique (platform, username) entries."""
    accounts, seen = [], set()
    for token in scraper.split_account_tokens(raw):
        platform, username = scraper.parse_profile_input(token)
        platform = platform or default_platform
        if username and key_of(platform, username) not in seen:
            seen.add(key_of(platform, username))
            accounts.append({"platform": platform, "username": username})
    return accounts


def check_accounts(accounts: list[dict]) -> list[dict]:
    """Adds in_db / stored_posts / stored_comments / last result to each account."""
    found = database.check_profiles_in_db([(a["platform"], a["username"]) for a in accounts])
    out = []
    for a in accounts:
        info = found.get((a["platform"], a["username"].lower()), {})
        if not info.get("in_db") and key_of(a["platform"], a["username"]) in _memory:
            _, posts, comm = _memory[key_of(a["platform"], a["username"])]
            info = {"in_db": True, "stored_posts": len(posts), "stored_comments": len(comm)}
        out.append({**a, "in_db": bool(info.get("in_db")), "stored_posts": int(info.get("stored_posts", 0)),
                    "stored_comments": int(info.get("stored_comments", 0)),
                    "result": STATE["accounts"].get(key_of(a["platform"], a["username"]))})
    return out


# ---------------------------------------------------------------- step 2: scraping job
class ScrapeJob:
    def __init__(self, accounts: list[dict], options: dict):
        self.accounts = [{"state": "queued", "posts": 0, "comments": 0, "message": "", "elapsed": 0.0, **a}
                         for a in accounts]
        self.exported: list[dict] = []  # files written by batch exports: {"path", "size", "username"}
        self.options = options
        self.status = "running"       # running | paused | waiting | done | stopped
        self.index = 0
        self.current, self.total, self.extra = 0, None, ""
        self.started = time.time()
        self.account_started = self.started
        self.finished = None
        self.note = ""
        self.question: dict | None = None  # "download all N posts?" waiting for an answer in the window
        self.answer = None
        self.alert: dict | None = None     # Instagram stopped the run: checkpoint, login or rate_limit
        self._answered = threading.Event()
        self._pause = threading.Event()
        self._stop = threading.Event()

    # called by scraper.collect_profile / threads_parser for every processed post
    def progress(self, current, total=None, prefix="", extra="", **_):
        self.current, self.total, self.extra = int(current or 0), total, str(extra or "")
        if self.status == "waiting":
            self.status, self.note = "running", ""
        while self._pause.is_set() and not self._stop.is_set():
            self.status = "paused"
            time.sleep(0.3)
        if self.status == "paused":
            self.status = "running"

    def should_stop(self) -> bool:
        return self._stop.is_set()

    def pause(self):
        self._pause.set()
        if self.status == "running":
            self.status = "paused"

    def resume(self):
        self._pause.clear()
        if self.status == "paused":
            self.status = "running"

    def stop(self):
        self._stop.set()
        self._pause.clear()

    @property
    def active(self) -> bool:
        return self.finished is None

    def on_log_line(self, line: str):
        if "[Ліміт запитів]" in line or "[Пауза]" in line:
            self.status, self.note = "waiting", line.strip()

    def eta_seconds(self) -> float | None:
        if not self.total or self.current <= 0:
            return None
        spent = time.time() - self.account_started
        return max(0.0, spent / self.current * (self.total - self.current))

    def ask_large(self, requested: int | None, available: int) -> int | None:
        """scraper.confirm_large_download in the app: asks in a dialog and waits. Returns max_posts (None = all)."""
        limit = large_threshold()
        target = min(requested, available) if requested else available
        if self.options.get("batch") or not limit or target <= limit:
            return requested  # batch runs alone, without questions
        acc = self.accounts[self.index]
        self.answer = None
        self._answered.clear()
        note = self.note
        self.status, self.note = "waiting", f"Waiting for your answer: download all {target:,} posts?"
        self.question = {"id": f"{time.time()}", "kind": "large", "username": acc["username"],
                         "platform": acc["platform"], "posts": target, "default": limit}
        while not self._answered.wait(0.3):
            if self._stop.is_set():
                break
        answer, self.question = self.answer, None
        self.status, self.note = "running", note
        if answer is None or answer == "all":
            return requested
        return max(1, int(answer))

    def answer_question(self, value):
        """'all', a number of posts, or 'stop'."""
        if value == "stop":
            self.stop()
        else:
            self.answer = value
        self._answered.set()

    def _sleep(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end and not self._stop.is_set():
            time.sleep(0.25)


JOB: ScrapeJob | None = None


def start_scrape(accounts: list[dict], options: dict, remember: bool = True) -> ScrapeJob:
    """remember=False: don't store these options as the Home page's scraping options (batch mode keeps its own)."""
    global JOB
    if JOB and JOB.active:
        raise RuntimeError("A scrape is already running.")
    if LOGIN and LOGIN.active:
        raise RuntimeError("Close the login window first: it uses the same browser profile.")
    samples = [a for a in accounts if key_of(a["platform"], a["username"]) in SAMPLE_KEYS]
    accounts = [a for a in accounts if a not in samples]
    if not accounts:
        raise RuntimeError("Sample data is made up, so there is nothing to scrape.")
    opts = {**DEFAULT_OPTIONS, **options}
    if remember:
        STATE["options"] = opts
        save_state()
    JOB = ScrapeJob(accounts, opts)
    LOG.on_line = JOB.on_log_line
    threading.Thread(target=_run_job, args=(JOB,), daemon=True, name="scrape-job").start()
    return JOB


def _run_job(job: ScrapeJob):
    opts = job.options
    mode = opts.get("mode", "all")
    scraper.LARGE_DOWNLOAD_ASK = job.ask_large  # big profiles are asked about in the window instead
    scraper.STOP_REQUESTED = job.should_stop    # Stop also cuts pauses and retry waits short
    scraper.MAX_COMMENTS_PER_POST = 0 if mode != "all" else max(1, int(opts.get("comments_per_post") or 50))
    scraper.DOWNLOAD_MEDIA = bool(opts.get("save_photos")) and mode != "profile"
    scraper.DOWNLOAD_VIDEOS = scraper.DOWNLOAD_MEDIA and bool(opts.get("save_videos"))
    max_posts = 1 if mode == "profile" else (int(opts.get("max_posts") or 0) or None)

    fmt = str(opts.get("export_fmt") or "0")  # batch export: 1 Excel+CSV, 2 Word, 3 PDF, 0 database only
    folder = opts.get("export_folder") or EXPORT_DIR
    batch = bool(opts.get("batch"))
    progress = scraper._load_batch_progress() if batch else {}
    done = set(progress.get("done", []))
    done_by_fmt = {str(k): set(v) for k, v in (progress.get("done_by_fmt") or {}).items()}
    fmt_done = done_by_fmt.setdefault(fmt, set())

    def persist_progress():
        progress["done"] = sorted(done)
        progress["done_by_fmt"] = {k: sorted(v) for k, v in done_by_fmt.items() if v}
        scraper._save_batch_progress(progress)

    before = database.get_db_stats()
    instagram_stop = None
    consecutive_blocks = 0
    try:
        for i, acc in enumerate(job.accounts):
            from_db_only = False
            if acc["state"] == "skipped":  # processed in an earlier batch and the user chose not to re-collect it
                existing = scraper.find_existing_export(folder, acc["platform"], acc["username"], fmt)
                if fmt not in ("1", "2", "3") or existing:
                    if existing:
                        acc["message"] = f"already in the folder: {os.path.basename(existing)}"
                    continue
                from_db_only = True  # its file is missing from this folder: export the saved copy, no new scraping
            if job.should_stop():
                acc.update(state="skipped", message="stopped")
                continue
            if acc["platform"] == "instagram" and instagram_stop and not from_db_only:
                acc.update(state="skipped", message="Instagram is blocking requests, try again later")
                continue
            job.index, job.current, job.total, job.extra = i, 0, None, ""
            job.account_started = time.time()
            acc["state"] = "running"
            scraped = True
            print(f"\n=========== [{i + 1}/{len(job.accounts)}] @{acc['username']} ({acc['platform']}) ===========")
            bkey = analytics.batch_key(acc["platform"], acc["username"])
            try:
                frames = None
                if batch and fmt in ("1", "2", "3") and (bkey in done or from_db_only):
                    # collected by an earlier batch: export the new format straight from PostgreSQL
                    db_frames = database.fetch_profile_from_db(acc["username"], platform=acc["platform"])
                    if not db_frames[1].empty:
                        db_prof, db_posts, db_comm = db_frames
                        if max_posts:
                            db_posts = db_posts.head(max_posts)
                            if db_comm is not None and not db_comm.empty:
                                db_comm = db_comm[db_comm["shortcode"].isin(set(db_posts["shortcode"]))]
                        frames, scraped = (db_prof, db_posts, db_comm), False
                        print(f"[БД] @{acc['username']}: експорт із PostgreSQL без повторного збору.")
                    elif from_db_only:
                        print(f"[БД] @{acc['username']}: у базі немає даних — збираємо з Instagram заново.")
                if frames is None and opts.get("skip_in_db"):
                    frames = database.fetch_profile_from_db(acc["username"], platform=acc["platform"])
                    if frames[1].empty:
                        frames = None
                    else:
                        scraped = False
                        print(f"[БД] @{acc['username']} уже є в базі — повторний збір пропущено.")
                if frames is None:
                    scraper.CURRENT_SESSION["last_block"] = None
                    frames = scraper.collect_profile(acc["platform"], acc["username"], max_posts,
                                                  progress_cb=job.progress, should_stop=job.should_stop)
                prof, posts, comm = frames
                _remember(acc["platform"], acc["username"], frames)
                block = scraper.CURRENT_SESSION.get("last_block") if scraped and acc["platform"] == "instagram" else None
                acc["posts"] = 0 if posts is None else len(posts)
                acc["comments"] = 0 if comm is None else len(comm)
                if block:
                    acc.update(state="limited", message=block[1])
                elif acc["posts"] == 0 and (prof is None or prof.empty):
                    acc.update(state="error", message="profile not found or not reachable")
                elif acc["posts"] == 0:
                    acc.update(state="empty", message="no posts found, the profile may be private")
                else:
                    acc.update(state="done" if scraped else "db", message="" if scraped else "taken from database")
                if acc["posts"]:
                    set_current(acc["platform"], acc["username"])
                if acc["posts"] and fmt in ("1", "2", "3"):
                    try:
                        for path in _export(prof, posts, comm, fmt, folder):
                            if os.path.exists(path):
                                job.exported.append({"path": path, "size": os.path.getsize(path),
                                                     "username": acc["username"]})
                                add_recent("file", os.path.basename(path), "neutral", "FILE", path)
                    except Exception as e:
                        acc["message"] = f"collected, but export failed: {scraper.short_error(e)}"
                        print(f"[Помилка експорту] @{acc['username']}: {e}")
                if batch and acc["state"] in ("done", "db") and acc["posts"]:
                    if scraped:
                        done.add(bkey)
                    fmt_done.add(bkey)
                    persist_progress()
            except Exception as e:  # keep going with the next account
                acc.update(state="error", message=scraper.short_error(e))
                print(f"[Помилка] @{acc['username']}: {e}")
                block = None
            acc["elapsed"] = round(time.time() - job.account_started, 1)
            STATE["accounts"][key_of(acc["platform"], acc["username"])] = {
                "state": acc["state"], "message": acc["message"], "posts": acc["posts"],
                "comments": acc["comments"], "elapsed": acc["elapsed"],
                "at": datetime.now().isoformat(timespec="seconds"),
            }
            tone, badge = {"done": ("positive", "DONE"), "db": ("positive", "FROM DB"),
                           "limited": ("warning", "RATE LIMIT"), "empty": ("negative", "NO DATA"),
                           "error": ("negative", "ERROR")}.get(acc["state"], ("info", acc["state"].upper()))
            add_recent("scrape", f"@{acc['username']} · scraping", tone, badge)

            if block and not job.alert:
                job.alert = {"id": f"{time.time()}", "kind": block[0], "reply": block[1], "batch": batch,
                             "username": instagram_session()["username"]}
            if acc["platform"] == "instagram" and scraped:
                if not block:
                    consecutive_blocks = 0
                else:
                    consecutive_blocks += 1
                    if block[0] in ("login", "checkpoint") or consecutive_blocks >= scraper.BATCH_MAX_CONSECUTIVE_BLOCKS:
                        instagram_stop = block

            more = any(a["state"] == "queued" for a in job.accounts[i + 1:])
            if more and scraped and not job.should_stop():
                pause = random.randint(15, 30)
                job.status, job.note = "waiting", f"Pause between accounts: {pause} s"
                print(f"[Пауза] Між акаунтами {pause} с...")
                job._sleep(pause)
                if job.status == "waiting":
                    job.status, job.note = "running", ""
    finally:
        scraper.LARGE_DOWNLOAD_ASK = None
        scraper.STOP_REQUESTED = None
        if job.should_stop():  # accounts that never started are dropped, not kept as "skipped"
            job.accounts = [a for a in job.accounts if not (a["state"] == "skipped" and a["message"] == "stopped")]
            job.index = max(0, min(job.index, len(job.accounts) - 1))
        job.finished = time.time()
        job.status = "stopped" if job.should_stop() else "done"
        after = database.get_db_stats()
        STATE["runs"].insert(0, {
            "at": datetime.now().isoformat(timespec="seconds"),
            "elapsed": round(job.finished - job.started, 1),
            "accounts": len(job.accounts),
            "profiles": [a["username"] for a in job.accounts if a["state"] != "skipped"][:20],
            "posts": sum(a["posts"] for a in job.accounts),
            "comments": sum(a["comments"] for a in job.accounts),
            "posts_delta": max(0, after["posts"] - before["posts"]) if after["connected"] else None,
            "comments_delta": max(0, after["comments"] - before["comments"]) if after["connected"] else None,
        })
        del STATE["runs"][20:]
        save_state()


def job_account_state(platform: str, username: str) -> dict | None:
    """The live state of an account in the running job, if it is part of it."""
    if not JOB or not JOB.active:
        return None
    for acc in JOB.accounts:
        if acc["platform"] == platform and acc["username"].lower() == username.lower():
            return acc
    return None


# ---------------------------------------------------------------- profiles directory
def profile_status(platform: str, username: str, stored_posts: int, posts_count: int) -> tuple[str, str]:
    """(tone, label) for the status badge of a profile."""
    if key_of(platform, username) in SAMPLE_KEYS:
        return "info", "SAMPLE"
    live = job_account_state(platform, username)
    if live and live["state"] == "running":
        return "info", f"{JOB.current}/{JOB.total}" if JOB.total else "RUNNING"
    if live and live["state"] == "queued":
        return "info", "QUEUED"
    last = STATE["accounts"].get(key_of(platform, username)) or {}
    if last.get("state") == "limited":
        return "warning", "RATE LIMIT"
    if last.get("state") in ("error", "empty") and not stored_posts:
        return "negative", "NO DATA"
    if posts_count and stored_posts < posts_count:
        return "warning", "UPDATE"
    return "positive", "DONE"


def list_profiles(search: str = "") -> list[dict]:
    online = database.is_postgres_available()
    items = database.list_profiles("all", search) if online else []
    # a sample profile replaces a database row with the same name (old console demos were saved there)
    items = [p for p in items if key_of(p["platform"], p["username"]) not in SAMPLE_KEYS]
    q = (search or "").strip().lower()
    for key, (prof, posts, comm) in list(_memory.items()):
        if online and key not in SAMPLE_KEYS:
            continue  # while the database is online, scraped profiles come from it
        platform, username = key.split(":", 1)
        row = prof.iloc[0].to_dict() if prof is not None and not prof.empty else {}
        name = str(row.get("full_name") or "")
        if q and q not in username and q not in name.lower():
            continue
        last = pd.to_datetime(posts["post_date"], errors="coerce").max() if "post_date" in posts else None
        items.append({"username": str(row.get("username") or username), "platform": platform, "full_name": name,
                      "followers": int(row.get("followers") or 0), "posts_count": int(row.get("posts_count") or 0),
                      "stored_posts": len(posts), "stored_comments": len(comm),
                      "latest_post_date": None if last is None or pd.isna(last) else last.isoformat(),
                      "profile_url": str(row.get("profile_url") or "")})
    rows = []
    for p in items:
        tone, label = profile_status(p["platform"], p["username"], p["stored_posts"], p["posts_count"])
        last = p.get("latest_post_date")
        rows.append({**p, "key": key_of(p["platform"], p["username"]), "status_tone": tone, "status": label,
                     "last_post": _short_date(last)})
    return rows


def _short_date(value) -> str:
    if not value:
        return "—"
    try:
        return pd.to_datetime(value).strftime("%b %d, %Y")
    except Exception:
        return str(value)[:10]


def profile_detail(platform: str, username: str) -> dict | None:
    prof, posts, comm = load_dataset(platform, username)
    if (prof is None or prof.empty) and (posts is None or posts.empty):
        return None
    row = prof.iloc[0].to_dict() if prof is not None and not prof.empty else {}
    recent = []
    if posts is not None and not posts.empty:
        for r in posts.head(3).to_dict("records"):
            caption = scraper.clean_xml_text(r.get("post_caption")) or "(no text)"
            recent.append({"caption": caption.splitlines()[0][:90], "comments": int(r.get("comments_count") or 0),
                           "url": str(r.get("post_url") or "")})
    last = STATE["accounts"].get(key_of(platform, username)) or {}
    stored_posts = 0 if posts is None else len(posts)
    tone, label = profile_status(platform, username, stored_posts, int(row.get("posts_count") or 0))
    return {
        "platform": platform,
        "username": str(row.get("username") or username),
        "full_name": scraper.clean_xml_text(row.get("full_name")),
        "bio": scraper.clean_xml_text(row.get("bio")),
        "followers": int(row.get("followers") or 0),
        "posts_count": int(row.get("posts_count") or 0),
        "stored_posts": stored_posts,
        "comments": 0 if comm is None else len(comm),
        "authors": 0 if comm is None or comm.empty else int(comm["author"].nunique()),
        "profile_url": str(row.get("profile_url") or database._profile_url(platform, username)),
        "recent_posts": recent,
        "last_collected": last.get("at"),
        "run_time": last.get("elapsed"),
        "status_tone": tone, "status": label,
        "sample": key_of(platform, username) in SAMPLE_KEYS,
    }


_analytics_cache: dict[tuple, dict] = {}


def profile_analytics(platform: str, username: str) -> dict:
    """Comments by month, top lemmas and comment languages (cached; lemmatizing can take a few seconds)."""
    _, posts, comm = load_dataset(platform, username)
    cache_key = (platform, username.lower(), 0 if posts is None else len(posts), 0 if comm is None else len(comm))
    if cache_key in _analytics_cache:
        return _analytics_cache[cache_key]
    texts = [] if comm is None or comm.empty else comm["comment_text"].fillna("").astype(str).tolist()
    result = {
        "months": analytics.comments_by_month(posts, comm),
        "lemmas": analytics.top_lemmas(texts),
        "languages": analytics.language_shares(texts),
    }
    _analytics_cache[cache_key] = result
    return result


def delete_profile(platform: str, username: str) -> tuple[bool, str]:
    _memory.pop(key_of(platform, username), None)
    forget_dataset(platform, username)
    STATE["accounts"].pop(key_of(platform, username), None)
    if STATE.get("current") == {"platform": platform, "username": username}:
        STATE["current"] = None
    save_state()
    if key_of(platform, username) in SAMPLE_KEYS:
        SAMPLE_KEYS.discard(key_of(platform, username))
        return True, f"Sample profile @{username} removed."
    if not database.is_postgres_available():
        return True, f"@{username} removed from this session (PostgreSQL is offline)."
    return database.delete_profile(username, platform=platform)


# ---------------------------------------------------------------- export
def _export(prof, posts, comm, fmt: str, folder: str) -> list[str]:
    if fmt == "3":
        try:  # docx2pdf drives Word over COM, which needs initialising in this worker thread
            import pythoncom
            pythoncom.CoInitialize()
        except ImportError:
            pass
    os.makedirs(folder, exist_ok=True)
    return scraper.export_data(prof, posts, comm, fmt=fmt, folder=folder)


def export_report(platform: str, username: str, fmt: str = "2", folder: str | None = None,
                  max_posts: int | None = None) -> list[str]:
    """fmt: '1' Excel + CSV, '2' Word, '3' PDF. Files go to `folder` (default: the exports/ folder).
    max_posts: export only the newest N posts (None or 0 = all saved posts)."""
    prof, posts, comm = load_dataset(platform, username)
    if (prof is None or prof.empty) and (posts is None or posts.empty):
        raise ValueError(f"No data for @{username} yet. Scrape the profile first.")
    if max_posts and posts is not None and len(posts) > max_posts:
        posts = posts.head(max_posts)
        if comm is not None and not comm.empty and "shortcode" in comm.columns:
            comm = comm[comm["shortcode"].isin(set(posts["shortcode"]))]
    files = _export(prof, posts, comm, fmt, folder or reports_dir())
    for path in files:
        add_recent("file", os.path.basename(path), "neutral", "FILE", path)
    return files


# ---------------------------------------------------------------- step 3: giveaway
MAX_FOLLOW_CHECKS = 10  # "Follows account": after this many drawn people who don't follow, give up
def _comments_for_post(platform: str | None, shortcode: str) -> tuple[str | None, list[dict]]:
    platforms = [platform] if platform else list(PLATFORMS)
    if database.is_postgres_available():
        database.init_db()
        from sqlalchemy import text
        with database.get_engine().connect() as conn:
            for plat in platforms:
                table = database._tables(plat)["comments"]
                rows = conn.execute(text(f"SELECT author, comment_text FROM {table} WHERE shortcode = :sc"),
                                    {"sc": shortcode}).mappings().all()
                if rows:
                    return plat, [dict(r) for r in rows]
    for key, (_, _, comm) in _memory.items():
        plat = key.split(":", 1)[0]
        if plat in platforms and comm is not None and not comm.empty:
            sel = comm[comm["shortcode"].astype(str) == shortcode]
            if not sel.empty:
                return plat, sel[["author", "comment_text"]].to_dict("records")
    return platform, []


def giveaway(url: str, required_word: str, min_tags: int, one_per_user: bool, filter_bots,
             exclude: list[str] | None = None, fetch_limit: int = 1000, must_follow: str | None = None,
             count: int = 1, seed: str = "") -> dict:
    """
    filter_bots: True/False or a list of bot checks (keys of giveaway.BOT_CHECKS).
    must_follow: every winner has to follow this account ('' = the post's owner, None = no check).
    count: how many different winners. The same seed and entries always give the same winners.
    """
    platform, shortcode = analytics.parse_post_url(url)
    if not shortcode:
        raise ValueError("Paste a link to a post.")
    if must_follow is not None:
        if platform == "threads":
            raise ValueError("The follow check works for Instagram posts only.")
        if not scraper.CURRENT_SESSION.get("logged_in"):
            raise ValueError("Sign in to Instagram to check who follows the account.")
        must_follow = must_follow.strip().lstrip("@").lower() or post_owner(shortcode)
        if not must_follow:
            raise ValueError("Type the account the winner has to follow.")
    platform, comments = _comments_for_post(platform, shortcode)
    source = "database"
    if not comments and platform in (None, "instagram"):
        if not scraper.CURRENT_SESSION.get("logged_in"):
            raise ValueError("This post's comments aren't saved yet. Sign in to Instagram to load them.")
        loader = scraper.get_instaloader_instance()
        comments = scraper.fetch_comments_by_shortcode(shortcode, loader, max_comments=fetch_limit)
        platform, source = "instagram", "instagram"
        if comments:
            database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(comments))
    if not comments:
        raise ValueError(f"No comments found for post {shortcode}.")
    bots = Counter()
    pool, rejected = giveaway_core.screen_comments(comments, required_word, int(min_tags or 0), one_per_user,
                                                   filter_bots, bot_details=bots)
    seed = (seed or "").strip() or datetime.now().strftime("%Y-%m-%d-%H%M%S")
    # every entered person once, in a random order fixed by the seed; winners are taken from the front
    order = giveaway_core.draw_winners(pool, seed, count=len(pool), exclude=set(exclude or []))
    winners, not_following = [], []
    for entry in order:
        if len(winners) >= max(1, int(count or 1)):
            break
        if must_follow and not follows_account(entry["author"], must_follow):
            not_following.append(entry["author"])  # drawn, but does not follow: take the next one
            if len(not_following) >= MAX_FOLLOW_CHECKS:
                break
            continue
        winners.append(entry)
    if winners:
        add_recent("giveaway", f"Giveaway {shortcode}", "positive", "DONE")
    if filter_bots is True:
        filter_bots = list(giveaway_core.DEFAULT_BOT_CHECKS)
    return {"winner": winners[0] if winners else None, "winners": winners, "entries": len(pool),
            "comments": len(comments), "seed": seed, "shortcode": shortcode, "platform": platform,
            "source": source, "rejected": dict(rejected), "bots": dict(bots), "must_follow": must_follow or "",
            "not_following": not_following, "pool": pool,
            "rules": {"word": required_word, "min_tags": int(min_tags or 0), "one_per_user": bool(one_per_user),
                      "bots": list(filter_bots or [])}}


# ---------------------------------------------------------------- misc
def open_path(path: str):
    if hasattr(os, "startfile"):
        os.startfile(path)  # noqa: S606 - opens a file the app itself created


def compact_number(n: int) -> str:
    n = int(n or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 10_000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return f"{n:,}"


def clock(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# ---------------------------------------------------------------- sign-in (Figma: "Sign in")
def _auth_meta() -> dict:
    return STATE.setdefault("auth", {})


def _record_auth(platform: str, **info):
    meta = _auth_meta()
    meta[platform] = {**meta.get(platform, {}), **info, "verified": datetime.now().isoformat(timespec="seconds")}
    save_state()


def auth_status() -> dict:
    """Instagram session (cookies in instagram_session.json) and Threads login (browser profile). No network."""
    ig = instagram_session()
    meta = _auth_meta()
    th_meta = meta.get("threads", {})
    threads_ok = threads_parser.has_threads_profile() and th_meta.get("logged_in", True)
    instagram = {**meta.get("instagram", {}), **ig}
    if not ig["logged_in"]:
        instagram = {"logged_in": False, "username": ""}
    return {"instagram": instagram, "threads": {**th_meta, "logged_in": threads_ok},
            "any": ig["logged_in"] or threads_ok, "both": ig["logged_in"] and threads_ok}


def connect_instagram(cookies: dict, method: str = "sessionid") -> tuple[str, str]:
    """
    Signs in to Instagram with browser cookies.
    Returns (status, message), status: ok | warning | error. Checks the session with one REST API request.
    """
    session_id = cookies.get("sessionid")
    if not session_id:
        return "error", "No sessionid found. Paste the sessionid value or the whole Cookie header."
    L = scraper.get_instaloader_instance()
    scraper.reset_instagram_auth(L)
    jar = L.context._session.cookies
    jar.set("sessionid", session_id, domain=".instagram.com", path="/")
    ds_user_id = cookies.get("ds_user_id") or ""
    if not ds_user_id:
        candidate = session_id.split("%3A")[0].split(":")[0].strip()
        ds_user_id = candidate if candidate.isdigit() else ""
    if ds_user_id:
        jar.set("ds_user_id", ds_user_id, domain=".instagram.com", path="/")
    jar.set("csrftoken", cookies.get("csrftoken") or "missing", domain=".instagram.com", path="/")
    for name, value in cookies.items():
        if name not in ("sessionid", "ds_user_id", "csrftoken") and value:
            jar.set(name, value, domain=".instagram.com", path="/")

    username, block, detail = scraper.probe_instagram_session(L)
    scraper.CURRENT_SESSION["logged_in"] = True
    if username:
        L.context.username = username
        scraper.CURRENT_SESSION["username"] = username
        scraper.save_cached_session(L, username)
        _record_auth("instagram", method=method, username=username, confirmed=True)
        return "ok", f"Connected to Instagram as @{username}."
    scraper.CURRENT_SESSION["username"] = f"невідомий (id {ds_user_id})" if ds_user_id else "невідомий"
    scraper.save_cached_session(L, None)
    _record_auth("instagram", method=method, username="", confirmed=False)
    reason = {"login": "the session is not valid", "checkpoint": "Instagram asks to confirm the login",
              "rate": "too many requests right now"}.get(block or "", detail or "no answer")
    return "warning", (f"Cookies saved, but Instagram did not confirm the session ({reason}). "
                       "If scraping fails, log in to Instagram in the browser again and paste a new sessionid.")


def load_instagram_session_file(username: str, path: str) -> str:
    """Instaloader session file (session-<username>)."""
    L = scraper.get_instaloader_instance()
    scraper.reset_instagram_auth(L)
    L.load_session_from_file(username, path)
    L.context.username = username
    scraper.CURRENT_SESSION["logged_in"] = True
    scraper.CURRENT_SESSION["username"] = username
    scraper.save_cached_session(L, username)
    _record_auth("instagram", method="file", username=username, confirmed=False)
    return f"Session file loaded for @{username}."


def sign_out_instagram():
    L = scraper.get_instaloader_instance()
    scraper.reset_instagram_auth(L)
    L.context.username = None
    scraper.CURRENT_SESSION["logged_in"] = False
    scraper.CURRENT_SESSION["username"] = None
    try:
        os.remove(scraper.SESSION_CACHE_FILE)
    except FileNotFoundError:
        pass
    _auth_meta().pop("instagram", None)
    save_state()


def sign_out_threads() -> bool:
    if JOB and JOB.active:
        raise RuntimeError("Wait until scraping finishes: it uses the Threads browser profile.")
    ok = threads_parser.logout_threads()
    _auth_meta().pop("threads", None)
    save_state()
    return ok


class BrowserLogin:
    """
    Visible browser window with the Threads browser profile. target 'both': instagram.com login first,
    then threads.com (it offers to continue with the Instagram account); 'threads': threads.com only.
    The person logs in themselves, the app never sees the password. finish() = "I'm signed in".
    """

    def __init__(self, target: str):
        self.target = target
        self.status = "starting"  # starting | waiting | done | error
        self.message = ""
        self.instagram_seen = False
        self.threads_seen = False
        self.result: dict = {}
        self._finish = threading.Event()

    def finish(self):
        self._finish.set()

    @property
    def active(self) -> bool:
        return self.status in ("starting", "waiting")

    def run(self):
        ig_cookies, threads_ok = {}, False
        try:
            sync_playwright = threads_parser._import_playwright()
            with sync_playwright() as pw:
                ctx = threads_parser._launch_context(pw, headless=False)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    first = ("https://www.instagram.com/accounts/login/" if self.target == "both"
                             else "https://www.threads.com/login")
                    page.goto(first, wait_until="domcontentloaded")
                    self.status = "waiting"
                    on_threads = self.target != "both"
                    both_since = None
                    deadline = time.time() + 900
                    while time.time() < deadline and not self._finish.is_set():
                        try:
                            cookies = ctx.cookies()
                        except Exception:
                            break  # window closed
                        self.instagram_seen = any(c.get("name") == "sessionid" and "instagram" in c.get("domain", "")
                                                  for c in cookies)
                        self.threads_seen = threads_parser._is_logged_in(ctx)
                        if self.instagram_seen and not on_threads:
                            on_threads = True
                            page.wait_for_timeout(2500)  # let Instagram finish writing its cookies
                            page.goto("https://www.threads.com/login", wait_until="domcontentloaded")
                        if self.threads_seen and (self.instagram_seen or self.target == "threads"):
                            both_since = both_since or time.time()
                            if time.time() - both_since > 4:  # signed in everywhere: close by itself
                                break
                        try:
                            page.wait_for_timeout(1000)
                        except Exception:
                            break
                    try:
                        ig_cookies = {c["name"]: c["value"] for c in ctx.cookies("https://www.instagram.com")}
                        threads_ok = threads_parser._is_logged_in(ctx)
                    except Exception:
                        threads_ok = self.threads_seen
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
            notes = []
            if self.target == "both":
                if ig_cookies.get("sessionid"):
                    status, msg = connect_instagram(ig_cookies, method="browser")
                    self.result["instagram"] = status
                    notes.append(msg)
                else:
                    self.result["instagram"] = "error"
                    notes.append("Instagram: no login found in the window.")
            self.result["threads"] = "ok" if threads_ok else "error"
            _record_auth("threads", logged_in=threads_ok, via="browser")
            notes.append("Threads: signed in." if threads_ok else
                         "Threads: not signed in.")
            self.message = " ".join(notes)
            self.status = "done"
        except Exception as e:
            self.status, self.message = "error", scraper.short_error(e)


LOGIN: BrowserLogin | None = None


def start_browser_login(target: str = "both") -> BrowserLogin:
    global LOGIN
    if JOB and JOB.active:
        raise RuntimeError("Wait until scraping finishes: the login window uses the same browser profile.")
    if LOGIN and LOGIN.active:
        raise RuntimeError("The login window is already open.")
    LOGIN = BrowserLogin(target)
    threading.Thread(target=LOGIN.run, daemon=True, name="browser-login").start()
    return LOGIN


# ---------------------------------------------------------------- profile picker / batch helpers
_profiles_cache: tuple[float, list] = (0.0, [])


def profile_choices(max_age: float = 60.0) -> list[dict]:
    """Saved profiles for the 'Change profile' dialog (cached: the list query takes a few seconds)."""
    global _profiles_cache
    if time.time() - _profiles_cache[0] > max_age or not _profiles_cache[1]:
        _profiles_cache = (time.time(), list_profiles(""))
    return _profiles_cache[1]


def export_in_folder(acc: dict, fmt: str, folder: str) -> bool:
    """True if this account's report in this format is already saved in the folder."""
    return bool(scraper.find_existing_export(folder, acc["platform"], acc["username"], fmt))


def batch_previously_done(accounts: list[dict], fmt: str) -> set[str]:
    """Keys of accounts that an earlier batch already processed in this export format (batch_progress.json)."""
    progress = scraper._load_batch_progress()
    done = set((progress.get("done_by_fmt") or {}).get(str(fmt), []))
    return {key_of(a["platform"], a["username"]) for a in accounts
            if analytics.batch_key(a["platform"], a["username"]) in done}


# ---------------------------------------------------------------- profile detail (Figma: "Profile Detail")
def profile_full(platform: str, username: str) -> dict | None:
    """Everything the profile page shows: profile, posts (newest first) with their comments."""
    prof, posts, comm = load_dataset(platform, username)
    if (prof is None or prof.empty) and (posts is None or posts.empty):
        return None
    row = prof.iloc[0].to_dict() if prof is not None and not prof.empty else {}
    by_post: dict[str, list] = {}
    if comm is not None and not comm.empty:
        for sc, author, text in zip(comm["shortcode"].astype(str), comm["author"], comm["comment_text"]):
            by_post.setdefault(sc, []).append({"author": str(author or ""), "text": scraper.clean_xml_text(text)})
    post_rows = []
    if posts is not None and not posts.empty:
        df = posts.copy()
        df["_date"] = pd.to_datetime(df["post_date"], errors="coerce") if "post_date" in df else pd.NaT
        df = df.sort_values("_date", ascending=False, na_position="last")
        for r in df.to_dict("records"):
            sc = str(r.get("shortcode") or "")
            post_rows.append({
                "shortcode": sc, "caption": scraper.clean_xml_text(r.get("post_caption")),
                "likes": int(r.get("likes") or 0), "comments_count": int(r.get("comments_count") or 0),
                "url": str(r.get("post_url") or ""),
                "date": "—" if pd.isna(r["_date"]) else r["_date"].strftime("%b %d, %Y"),
                "comments": by_post.get(sc, []),
            })
    name = str(row.get("username") or username)
    media_dir = os.path.join(scraper.MEDIA_DIR, re.sub(r"[^\w.-]", "", name))
    last = STATE["accounts"].get(key_of(platform, username)) or {}
    stored = len(post_rows)
    tone, label = profile_status(platform, username, stored, int(row.get("posts_count") or 0))
    return {
        "platform": platform, "username": name,
        "full_name": scraper.clean_xml_text(row.get("full_name")), "bio": scraper.clean_xml_text(row.get("bio")),
        "followers": int(row.get("followers") or 0), "posts_count": int(row.get("posts_count") or 0),
        "profile_url": str(row.get("profile_url") or database._profile_url(platform, username)),
        "posts": post_rows, "stored_posts": stored, "comments": 0 if comm is None else len(comm),
        "authors": 0 if comm is None or comm.empty else int(comm["author"].nunique()),
        "latest": post_rows[0]["date"] if post_rows else None,
        "has_photos": os.path.isdir(media_dir) and any(os.scandir(media_dir)),
        "last_collected": last.get("at"), "status": label, "status_tone": tone,
        "in_db": database.is_postgres_available() and key_of(platform, username) not in SAMPLE_KEYS,
        "sample": key_of(platform, username) in SAMPLE_KEYS,
    }


def import_comments(platform: str, username: str, filename: str, data: bytes, post_code: str) -> int:
    """Comments from a .csv / .xlsx / .json file. Returns the count."""
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".csv":
        raw = None
        for enc in ("utf-8-sig", "utf-8", "cp1251", "latin1"):
            try:
                raw = pd.read_csv(io.BytesIO(data), encoding=enc)
                break
            except Exception:
                continue
        if raw is None:
            raise ValueError("Could not read the CSV file.")
    elif ext in (".xlsx", ".xls"):
        raw = pd.read_excel(io.BytesIO(data))
    elif ext == ".json":
        raw = pd.read_json(io.BytesIO(data))
    else:
        raise ValueError("Only .csv, .xlsx and .json files are supported.")
    df = analytics.normalize_import_frame(raw, (post_code or "").strip() or "Post_1")
    if df.empty:
        raise ValueError("The file has no comments.")
    for col in df.columns:
        df[col] = df[col].apply(scraper.clean_xml_text)
    ok, msg = database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), df, platform=platform)
    key = key_of(platform, username)
    if key in _memory:
        prof, posts, comm = _memory[key]
        _memory[key] = (prof, posts, pd.concat([comm, df], ignore_index=True).drop_duplicates())
    elif not ok:
        raise ValueError(f"Not saved: {msg}")
    forget_dataset(platform, username)
    add_recent("file", f"Imported {len(df)} comments · @{username}", "positive", "IMPORT")
    return len(df)


# ---------------------------------------------------------------- text analysis (Figma: "Text Analysis")
_text_cache: dict[tuple, dict] = {}


def analysis_scope() -> dict:
    """Accounts the analysis page counts: {'all': bool, 'keys': ['platform:username', ...]}."""
    scope = STATE.get("analysis_scope") or {}
    keys = [k for k in scope.get("keys") or [] if ":" in k]
    if not keys and STATE.get("current"):
        keys = [key_of(STATE["current"]["platform"], STATE["current"]["username"])]
    return {"all": bool(scope.get("all")), "keys": keys}


def set_analysis_scope(all_profiles: bool, keys: list[str]):
    STATE["analysis_scope"] = {"all": bool(all_profiles), "keys": list(keys)}
    save_state()


def _scope_texts(all_profiles: bool, keys: list[str]) -> tuple[list[str], list[str]]:
    """(comments, post captions) of one, several or all accounts."""
    if not all_profiles and len(keys) == 1:  # one account also works without the database
        _, posts, comm = load_dataset(*keys[0].split(":", 1))
        return scraper._analysis_texts(posts, comm, "c"), scraper._analysis_texts(posts, comm, "p")
    if not database.is_postgres_available():
        raise RuntimeError("The database is offline, so only one account can be analysed at a time.")
    profiles = None if all_profiles else [tuple(k.split(":", 1)) for k in keys]
    comments = database.fetch_comments_for_search(profiles)["comment_text"].fillna("").astype(str)
    return [t for t in comments if t.strip()], database.fetch_captions(profiles)


def text_analysis(all_profiles: bool, keys: list[str], source: str = "c", progress: dict | None = None) -> dict:
    """source: 'c' comments, 'p' post captions, 'a' everything. Cached until the data changes."""
    scope = ("*",) if all_profiles else tuple(sorted(k.lower() for k in keys))
    cache_key = (scope, source, DATA_VERSION)
    if cache_key not in _text_cache:
        if progress is not None:
            progress.update(stage="loading", done=0, total=0)
        comments, captions = _scope_texts(all_profiles, keys)
        texts = {"c": comments, "p": captions, "a": comments + captions}
        result = analytics.analyze_texts(texts[source], progress=progress)
        result["sources"] = {s: len(t) for s, t in texts.items()}
        _text_cache[cache_key] = result
    return _text_cache[cache_key]


def save_wordcloud(result: dict, path: str) -> str:
    cloud = dict(result["cloud"])
    if not cloud:
        raise ValueError("No words to draw.")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    out = nlp_engine.generate_wordcloud(cloud, path)
    if not out:
        raise ValueError("Could not draw the word cloud.")
    add_recent("file", os.path.basename(out), "neutral", "FILE", out)
    return os.path.abspath(out)


# ---------------------------------------------------------------- BM25 search (Figma: "BM25 Search")
_bm25_cache: dict[tuple, object] = {}


def bm25_search(platform: str, username: str, query: str, top_k: int = 15) -> dict:
    _, posts, comm = load_dataset(platform, username)
    if comm is None or comm.empty:
        return {"rows": [], "corpus": 0}
    cache_key = (platform, username.lower(), len(comm))
    if cache_key not in _bm25_cache:
        _bm25_cache.clear()  # one index at a time: they can be large
        _bm25_cache[cache_key] = nlp_engine.BM25Search(comm)
    res, similar = _bm25_cache[cache_key].search_with_suggestions(query, top_k=top_k)
    urls = {}
    if posts is not None and not posts.empty and "post_url" in posts:
        urls = dict(zip(posts["shortcode"].astype(str), posts["post_url"].fillna("").astype(str)))
    rows = []
    for r in res.to_dict("records"):
        sc = str(r.get("shortcode") or "")
        rows.append({"score": float(r.get("bm25_score") or 0), "author": str(r.get("author") or ""),
                     "comment": scraper.clean_xml_text(r.get("comment_text")), "shortcode": sc, "url": urls.get(sc, "")})
    return {"rows": rows, "corpus": len(comm), "similar": similar}


def corpus_size(platform: str, username: str) -> int:
    _, _, comm = load_dataset(platform, username)
    return 0 if comm is None else len(comm)


# ---------------------------------------------------------------- BM25 over several / all profiles
SEARCH: dict = {"key": None, "engine": None}
_search_lock = threading.Lock()


def search_scope() -> dict:
    """Profiles the search page searches: {'all': bool, 'keys': ['platform:username', ...]}."""
    scope = STATE.get("search_scope") or {}
    keys = [k for k in scope.get("keys") or [] if ":" in k]
    if not keys and STATE.get("current"):
        keys = [key_of(STATE["current"]["platform"], STATE["current"]["username"])]
    return {"all": bool(scope.get("all")), "keys": keys}


def set_search_scope(all_profiles: bool, keys: list[str]):
    STATE["search_scope"] = {"all": bool(all_profiles), "keys": list(keys)}
    save_state()


def search_comments(all_profiles: bool, keys: list[str], query: str, top_k: int = 15,
                    progress: dict | None = None) -> dict:
    """
    BM25 search over the comments of the chosen profiles (or of every saved profile).
    The prepared index stays in memory until the scope or the saved data changes.
    Returns {'rows': [...], 'corpus': comments searched, 'profiles': number of profiles}.
    """
    if not database.is_postgres_available() or (not all_profiles and len(keys) == 1 and keys[0] in SAMPLE_KEYS):
        if all_profiles or len(keys) != 1:
            raise RuntimeError("The database is offline, so only the open profile can be searched.")
        platform, username = keys[0].split(":", 1)
        res = bm25_search(platform, username, query, top_k)
        for r in res["rows"]:
            r.update(platform=platform, profile=username)
        return {**res, "profiles": 1}
    profiles = None if all_profiles else [tuple(k.split(":", 1)) for k in keys]
    cache_key = (("*",) if all_profiles else tuple(sorted(k.lower() for k in keys)), DATA_VERSION)
    with _search_lock:
        if SEARCH["key"] != cache_key:
            SEARCH["engine"] = None  # free the previous index before building the next one
            SEARCH["engine"] = corpus_search.CorpusSearch(profiles, progress)
            SEARCH["key"] = cache_key
        engine = SEARCH["engine"]
    rows = []
    found, similar = engine.search_with_suggestions(query, top_k=top_k)
    for r in found.to_dict("records"):
        sc, plat, prof = str(r.get("shortcode") or ""), str(r.get("platform")), str(r.get("profile") or "")
        rows.append({"score": float(r.get("bm25_score") or 0), "platform": plat, "profile": prof,
                     "author": str(r.get("author") or ""), "comment": scraper.clean_xml_text(r.get("comment_text")),
                     "shortcode": sc, "url": database._post_url(plat, sc, prof) if sc else ""})
    return {"rows": rows, "corpus": engine.size, "profiles": len(engine.profiles), "similar": similar}


# ---------------------------------------------------------------- settings (Figma: "Settings")
def large_threshold() -> int:
    """Ask before downloading more posts than this from one profile (0 = never ask)."""
    try:
        return max(0, int(STATE.get("large_threshold", scraper.LARGE_DOWNLOAD_THRESHOLD)))
    except (TypeError, ValueError):
        return scraper.LARGE_DOWNLOAD_THRESHOLD


def reports_dir() -> str:
    return STATE.get("export_folder") or EXPORT_DIR


def collection_settings() -> dict:
    o = STATE["options"]
    return {"max_posts": int(o.get("max_posts") or 0), "comments_per_post": int(o.get("comments_per_post") or 50),
            "large_threshold": large_threshold(), "export_folder": reports_dir(),
            "save_photos": bool(o.get("save_photos")), "save_videos": bool(o.get("save_videos")),
            "skip_in_db": bool(o.get("skip_in_db")), "warn_anon": not STATE.get("skip_anon_warning")}


def save_settings(values: dict):
    """Defaults for every new scrape (Home) and batch."""
    shared = {"max_posts": max(0, int(values.get("max_posts") or 0)),
              "comments_per_post": max(1, int(values.get("comments_per_post") or 50)),
              "save_photos": bool(values.get("save_photos")), "save_videos": bool(values.get("save_videos"))}
    folder = (values.get("export_folder") or "").strip()
    STATE["options"] = {**STATE["options"], **shared, "skip_in_db": bool(values.get("skip_in_db"))}
    STATE["batch_options"] = {**(STATE.get("batch_options") or {}), **shared, "export_folder": folder or EXPORT_DIR}
    STATE["large_threshold"] = max(0, int(values.get("large_threshold") or 0))
    STATE["export_folder"] = folder
    STATE["skip_anon_warning"] = not values.get("warn_anon", True)
    save_state()


def reset_settings() -> dict:
    STATE["options"] = {**DEFAULT_OPTIONS, "mode": STATE["options"].get("mode", "all")}
    for key in ("large_threshold", "export_folder", "skip_anon_warning"):
        STATE.pop(key, None)
    if STATE.get("batch_options"):
        STATE["batch_options"]["export_folder"] = EXPORT_DIR
    save_state()
    return collection_settings()


# ---------------------------------------------------------------- Instagram session check, retry after a block
def check_instagram_session() -> dict | None:
    """
    Before a batch: one request to see if Instagram accepts the saved session now.
    None = it does, or there is no session. Otherwise {'block': kind or None, 'reply': Instagram's answer}.
    """
    L = scraper.get_instaloader_instance()
    if not (scraper.CURRENT_SESSION.get("logged_in") or L.context.is_logged_in):
        return None
    username, block, detail = scraper.probe_instagram_session(L)
    return None if username else {"block": block, "reply": detail}


def blocked_accounts(job: ScrapeJob | None = None) -> list[dict]:
    """Instagram accounts of the run that a block stopped, to try again."""
    job = job or JOB
    if not job:
        return []
    return [{"platform": a["platform"], "username": a["username"]} for a in job.accounts
            if a["platform"] == "instagram"
            and (a["state"] == "limited" or a["message"].startswith("Instagram is blocking"))]


def stop_scrape_and_clear_queue() -> bool:
    """Stop button: stops the running scrape at once and forgets the queue, so new accounts and order can be set."""
    STATE["queue"] = []
    save_state()
    if JOB and JOB.active:
        JOB.stop()
        return True
    return False


def add_to_queue(platform: str, username: str) -> bool:
    """Adds an account to the Home page's list (step 1). False if it is there already."""
    queue = STATE.setdefault("queue", [])
    if any(key_of(a["platform"], a["username"]) == key_of(platform, username) for a in queue):
        return False
    queue.append({"platform": platform, "username": username})
    save_state()
    return True


# ---------------------------------------------------------------- giveaway: does the winner follow the account?
_account_ids: dict[str, int] = {}


def post_owner(shortcode: str) -> str:
    """Username of the saved Instagram post's author ('' if the post is not saved)."""
    for key, (_, posts, _) in _memory.items():
        if key.startswith("instagram:") and posts is not None and not posts.empty \
                and shortcode in set(posts["shortcode"].astype(str)):
            return key.split(":", 1)[1]
    if not database.is_postgres_available():
        return ""
    database.init_db()
    from sqlalchemy import text
    with database.get_engine().connect() as conn:
        name = conn.execute(text(f"SELECT username FROM {database._tables('instagram')['posts']} "
                                 "WHERE shortcode = :sc"), {"sc": shortcode}).scalar()
    return str(name or "").lower()


def follows_account(user: str, account: str) -> bool:
    """
    Is @user among @account's followers? Searches the follower list through Instagram's mobile API:
    one request, plus one the first time to look up the account. Raises ValueError if it can't tell.
    """
    L = scraper.get_instaloader_instance()
    user, account = user.strip().lstrip("@").lower(), account.strip().lstrip("@").lower()
    try:
        if account not in _account_ids:
            info = L.context.get_iphone_json(f"api/v1/users/{account}/usernameinfo/", {})
            pk = (info.get("user") or {}).get("pk")
            if not pk:
                raise ValueError(f"Instagram account @{account} not found.")
            _account_ids[account] = pk
        res = L.context.get_iphone_json(f"api/v1/friendships/{_account_ids[account]}/followers/",
                                        {"query": user, "search_surface": "follow_list_page", "count": "20"})
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Could not check who follows @{account}: {scraper.short_error(e)}") from e
    if res.get("status") != "ok":
        raise ValueError(f"Could not check who follows @{account}.")
    return any(str(u.get("username", "")).lower() == user for u in res.get("users") or [])


# ---------------------------------------------------------------- sample data (Figma dialog "Sample data")
def load_sample_data() -> dict:
    """A made-up coffee shop profile, in memory only: try tables, analysis and export without scraping."""
    global _profiles_cache
    prof, posts, comm = scraper.load_demo_data()
    username = str(prof.iloc[0]["username"])
    SAMPLE_KEYS.add(key_of("instagram", username))
    _memory[key_of("instagram", username)] = (prof, posts, comm)
    forget_dataset("instagram", username)
    _profiles_cache = (0.0, [])
    set_current("instagram", username)
    add_recent("file", f"Sample data · @{username}", "info", "DEMO")
    return {"platform": "instagram", "username": username, "posts": len(posts), "comments": len(comm)}


# ---------------------------------------------------------------- database page (Figma: "Database")
TABLE_NOTES = {"profiles": "Username, name, bio, followers", "posts": "Caption, likes, comment count, link",
               "comments": "Author and text of each comment"}


def db_port() -> int | None:
    try:
        from sqlalchemy.engine import make_url
        return make_url(database.DEFAULT_DB_URL).port
    except Exception:
        return None


def database_overview() -> dict:
    ov = overview()
    tables = []
    for plat in PLATFORMS:
        names, counts = database._tables(plat), ov.get(plat) or {}
        for kind in ("profiles", "posts", "comments"):
            tables.append({"name": names[kind], "rows": int(counts.get(kind, 0)), "contains": TABLE_NOTES[kind]})
    where = ("local copy in postgres_local" if db_launcher.db_portable.installed()
             else f"container {db_launcher.CONTAINER}")
    return {**ov, "tables": tables, "size": database.get_db_size() if ov["db"] else None, "where": where,
            "port": db_port(), "runs": STATE["runs"][:8]}


def human_size(n: int | None) -> str:
    if n is None:
        return "—"
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.0f} MB"
    return f"{max(1, round(n / 1024))} KB"


# ---------------------------------------------------------------- mention graph (Figma: "Mention Graph")
_mention_cache: dict[tuple, dict] = {}


def mention_graph(platform: str, username: str) -> dict:
    """Who @mentions whom in the profile's comments (osint.build_mention_graph) as plain lists for the page."""
    cache_key = (key_of(platform, username), DATA_VERSION)
    if cache_key in _mention_cache:
        return _mention_cache[cache_key]
    _, _, comm = load_dataset(platform, username)
    G = osint.build_mention_graph(comm, owner=username)
    edges = sorted(((a, b, int(d["weight"])) for a, b, d in G.edges(data=True)), key=lambda e: (-e[2], e[0], e[1]))
    pairs = defaultdict(Counter)  # how often two accounts are linked, both directions together
    for a, b, w in edges:
        pairs[a][b] += w
        pairs[b][a] += w
    nodes = {n: {"mentioned": int(G.in_degree(n, weight="weight")), "mentions": int(G.out_degree(n, weight="weight")),
                 "partner": pairs[n].most_common(1)[0][0] if pairs[n] else ""} for n in G}
    result = {"owner": username.lower(), "comments": 0 if comm is None else len(comm), "nodes": nodes,
              "edges": edges, "counts": {k: sum(1 for e in edges if e[2] >= k) for k in (1, 2, 5)},
              "groups": [], "mutual": []}
    if edges:
        summary = osint.mention_summary(G)
        result["groups"] = summary["communities"]  # accounts that mostly tag each other, 3+ people
        result["mutual"] = summary["mutual"]  # pairs who tag each other both ways
    _mention_cache.clear()  # one profile at a time: big profiles have many links
    _mention_cache[cache_key] = result
    return result


def mention_view(graph: dict, min_weight: int = 1, max_nodes: int = 120) -> dict:
    """Links seen at least min_weight times between the max_nodes most linked accounts, so the graph stays readable."""
    edges = [e for e in graph["edges"] if e[2] >= min_weight]
    linked: Counter = Counter()
    for a, b, w in edges:
        linked[a] += w
        linked[b] += w
    keep = {n for n, _ in sorted(linked.items(), key=lambda x: (-x[1], x[0]))[:max_nodes]}
    edges = [e for e in edges if e[0] in keep and e[1] in keep]
    nodes = sorted({n for e in edges for n in e[:2]}, key=lambda n: (-linked[n], n))
    return {"nodes": nodes, "edges": edges, "accounts": len(linked)}


def save_png(data_url: str, path: str) -> str:
    """Saves a chart picture from the page (a data: URL) as a PNG file."""
    head, _, data = data_url.partition(",")
    if not head.startswith("data:image/png"):
        raise ValueError("The chart did not return a picture.")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(base64.b64decode(data))
    add_recent("file", os.path.basename(path), "neutral", "FILE", path)
    return os.path.abspath(path)


# ---------------------------------------------------------------- audience page: suspicious accounts, overlap, dossier
_audience_cache: dict[tuple, dict] = {}
_topics_cache: dict[tuple, list] = {}
TOPIC_POSTS = 40  # newest posts shown in "Post topics"


def _records(df: pd.DataFrame) -> list[dict]:
    return [] if df is None or df.empty else df.to_dict("records")


def audience(platform: str, username: str) -> dict:
    """Suspicious accounts, loyal commenters and posts with the same commenters (osint.py) for one profile."""
    cache_key = (key_of(platform, username), DATA_VERSION)
    if cache_key in _audience_cache:
        return _audience_cache[cache_key]
    _, posts, comm = load_dataset(platform, username)
    owner = username.lower()
    sus = osint.suspicious_accounts(comm, owner=owner)
    loyal = osint.loyal_commenters(comm, owner=owner)
    if not loyal.empty:
        loyal = loyal[loyal["posts"] >= 2]
    result = {"comments": 0 if comm is None else len(comm),
              "tag_farms": sus["tag_farms"], "copy_paste": sus["copy_paste"], "digit_names": sus["digit_names"],
              "loyal": _records(loyal), "overlap": _records(osint.audience_overlap(comm, posts, owner))}
    _audience_cache.clear()  # one profile at a time
    _audience_cache[cache_key] = result
    return result


def post_topics(platform: str, username: str, max_posts: int = TOPIC_POSTS) -> list[dict]:
    """Key words of the newest posts (TF-IDF over caption + comments): what each post was about."""
    cache_key = (key_of(platform, username), DATA_VERSION, max_posts)
    if cache_key in _topics_cache:
        return _topics_cache[cache_key]
    _, posts, comm = load_dataset(platform, username)
    docs = osint.post_documents(posts, comm, max_posts=max_posts)
    keys = osint.key_lemmas_by_post(docs)
    info = {}
    if posts is not None and not posts.empty:
        dates = pd.to_datetime(posts["post_date"], errors="coerce") if "post_date" in posts else [pd.NaT] * len(posts)
        for sc, cap, d in zip(posts["shortcode"].astype(str), posts["post_caption"], dates):
            info[sc] = (d, " ".join(str(cap or "").split()))
    rows = []
    for sc, lemmas in keys.items():
        d, caption = info.get(sc, (pd.NaT, ""))
        rows.append({"shortcode": sc, "date": None if pd.isna(d) else d, "caption": caption,
                     "lemmas": [w for w, _ in lemmas]})
    rows.sort(key=lambda r: (r["date"] is not None, r["date"].value if r["date"] is not None else 0), reverse=True)
    rows = rows[:max_posts]
    _topics_cache.clear()
    _topics_cache[cache_key] = rows
    return rows


def dossier(platform: str, username: str, author: str) -> dict | None:
    """Everything about one commenter in this profile, plus the other saved profiles they comment on."""
    author = author.strip().lstrip("@").lower()
    if not author:
        return None
    _, posts, comm = load_dataset(platform, username)
    d = osint.user_dossier(author, posts, comm)
    elsewhere = []
    if database.is_postgres_available():
        other = database.find_author_comments(author)
        if not other.empty:
            other = other[~((other["platform"] == platform) & (other["profile"].astype(str).str.lower() == username.lower()))]
            per = other.groupby(["platform", "profile"]).size().sort_values(ascending=False)
            elsewhere = [(plat, prof, int(n)) for (plat, prof), n in per.items()]
    if d is None and not elsewhere:
        return None
    d = d or {"username": author, "comments": 0, "posts": [], "posts_total": 0, "rank": None, "commenters": 0,
              "mentions_made": [], "mentioned_by": [], "lemmas": [], "samples": [], "flags": []}
    d["elsewhere"] = elsewhere
    copied = next((int(m.group()) for f in d["flags"] for m in [re.match(r"\d+", f)] if m and not f.startswith("5+")), 0)
    d["flags"] = ((["5+ digits in the username"] if re.search(r"\d{5,}", author) else [])
                  + ([f"{copied} comments copied by 3+ accounts"] if copied else []))
    return d


def save_giveaway(result: dict, folder: str | None = None) -> str:
    """Rules, winners and every entry of a giveaway as an Excel file (3 sheets)."""
    r = result
    rules = {
        "Post": r["shortcode"], "Required word": r["rules"]["word"] or "—",
        "Friend tags, at least": r["rules"]["min_tags"],
        "1 entry per user": "yes" if r["rules"]["one_per_user"] else "no",
        "Bot filter": ", ".join(r["rules"]["bots"]) or "no",
        "Must follow": f"@{r['must_follow']}" if r["must_follow"] else "—",
        "Comments": r["comments"], "Entries": r["entries"], "Seed": r["seed"],
        "Drawn at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    folder = folder or reports_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"giveaway_{r['shortcode']}_{datetime.now():%Y-%m-%d_%H-%M-%S}.xlsx")
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for sheet, df in giveaway_core.result_tables(r["pool"], r["winners"], rules).items():
            scraper._sanitize_df_for_excel(df).to_excel(writer, sheet_name=sheet, index=False)
        scraper.keep_text_in_excel(writer.book)
    add_recent("file", os.path.basename(path), "neutral", "FILE", path)
    return os.path.abspath(path)
