
import os
import re
import sys
import time
import random
from datetime import datetime

import pandas as pd

import database

PLATFORM = "threads"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# У цій теці браузер зберігає вхід у Threads (cookies) — не публікуйте її (вона в .gitignore)
BROWSER_PROFILE_DIR = os.path.join(BASE_DIR, "threads_browser_profile")
# Порядок пошуку браузера: Edge (є в Windows), Chrome, а потім власний Chromium від Playwright
BROWSER_CHANNELS = ("msedge", "chrome", None)

SCROLL_PAUSE = (0.9, 1.7)        # випадкова пауза між прокрутками, с
PROFILE_STAGNATION = 4           # скільки прокруток поспіль без нових постів = кінець стрічки
REPLIES_STAGNATION = 2
MAX_SCROLL_ROUNDS = 600
POST_PAUSE = (0.8, 1.6)          # пауза між відкриттям сторінок постів
REPLY_TABS = 3                   # скільки постів із відповідями відкривати одночасно (1 = по черзі)
LONG_PAUSE_EVERY = 40            # довга пауза кожні N відкритих постів
LONG_PAUSE = (10, 20)

_INSTALL_HINT = (
    "Не вдалося запустити браузер. Потрібен Microsoft Edge або Google Chrome і бібліотека Playwright:\n"
    "    pip install playwright"
)


# ---------------------------------------------------------------- допоміжні функції

def _clean(val) -> str:
    """Прибирає службові символи, які ламають Word/Excel."""
    if val is None:
        return ""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(val)).strip()


def _fmt_duration(seconds: float) -> str:
    """Форматує тривалість у читабельний вигляд (наприклад, '1 хв 5 с')."""
    secs = max(0, int(round(seconds)))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} год {m:02d} хв {s:02d} с"
    if m:
        return f"{m} хв {s} с"
    return f"{s} с"


def parse_threads_username(text: str) -> str:
    """Нікнейм із посилання threads.net/threads.com (для посилання на пост — автор поста) або з рядка вводу."""
    text = (text or "").strip().replace("\\", "/")
    m = re.search(r"threads\.(?:net|com)/@([A-Za-z0-9_.]+)", text)
    if m:
        return m.group(1)
    if re.search(r"threads\.(?:net|com)", text):
        return ""
    clean = text.lstrip("@").split("/")[0].split("?")[0].strip()
    return clean if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", clean) else ""


def _post_text(post: dict) -> str:
    cap = post.get("caption")
    return _clean(cap.get("text", "") if isinstance(cap, dict) else "")


def _app_info(post: dict) -> dict:
    info = post.get("text_post_app_info")
    return info if isinstance(info, dict) else {}


def _reply_count(post: dict) -> int:
    try:
        return int(_app_info(post).get("direct_reply_count") or 0)
    except (TypeError, ValueError):
        return 0


def _username_of(post: dict) -> str:
    user = post.get("user")
    return str(user.get("username") or "") if isinstance(user, dict) else ""


# ---------------------------------------------------------------- розбір JSON сторінки

class _Collector:
    """Збирає профілі та пости з будь-якого JSON, що приходить зі сторінки."""

    def __init__(self):
        self.users: dict[str, dict] = {}
        self.posts: dict[str, dict] = {}
        self._seen: set[int] = set()

    @staticmethod
    def _json_docs(text: str):
        import json
        text = (text or "").strip()
        if text.startswith("for (;;);"):
            text = text[len("for (;;);"):]
        try:
            yield json.loads(text)
            return
        except ValueError:
            pass
        for line in text.splitlines():  # відповідь може складатися з кількох JSON-рядків
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue

    def feed_text(self, text: str):
        """Приймає тіло відповіді /graphql або вміст одного <script>."""
        if not text or ("taken_at" not in text and "follower_count" not in text):
            return
        h = hash(text)
        if h in self._seen:
            return
        self._seen.add(h)
        for doc in self._json_docs(text):
            self._walk(doc)

    def feed_html(self, html: str):
        """Дані, вбудовані в саму сторінку (<script type="application/json" data-sjs>)."""
        for blob in re.findall(r'<script type="application/json"[^>]*data-sjs[^>]*>(.*?)</script>', html or "", re.S):
            self.feed_text(blob)

    def _walk(self, node):
        if isinstance(node, dict):
            if "taken_at" in node and "caption" in node and isinstance(node.get("user"), dict) \
                    and isinstance(node.get("code"), str) and node["code"]:
                old = self.posts.get(node["code"])
                if old is None or self._score(node) >= self._score(old):
                    self.posts[node["code"]] = node
            elif "follower_count" in node and isinstance(node.get("username"), str):
                self.users[node["username"].lower()] = node
            for v in node.values():
                if isinstance(v, (dict, list)):
                    self._walk(v)
        elif isinstance(node, list):
            for v in node:
                if isinstance(v, (dict, list)):
                    self._walk(v)

    @staticmethod
    def _score(post: dict) -> int:
        """Той самий пост може траплятися в урізаному вигляді — залишаємо повніший."""
        return sum(1 for v in post.values() if v is not None)

    def own_posts(self, username: str) -> list[dict]:
        """Пости самого автора (без чужих відповідей та рекомендацій), від найновіших."""
        u = username.lower()
        out = []
        for p in self.posts.values():
            if _username_of(p).lower() != u:
                continue
            info = _app_info(p)
            reply_to = info.get("reply_to_author")
            reply_to_name = str(reply_to.get("username") or "").lower() if isinstance(reply_to, dict) else ""
            if info.get("is_reply") and reply_to_name and reply_to_name != u:
                continue  # власна відповідь комусь іншому — це не пост профілю
            out.append(p)
        out.sort(key=lambda p: p.get("taken_at") or 0, reverse=True)
        return out

    def replies_to(self, post_code: str) -> list[dict]:
        """
        Прямі відповіді на пост. На сторінці поста Threads також віддає рекомендовані пости та відповіді
        в чужих гілках — відкидаємо їх за автором і id батьківського поста.
        """
        parent = self.posts.get(post_code)
        parent_pk = str((parent or {}).get("pk") or str((parent or {}).get("id") or "").split("_")[0] or "")
        parent_author = _username_of(parent).lower() if parent else ""
        out = []
        for p in self.posts.values():
            info = _app_info(p)
            if p.get("code") == post_code or not info.get("is_reply"):
                continue
            to_pk = str(info.get("reply_to_post_id") or p.get("reply_to_post_id") or "")
            if parent_pk and to_pk and to_pk != parent_pk:
                continue  # відповідь у чужій гілці
            reply_to = info.get("reply_to_author")
            to_name = str(reply_to.get("username") or "").lower() if isinstance(reply_to, dict) else ""
            if parent_author and to_name and to_name != parent_author:
                continue
            out.append(p)
        out.sort(key=lambda p: p.get("taken_at") or 0)
        return out


# ---------------------------------------------------------------- браузер

def _block_heavy(route):
    """Картинки, відео та шрифти не потрібні для збору тексту — не завантажуємо їх (сторінки відкриваються швидше)."""
    if route.request.resource_type in ("image", "media", "font"):
        return route.abort()
    return route.continue_()


def _launch_context(pw, headless: bool = True, light: bool = False):
    """Запускає браузер із постійним профілем (вхід у Threads зберігається між запусками)."""
    last_err = None
    for channel in BROWSER_CHANNELS:
        profile = os.path.join(BROWSER_PROFILE_DIR, channel or "chromium")
        os.makedirs(profile, exist_ok=True)
        kwargs = dict(user_data_dir=profile, headless=headless, locale="en-US",
                      # без банера "керується автоматизованим ПЗ" і без navigator.webdriver=true,
                      # інакше Instagram/Threads віддають зламану або порожню сторінку входу
                      ignore_default_args=["--enable-automation"],
                      args=["--disable-blink-features=AutomationControlled"])
        if headless:
            kwargs["viewport"] = {"width": 1280, "height": 1800}   # високе вікно — довша стрічка при зборі
        else:
            # видиме вікно входу: природний розмір вікна, а не фіксований 1280x1800
            kwargs["no_viewport"] = True
            kwargs["args"].append("--start-maximized")
        if channel:
            kwargs["channel"] = channel
        try:
            ctx = pw.chromium.launch_persistent_context(**kwargs)
            if last_err is not None:
                print(f"[Увага] Основний браузер недоступний (можливо, вже запущена інша копія програми з тим самим входом): "
                      f"використано '{channel or 'chromium'}' — вхід у Threads там може бути відсутній.")
            if light:
                ctx.route("**/*", _block_heavy)
            return ctx
        except Exception as e:  # цього браузера немає або профіль зайнятий — пробуємо наступний
            last_err = e
    raise RuntimeError(f"{_INSTALL_HINT}\n(деталі: {last_err})")


def _is_logged_in(ctx) -> bool:
    try:
        return any(c.get("name") == "sessionid" and "threads" in c.get("domain", "") for c in ctx.cookies())
    except Exception:
        return False


def _import_playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ImportError:
        raise RuntimeError(_INSTALL_HINT)


def is_threads_logged_in() -> bool:
    """Чи збережено вхід у Threads (перевірка без показу вікна)."""
    sync_playwright = _import_playwright()
    with sync_playwright() as pw:
        ctx = _launch_context(pw, headless=True)
        try:
            return _is_logged_in(ctx)
        finally:
            ctx.close()


def has_threads_profile() -> bool:
    """Швидка перевірка наявності файлів браузерного профілю Threads без запуску браузера."""
    if not os.path.isdir(BROWSER_PROFILE_DIR):
        return False
    for _, _, files in os.walk(BROWSER_PROFILE_DIR):
        if any(f.lower().startswith("cookies") or f.lower() == "local state" for f in files):
            return True
    return False


def logout_threads() -> bool:
    """Очищає збережений браузерний профіль Threads."""
    import shutil
    if not os.path.exists(BROWSER_PROFILE_DIR):
        return True
    try:
        shutil.rmtree(BROWSER_PROFILE_DIR, ignore_errors=False)
        return True
    except Exception:
        return False


def _enter_pressed() -> bool:
    """Чи натиснув користувач Enter (без блокування). Працює у Windows; в інших ОС — завжди False."""
    try:
        import msvcrt
        while msvcrt.kbhit():
            if msvcrt.getwch() in ("\r", "\n"):
                return True
    except ImportError:
        pass
    return False


def login_threads_via_browser(timeout_s: int = 300) -> bool:
    """
    Відкриває вікно браузера на сторінці входу Threads. Користувач входить сам (програма
    не бачить і не зберігає пароль). Вхід визначається автоматично; Enter — завершити раніше.
    Сесія лишається в браузерному профілі.
    """
    try:
        sync_playwright = _import_playwright()
        print("\n--- ВХІД У THREADS ---")
        print("Зараз відкриється вікно браузера. Увійдіть через Instagram або логін/пароль.")
        print("ВАЖЛИВО: якщо Threads показує кнопку з вашим акаунтом (\"Continue as ...\" / \"Продовжити як ...\"),")
        print("натисніть її — без цього вхід у Threads не завершується. Дочекайтеся стрічки.")
        print(f"Програма сама помітить вхід (чекаю до {timeout_s // 60} хв). Можна натиснути Enter, щоб завершити раніше.")
        logged = False
        with sync_playwright() as pw:
            ctx = _launch_context(pw, headless=False)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto("https://www.threads.com/login", wait_until="domcontentloaded")
                deadline = time.time() + timeout_s
                while time.time() < deadline:
                    if _is_logged_in(ctx):
                        page.wait_for_timeout(3000)  # даємо сторінці дописати всі cookies
                        break
                    if _enter_pressed():
                        break
                    try:
                        page.wait_for_timeout(1000)
                    except Exception:
                        break  # вікно закрито вручну
                logged = _is_logged_in(ctx)
            except Exception as e:
                print(f"[Увага] Під час входу сталася помилка: {e}")
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except RuntimeError as e:
        print(f"[Помилка] {e}")
        return False
    if logged:
        print("[OK] Вхід у Threads збережено. Тепер можна збирати всі пости та відповіді.")
    else:
        print("[Увага] Не бачу збереженого входу. Якщо була кнопка \"Continue as ...\" — натисніть її і дочекайтеся стрічки.")
    return logged


def _goto(page, url: str, attempts: int = 3, settle_ms: int = 2500):
    last = None
    for i in range(attempts):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(settle_ms)
            return
        except Exception as e:
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"Не вдалося відкрити {url}: {last}")


def _scroll_until(page, col: _Collector, count_fn, want: int | None, stagnation: int, should_stop=None):
    """Прокручує сторінку, поки не назбирано want елементів або поки нові дані не припинять приходити."""
    stale = 0
    prev = count_fn()
    for _ in range(MAX_SCROLL_ROUNDS):
        if should_stop and should_stop():
            return
        if want is not None and prev >= want:
            return
        page.mouse.wheel(0, 5000)
        page.wait_for_timeout(int(random.uniform(*SCROLL_PAUSE) * 1000))
        col.feed_html(page.content())  # на випадок, якщо частина даних прийшла прямо в сторінку
        cur = count_fn()
        stale = 0 if cur > prev else stale + 1
        prev = cur
        if stale >= stagnation:
            return


def _response_feeder(col: "_Collector"):
    """Обробник відповідей однієї вкладки: JSON з /graphql іде в збирач саме цієї вкладки."""
    def on_response(resp):
        try:
            if "graphql" in resp.url:
                col.feed_text(resp.text())
        except Exception:
            pass  # відповідь без тіла (редирект, скасований запит) — пропускаємо
    return on_response


def _load_reply_pages(ctx, rows: list[dict], max_comments: int, should_stop=None) -> list[dict]:
    """
    Відкриває пости з rows одночасно у окремих вкладках: завантаження й прокрутка йдуть паралельно
    (одна спільна пауза на всі вкладки за раунд). Повертає [{"row", "col", "err"}] у тому ж порядку.
    """
    jobs = []
    try:
        for row in rows:
            if should_stop and should_stop():
                break
            col = _Collector()
            job = {"row": row, "col": col, "err": None, "page": None}
            jobs.append(job)
            try:
                page = ctx.new_page()
                job["page"] = page
                page.on("response", _response_feeder(col))
                page.goto(row["post_url"], wait_until="commit", timeout=45000)  # не чекаємо кінця завантаження
            except Exception as e:
                job["err"] = e

        # 1) дочитуємо завантаження кожної вкладки
        for job in jobs:
            if job["err"] is not None or (should_stop and should_stop()):
                continue
            row, page, col = job["row"], job["page"], job["col"]
            sc = row["shortcode"]
            try:
                page.wait_for_load_state("domcontentloaded", timeout=45000)
                page.wait_for_timeout(700)
                col.feed_html(page.content())
                if not col.replies_to(sc):  # сторінка іноді завантажується без відповідей — одна повторна спроба
                    page.reload(wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(1500)
                    col.feed_html(page.content())
            except Exception as e:
                job["err"] = e

        # 2) спільна прокрутка: усі вкладки, яким ще бракує відповідей, прокручуються в одному раунді
        for job in jobs:
            job["want"] = min(max_comments, job["row"]["comments_count"])
            job["prev"] = len(job["col"].replies_to(job["row"]["shortcode"])) if job["err"] is None else 0
            job["stale"] = 0
        for _ in range(MAX_SCROLL_ROUNDS):
            if should_stop and should_stop():
                break
            need = [j for j in jobs if j["err"] is None and j["prev"] < j["want"] and j["stale"] < REPLIES_STAGNATION]
            if not need:
                break
            alive = []
            for j in need:
                try:
                    j["page"].mouse.wheel(0, 5000)
                    alive.append(j)
                except Exception as e:
                    j["err"] = e
            if not alive:
                break
            try:
                alive[0]["page"].wait_for_timeout(int(random.uniform(*SCROLL_PAUSE) * 1000))
            except Exception:
                time.sleep(random.uniform(*SCROLL_PAUSE))
            for j in alive:
                if j["err"] is not None:
                    continue
                try:
                    j["col"].feed_html(j["page"].content())
                except Exception as e:
                    j["err"] = e
                    continue
                cur = len(j["col"].replies_to(j["row"]["shortcode"]))
                j["stale"] = 0 if cur > j["prev"] else j["stale"] + 1
                j["prev"] = cur
    finally:
        for job in jobs:
            try:
                if job["page"] is not None:
                    job["page"].close()
            except Exception:
                pass
    return jobs


# ---------------------------------------------------------------- основний збір

def _post_row(p: dict, username: str) -> dict:
    code = p["code"]
    taken = p.get("taken_at")
    try:
        post_date = datetime.fromtimestamp(int(taken)) if taken else None
    except (TypeError, ValueError, OSError):
        post_date = None
    return {
        "username": username,
        "shortcode": code,
        "post_caption": _post_text(p),
        "likes": int(p.get("like_count") or 0),
        "comments_count": _reply_count(p),
        "post_url": f"https://www.threads.com/@{username}/post/{code}",
        "post_date": post_date,
    }


def _profile_row(username: str, user: dict | None, fallback_post: dict | None, posts_count: int) -> dict:
    user = user or {}
    post_user = (fallback_post or {}).get("user") or {}
    return {
        "username": username,
        "full_name": _clean(user.get("full_name") or post_user.get("full_name") or ""),
        "bio": _clean(user.get("biography") or ""),
        "followers": int(user.get("follower_count") or 0),
        "posts_count": posts_count,
        "profile_url": f"https://www.threads.com/@{username}",
    }


def get_or_sync_threads_profile(username: str, max_posts: int | None = None, max_comments: int = 50,
                                progress=None, should_stop=None):
    """
    Синхронізація профілю Threads з PostgreSQL (так само, як для Instagram):
    нові пости додаються, змінені оновлюються, відповіді збираються лише для нових постів
    або коли кількість відповідей змінилася. Якщо Threads недоступний — використовуються збережені дані.
    progress(current, total, prefix, extra) — необов'язкова функція для шкали прогресу.
    Повертає (df_профіль, df_пости, df_коментарі).
    """
    t_start = time.time()
    username = parse_threads_username(username)
    if not username:
        print("[Помилка] Не вдалося визначити нікнейм. Введіть нікнейм або посилання на профіль Threads (не на пост).")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    def show(cur, total, extra=""):
        if progress:
            progress(cur, total, "Threads", extra)

    print(f"\n[Перевірка] Перевіряємо наявність даних для @{username} (Threads) у базі PostgreSQL...")
    db_online = database.is_postgres_available()
    if db_online:
        db_prof, db_posts, db_comm = database.fetch_profile_from_db(username, platform=PLATFORM)
    else:
        db_prof, db_posts, db_comm = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        print("[БД] УВАГА: PostgreSQL не запущено (порт 5433 недоступний) — дані Threads НЕ читаються і НЕ зберігаються в базу (працюємо лише в пам'яті).")

    existing = {}
    if not db_posts.empty:
        for _, row in db_posts.iterrows():
            sc = str(row.get("shortcode", "")).strip()
            if sc:
                existing[sc] = {
                    "likes": int(row.get("likes", 0) or 0),
                    "comments_count": int(row.get("comments_count", 0) or 0),
                    "post_caption": str(row.get("post_caption", "") or "").strip(),
                }
    stored_comments = {}
    if not db_comm.empty:
        stored_comments = db_comm.groupby(db_comm["shortcode"].astype(str)).size().to_dict()

    if existing:
        print(f"[БД] У базі знайдено {len(existing)} збережених постів. Підключаємося до Threads для оновлень...")
    elif db_online:
        print("[БД] Профіль у базі відсутній. Починаємо первинне завантаження з Threads...")

    prof_rows: list[dict] = []
    post_rows: list[dict] = []
    comm_rows: list[dict] = []
    saved = {"posts": 0, "comms": 0, "prof": 0}
    db_down = False
    scrape_ok = False
    stats = {"new": 0, "updated": 0, "same": 0, "checked": 0}

    def flush():
        """Зберігає ще не збережене. Після невдачі більше не пробує (кожна спроба чекає тайм-аут)."""
        nonlocal db_down
        new_p, new_c = post_rows[saved["posts"]:], comm_rows[saved["comms"]:]
        new_prof = len(prof_rows) > saved["prof"]  # профіль оновлюємо завжди (підписники, біо)
        if db_down or not (new_p or new_c or new_prof):
            return
        ok, msg = database.save_to_postgres(pd.DataFrame(prof_rows), pd.DataFrame(new_p), pd.DataFrame(new_c),
                                            platform=PLATFORM)
        if ok:
            saved["posts"], saved["comms"], saved["prof"] = len(post_rows), len(comm_rows), len(prof_rows)
        else:
            db_down = True
            print(f"\n[БД] Увага: не вдалося зберегти в PostgreSQL ({msg}). Дані лишаються в пам'яті.")

    try:
        sync_playwright = _import_playwright()
        with sync_playwright() as pw:
            ctx = _launch_context(pw, headless=True, light=True)
            try:
                logged_in = _is_logged_in(ctx)
                page = ctx.new_page()
                holder = {"col": _Collector()}

                def on_response(resp):
                    try:
                        if "graphql" in resp.url:
                            holder["col"].feed_text(resp.text())
                    except Exception:
                        pass  # відповідь без тіла (редирект, скасований запит) — пропускаємо

                ctx.on("response", on_response)

                # --- 1. Профіль і стрічка постів
                col = holder["col"]
                _goto(page, f"https://www.threads.com/@{username}")
                col.feed_html(page.content())
                want = (max_posts + 3) if max_posts else None  # +3: закріплені пости стоять поза порядком
                _scroll_until(page, col, lambda: len(col.own_posts(username)), want, PROFILE_STAGNATION, should_stop=should_stop)

                own = col.own_posts(username)
                user = col.users.get(username.lower())
                if not own and not user:
                    raise RuntimeError("профіль не знайдено, він приватний або Threads змінив формат сторінки")
                if user and user.get("text_post_app_is_private") and not own:
                    raise RuntimeError("профіль приватний — стрічку бачать лише підписники")
                if max_posts:
                    own = own[:max_posts]
                real_name = (user or {}).get("username") or (_username_of(own[0]) if own else username)
                if not logged_in and len(own) <= 12:
                    print(f"[Підказка] Без входу Threads показує лише кілька останніх постів (знайдено {len(own)}). "
                          f"Для повного збору виконайте вхід у Threads через меню (вікно браузера).")

                known = set(existing) | {p["code"] for p in own}
                prof_rows.append(_profile_row(real_name, user, own[0] if own else None, len(known)))

                # --- 2. Порівняння з базою та збереження постів
                to_fetch = []
                for p in own:
                    row = _post_row(p, real_name)
                    sc = row["shortcode"]
                    old = existing.get(sc)
                    stats["checked"] += 1
                    if old is None:
                        stats["new"] += 1
                        post_rows.append(row)
                    elif (old["likes"] != row["likes"] or old["comments_count"] != row["comments_count"]
                          or old["post_caption"] != row["post_caption"]):
                        stats["updated"] += 1
                        post_rows.append(row)
                    else:
                        stats["same"] += 1
                    # Відповіді потрібні для нових постів, при зміні кількості відповідей або якщо їх ще не збирали
                    if row["comments_count"] > 0 and (
                            old is None or old["comments_count"] != row["comments_count"]
                            or stored_comments.get(sc, 0) == 0):
                        to_fetch.append(row)
                flush()
                show(len(own), len(own), f"нових {stats['new']}, оновл. {stats['updated']}")
                sys.stdout.write("\n")

                # --- 3. Відповіді під постами (кілька вкладок одночасно)
                ctx.remove_listener("response", on_response)  # далі кожна вкладка має власний збирач
                try:
                    page.close()
                except Exception:
                    pass
                opened = 0
                done = 0
                for start in range(0, len(to_fetch), REPLY_TABS):
                    if should_stop and should_stop():
                        print("\n[Зупинка] Збір Threads зупинено користувачем. Зібране збережено.")
                        break
                    chunk = to_fetch[start:start + REPLY_TABS]
                    opened_before = opened
                    for job in _load_reply_pages(ctx, chunk, max_comments, should_stop=should_stop):
                        row, pcol, err = job["row"], job["col"], job["err"]
                        sc = row["shortcode"]
                        done += 1
                        show(done, len(to_fetch), f"{sc} · {row['comments_count']} відп.")
                        if err is not None:
                            sys.stdout.write("\n")
                            print(f"[Увага] Відповіді для [{sc}] пропущено: {err}")
                            continue
                        seen = set()
                        got = 0
                        for r in pcol.replies_to(sc):
                            text = _post_text(r)
                            author = _username_of(r) or "unknown"
                            if not text or (author, text) in seen:
                                continue
                            seen.add((author, text))
                            comm_rows.append({"shortcode": sc, "author": author, "comment_text": text})
                            got += 1
                            if got >= max_comments:
                                break
                        opened += 1
                    flush()
                    if should_stop and should_stop():
                        break
                    time.sleep(random.uniform(*POST_PAUSE))
                    if opened > opened_before and opened // LONG_PAUSE_EVERY > opened_before // LONG_PAUSE_EVERY:
                        pause = random.randint(*LONG_PAUSE)
                        sys.stdout.write("\n")
                        print(f"[Пауза] Оброблено {opened} постів. Відпочиваємо {pause} с, щоб не навантажувати Threads...")
                        time.sleep(pause)
                if to_fetch:
                    sys.stdout.write("\n")
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
        scrape_ok = True
    except KeyboardInterrupt:
        flush()
        raise
    except Exception as e:
        scrape_ok = False
        sys.stdout.write("\n")
        print(f"[Увага] Не вдалося отримати дані з Threads: {e}")
    finally:
        flush()

    if scrape_ok:
        print(f"\n[Синхронізація] Результат перевірки Threads для @{username}:")
        print(f"  • Перевірено публікацій: {stats['checked']}")
        if stats["new"]:
            print(f"  • Нових публікацій додано: {stats['new']}")
        if stats["updated"]:
            print(f"  • Оновлено (змінилися лайки/відповіді/текст): {stats['updated']}")
        if stats["same"]:
            print(f"  • Без змін: {stats['same']}")
        if comm_rows:
            print(f"  • Отримано відповідей: {len(comm_rows)}")
        print(f"  • Витрачено часу: {_fmt_duration(time.time() - t_start)}")

    # --- Підсумкові таблиці: з бази (актуальні), а якщо бази немає — з пам'яті
    fin_prof, fin_posts, fin_comm = database.fetch_profile_from_db(username, platform=PLATFORM)
    if not fin_posts.empty:
        if max_posts is not None:
            fin_posts = fin_posts.head(max_posts)
            valid = set(fin_posts["shortcode"])
            fin_comm = fin_comm[fin_comm["shortcode"].isin(valid)] if not fin_comm.empty else pd.DataFrame()
        print(f"[Готово] Завантажено {len(fin_posts)} постів Threads з бази даних PostgreSQL.")
        return fin_prof, fin_posts, fin_comm

    mem_prof = pd.concat([db_prof, pd.DataFrame(prof_rows)], ignore_index=True)
    if not mem_prof.empty and "username" in mem_prof.columns:
        mem_prof = mem_prof.drop_duplicates("username", keep="last")
    mem_posts = pd.concat([db_posts, pd.DataFrame(post_rows)], ignore_index=True)
    mem_comm = pd.concat([db_comm, pd.DataFrame(comm_rows)], ignore_index=True)
    if not mem_posts.empty and "shortcode" in mem_posts.columns:
        mem_posts = mem_posts.drop_duplicates("shortcode", keep="last")
        if "post_date" in mem_posts.columns:
            mem_posts = mem_posts.sort_values("post_date", ascending=False, na_position="last")
        if max_posts is not None:
            mem_posts = mem_posts.head(max_posts)
    if not mem_comm.empty and {"shortcode", "author", "comment_text"}.issubset(mem_comm.columns):
        mem_comm = mem_comm.drop_duplicates(["shortcode", "author", "comment_text"], keep="first")
    return mem_prof, mem_posts, mem_comm
