"""
Service layer between the NiceGUI screens and the existing console modules
(main.py, database.py, threads_parser.py, nlp_engine.py).

The desktop app has a single window, so the state here is module-level on purpose.
Everything that touches the network or the database is blocking: call it through
`await run.io_bound(...)` from the UI, never directly in an event handler.
"""
import io
import json
import os
import random
import re
import sys
import threading
import time
from collections import deque
from datetime import datetime

import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import database  # noqa: E402
import db_launcher  # noqa: E402
import main  # noqa: E402  (reconfigures stdout to UTF-8, so import before the log capture below)
import nlp_engine  # noqa: E402
import threads_parser  # noqa: E402

from gui import analytics  # noqa: E402

STATE_FILE = os.path.join(BASE_DIR, "gui_state.json")
EXPORT_DIR = os.path.join(BASE_DIR, "exports")
PLATFORMS = ("instagram", "threads")


# ---------------------------------------------------------------- log capture
class LogBuffer:
    """Keeps the last lines printed by the parser. Lines overwritten with '\\r' (console progress bars) are dropped."""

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


_dataset_cache: dict[str, tuple[float, tuple]] = {}


def _remember(platform: str, username: str, frames: tuple):
    prof, posts, comm = frames
    if (prof is not None and not prof.empty) or (posts is not None and not posts.empty):
        _memory[key_of(platform, username)] = frames
    forget_dataset(platform, username)


def forget_dataset(platform: str, username: str):
    _dataset_cache.pop(key_of(platform, username), None)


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
    if database.is_postgres_available():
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
        ok, msg = database.save_to_postgres(prof, posts, comm, platform=key.split(":", 1)[0])
        if not ok:
            failed += 1
            print(f"[БД] {key}: {msg}")
    _dataset_cache.clear()
    return failed


# ---------------------------------------------------------------- overview / status
def instagram_session() -> dict:
    main.get_instaloader_instance()  # loads instagram_session.json once (no network)
    name = main.CURRENT_SESSION.get("username") or ""
    known = bool(name) and not name.startswith("невідомий")
    return {"logged_in": bool(main.CURRENT_SESSION.get("logged_in")), "username": name if known else ""}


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
    prev = runs[1] if len(runs) > 1 else None
    return {
        "db": stats["connected"],
        "profiles": stats["profiles"], "posts": stats["posts"], "comments": stats["comments"],
        "instagram": stats.get("instagram", {}), "threads": stats.get("threads", {}),
        "last_run": last, "prev_run": prev,
        "ig": instagram_session(),
        "threads_login": threads_parser.has_threads_profile(),
    }


# ---------------------------------------------------------------- step 1: usernames
def parse_accounts(raw: str, default_platform: str) -> list[dict]:
    """Splits the text from step 1 into unique (platform, username) entries."""
    accounts, seen = [], set()
    for token in main.split_account_tokens(raw):
        platform, username = main.parse_profile_input(token)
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
        self._pause = threading.Event()
        self._stop = threading.Event()

    # called by main.collect_profile / threads_parser for every processed post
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
    main.AUTO_CONFIRM_LARGE = True  # never ask questions in the console
    main.MAX_COMMENTS_PER_POST = 0 if mode != "all" else max(1, int(opts.get("comments_per_post") or 50))
    main.DOWNLOAD_MEDIA = bool(opts.get("save_photos")) and mode != "profile"
    main.DOWNLOAD_VIDEOS = main.DOWNLOAD_MEDIA and bool(opts.get("save_videos"))
    max_posts = 1 if mode == "profile" else (int(opts.get("max_posts") or 0) or None)

    fmt = str(opts.get("export_fmt") or "0")  # batch export: 1 Excel+CSV, 2 Word, 3 PDF, 0 database only
    folder = opts.get("export_folder") or EXPORT_DIR
    batch = bool(opts.get("batch"))
    progress = main._load_batch_progress() if batch else {}
    done = set(progress.get("done", []))
    done_by_fmt = {str(k): set(v) for k, v in (progress.get("done_by_fmt") or {}).items()}
    fmt_done = done_by_fmt.setdefault(fmt, set())

    def persist_progress():
        progress["done"] = sorted(done)
        progress["done_by_fmt"] = {k: sorted(v) for k, v in done_by_fmt.items() if v}
        main._save_batch_progress(progress)

    before = database.get_db_stats()
    instagram_stop = None
    consecutive_blocks = 0
    try:
        for i, acc in enumerate(job.accounts):
            if acc["state"] == "skipped":  # processed in an earlier batch and the user chose to skip it
                continue
            if job.should_stop():
                acc.update(state="skipped", message="stopped")
                continue
            if acc["platform"] == "instagram" and instagram_stop:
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
                if batch and fmt in ("1", "2", "3") and bkey in done:
                    # collected by an earlier batch: export the new format straight from PostgreSQL, like the console
                    db_frames = database.fetch_profile_from_db(acc["username"], platform=acc["platform"])
                    if not db_frames[1].empty:
                        db_prof, db_posts, db_comm = db_frames
                        if max_posts:
                            db_posts = db_posts.head(max_posts)
                            if db_comm is not None and not db_comm.empty:
                                db_comm = db_comm[db_comm["shortcode"].isin(set(db_posts["shortcode"]))]
                        frames, scraped = (db_prof, db_posts, db_comm), False
                        print(f"[БД] @{acc['username']}: експорт із PostgreSQL без повторного збору.")
                if frames is None and opts.get("skip_in_db"):
                    frames = database.fetch_profile_from_db(acc["username"], platform=acc["platform"])
                    if frames[1].empty:
                        frames = None
                    else:
                        scraped = False
                        print(f"[БД] @{acc['username']} уже є в базі — повторний збір пропущено.")
                if frames is None:
                    main.CURRENT_SESSION["last_block"] = None
                    frames = main.collect_profile(acc["platform"], acc["username"], max_posts,
                                                  progress_cb=job.progress, should_stop=job.should_stop)
                prof, posts, comm = frames
                _remember(acc["platform"], acc["username"], frames)
                block = main.CURRENT_SESSION.get("last_block") if scraped and acc["platform"] == "instagram" else None
                acc["posts"] = 0 if posts is None else len(posts)
                acc["comments"] = 0 if comm is None else len(comm)
                if block:
                    acc.update(state="limited", message=block[1])
                elif acc["posts"] == 0 and (prof is None or prof.empty):
                    acc.update(state="error", message="profile not found or not reachable")
                elif acc["posts"] == 0:
                    acc.update(state="empty", message="no posts collected (private or empty profile?)")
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
                        acc["message"] = f"collected, but export failed: {main.short_error(e)}"
                        print(f"[Помилка експорту] @{acc['username']}: {e}")
                if batch and acc["state"] in ("done", "db") and acc["posts"]:
                    if scraped:
                        done.add(bkey)
                    fmt_done.add(bkey)
                    persist_progress()
            except Exception as e:  # keep going with the next account
                acc.update(state="error", message=main.short_error(e))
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

            if acc["platform"] == "instagram" and scraped:
                if not block:
                    consecutive_blocks = 0
                else:
                    consecutive_blocks += 1
                    if block[0] in ("login", "checkpoint") or consecutive_blocks >= main.BATCH_MAX_CONSECUTIVE_BLOCKS:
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
        main.AUTO_CONFIRM_LARGE = False
        job.finished = time.time()
        job.status = "stopped" if job.should_stop() else "done"
        after = database.get_db_stats()
        STATE["runs"].insert(0, {
            "at": datetime.now().isoformat(timespec="seconds"),
            "elapsed": round(job.finished - job.started, 1),
            "accounts": len(job.accounts),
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
    if database.is_postgres_available():
        items = database.list_profiles("all", search)
    else:
        items = []
        q = (search or "").strip().lower()
        for key, (prof, posts, comm) in _memory.items():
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
            caption = main.clean_xml_text(r.get("post_caption")) or "(no text)"
            recent.append({"caption": caption.splitlines()[0][:90], "comments": int(r.get("comments_count") or 0),
                           "url": str(r.get("post_url") or "")})
    last = STATE["accounts"].get(key_of(platform, username)) or {}
    stored_posts = 0 if posts is None else len(posts)
    tone, label = profile_status(platform, username, stored_posts, int(row.get("posts_count") or 0))
    return {
        "platform": platform,
        "username": str(row.get("username") or username),
        "full_name": main.clean_xml_text(row.get("full_name")),
        "bio": main.clean_xml_text(row.get("bio")),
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
    return main.export_data(prof, posts, comm, fmt=fmt, folder=folder)


def export_report(platform: str, username: str, fmt: str = "2", folder: str | None = None) -> list[str]:
    """fmt: '1' Excel + CSV, '2' Word, '3' PDF. Files go to `folder` (default: the exports/ folder)."""
    prof, posts, comm = load_dataset(platform, username)
    if (prof is None or prof.empty) and (posts is None or posts.empty):
        raise ValueError(f"No data for @{username} yet. Scrape the profile first.")
    files = _export(prof, posts, comm, fmt, folder or EXPORT_DIR)
    for path in files:
        add_recent("file", os.path.basename(path), "neutral", "FILE", path)
    return files


# ---------------------------------------------------------------- step 3: giveaway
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


def giveaway(url: str, required_word: str, min_tags: int, one_per_user: bool, filter_bots: bool,
             exclude: list[str] | None = None, fetch_limit: int = 1000) -> dict:
    platform, shortcode = analytics.parse_post_url(url)
    if not shortcode:
        raise ValueError("Paste a link to a post (instagram.com/p/… or threads.com/@user/post/…).")
    platform, comments = _comments_for_post(platform, shortcode)
    source = "database"
    if not comments and platform in (None, "instagram"):
        if not main.CURRENT_SESSION.get("logged_in"):
            raise ValueError("The post's comments are not in the database, and Instagram needs a session "
                             "to fetch them (log in with sessionid in the console app first).")
        loader = main.get_instaloader_instance()
        comments = main.fetch_comments_by_shortcode(shortcode, loader, max_comments=fetch_limit)
        platform, source = "instagram", "instagram"
        if comments:
            database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(comments))
    if not comments:
        raise ValueError(f"No comments found for post {shortcode}.")
    pool = analytics.giveaway_pool(comments, required_word, int(min_tags or 0), one_per_user, filter_bots)
    seed = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    winner = analytics.draw_winner(pool, seed, set(exclude or []))
    if winner:
        add_recent("giveaway", f"Giveaway {shortcode}", "positive", "DONE")
    return {"winner": winner, "entries": len(pool), "comments": len(comments), "seed": seed,
            "shortcode": shortcode, "platform": platform, "source": source}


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
    Signs in to Instagram with browser cookies (the console's menu 2, without prompts).
    Returns (status, message), status: ok | warning | error. Checks the session with one REST API request.
    """
    session_id = cookies.get("sessionid")
    if not session_id:
        return "error", "No sessionid found. Paste the sessionid value or the whole Cookie header."
    L = main.get_instaloader_instance()
    main.reset_instagram_auth(L)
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

    username, block, detail = main.probe_instagram_session(L)
    main.CURRENT_SESSION["logged_in"] = True
    if username:
        L.context.username = username
        main.CURRENT_SESSION["username"] = username
        main.save_cached_session(L, username)
        _record_auth("instagram", method=method, username=username, confirmed=True)
        return "ok", f"Connected to Instagram as @{username}."
    main.CURRENT_SESSION["username"] = f"невідомий (id {ds_user_id})" if ds_user_id else "невідомий"
    main.save_cached_session(L, None)
    _record_auth("instagram", method=method, username="", confirmed=False)
    reason = {"login": "the session is not valid", "checkpoint": "Instagram asks to confirm the login",
              "rate": "too many requests right now"}.get(block or "", detail or "no answer")
    return "warning", (f"Cookies saved, but Instagram did not confirm the session ({reason}). "
                       "If scraping fails, log in to Instagram in the browser again and paste a new sessionid.")


def load_instagram_session_file(username: str, path: str) -> str:
    """Instaloader session file (session-<username>), like the console's 'load session file'."""
    L = main.get_instaloader_instance()
    main.reset_instagram_auth(L)
    L.load_session_from_file(username, path)
    L.context.username = username
    main.CURRENT_SESSION["logged_in"] = True
    main.CURRENT_SESSION["username"] = username
    main.save_cached_session(L, username)
    _record_auth("instagram", method="file", username=username, confirmed=False)
    return f"Session file loaded for @{username}."


def sign_out_instagram():
    L = main.get_instaloader_instance()
    main.reset_instagram_auth(L)
    L.context.username = None
    main.CURRENT_SESSION["logged_in"] = False
    main.CURRENT_SESSION["username"] = None
    try:
        os.remove(main.SESSION_CACHE_FILE)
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
                         "Threads: not signed in. If Threads showed \"Continue as …\", click it next time.")
            self.message = " ".join(notes)
            self.status = "done"
        except Exception as e:
            self.status, self.message = "error", main.short_error(e)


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


def batch_previously_done(accounts: list[dict], fmt: str) -> set[str]:
    """Keys of accounts that an earlier batch already processed in this export format (batch_progress.json)."""
    progress = main._load_batch_progress()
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
            by_post.setdefault(sc, []).append({"author": str(author or ""), "text": main.clean_xml_text(text)})
    post_rows = []
    if posts is not None and not posts.empty:
        df = posts.copy()
        df["_date"] = pd.to_datetime(df["post_date"], errors="coerce") if "post_date" in df else pd.NaT
        df = df.sort_values("_date", ascending=False, na_position="last")
        for r in df.to_dict("records"):
            sc = str(r.get("shortcode") or "")
            post_rows.append({
                "shortcode": sc, "caption": main.clean_xml_text(r.get("post_caption")),
                "likes": int(r.get("likes") or 0), "comments_count": int(r.get("comments_count") or 0),
                "url": str(r.get("post_url") or ""),
                "date": "—" if pd.isna(r["_date"]) else r["_date"].strftime("%b %d, %Y"),
                "comments": by_post.get(sc, []),
            })
    name = str(row.get("username") or username)
    media_dir = os.path.join(main.MEDIA_DIR, re.sub(r"[^\w.-]", "", name))
    last = STATE["accounts"].get(key_of(platform, username)) or {}
    stored = len(post_rows)
    tone, label = profile_status(platform, username, stored, int(row.get("posts_count") or 0))
    return {
        "platform": platform, "username": name,
        "full_name": main.clean_xml_text(row.get("full_name")), "bio": main.clean_xml_text(row.get("bio")),
        "followers": int(row.get("followers") or 0), "posts_count": int(row.get("posts_count") or 0),
        "profile_url": str(row.get("profile_url") or database._profile_url(platform, username)),
        "posts": post_rows, "stored_posts": stored, "comments": 0 if comm is None else len(comm),
        "authors": 0 if comm is None or comm.empty else int(comm["author"].nunique()),
        "latest": post_rows[0]["date"] if post_rows else None,
        "has_photos": os.path.isdir(media_dir) and any(os.scandir(media_dir)),
        "last_collected": last.get("at"), "status": label, "status_tone": tone,
        "in_db": database.is_postgres_available(),
    }


def import_comments(platform: str, username: str, filename: str, data: bytes, post_code: str) -> int:
    """Comments from a .csv / .xlsx / .json file (the console's menu 7, without prompts). Returns the count."""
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
            raise ValueError("Could not read the CSV file (unknown encoding).")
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
        df[col] = df[col].apply(main.clean_xml_text)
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


def text_analysis(platform: str, username: str, source: str = "c") -> dict:
    """source: 'c' comments, 'p' post captions, 'a' everything. Cached until the data changes."""
    _, posts, comm = load_dataset(platform, username)
    sizes = (0 if posts is None else len(posts), 0 if comm is None else len(comm))
    cache_key = (platform, username.lower(), source, sizes)
    if cache_key not in _text_cache:
        result = analytics.analyze_texts(main._analysis_texts(posts, comm, source))
        result["sources"] = {s: len(main._analysis_texts(posts, comm, s)) for s in ("c", "p", "a")}
        _text_cache[cache_key] = result
    return _text_cache[cache_key]


def save_wordcloud(platform: str, username: str, source: str, path: str) -> str:
    cloud = dict(text_analysis(platform, username, source)["cloud"])
    if not cloud:
        raise ValueError("No words to draw.")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    out = nlp_engine.generate_wordcloud(cloud, path)
    if not out:
        raise ValueError("Could not draw the word cloud (is the wordcloud package installed?).")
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
    res = _bm25_cache[cache_key].search(query, top_k=top_k)
    urls = {}
    if posts is not None and not posts.empty and "post_url" in posts:
        urls = dict(zip(posts["shortcode"].astype(str), posts["post_url"].fillna("").astype(str)))
    rows = []
    for r in res.to_dict("records"):
        sc = str(r.get("shortcode") or "")
        rows.append({"score": float(r.get("bm25_score") or 0), "author": str(r.get("author") or ""),
                     "comment": main.clean_xml_text(r.get("comment_text")), "shortcode": sc, "url": urls.get(sc, "")})
    return {"rows": rows, "corpus": len(comm)}


def corpus_size(platform: str, username: str) -> int:
    _, _, comm = load_dataset(platform, username)
    return 0 if comm is None else len(comm)
