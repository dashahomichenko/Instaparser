import os
import sys
import re
import json
import time
import random
from datetime import datetime, timedelta
import pandas as pd
import instaloader
from docx import Document
from docx.shared import Pt, RGBColor

# Забезпечуємо коректне відображення українських літер у консолі Windows
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from core import database, threads_parser
from core.paths import APP_DIR

# Кешування сесії Instagram на диску для автоматичного входу без повторного введення
ROOT_DIR = APP_DIR  # папка проєкту (або папка з .exe)
SESSION_CACHE_FILE = os.path.join(ROOT_DIR, "instagram_session.json")

# Глобальний стан сесії
CURRENT_SESSION = {
    "logged_in": False,
    "auth_attempted": False,
    "comments_blocked": False,
    "username": None,
    "loader": None,
    # (категорія, текст відповіді Instagram) останнього блокування під час збору Instagram, або None
    "last_block": None
}


# Скільки постів вважається "забагато" для одного запуску (потім питаємо підтвердження)
LARGE_DOWNLOAD_THRESHOLD = 1000
# Довга пауза кожні N оброблених постів, щоб Instagram не обривав з'єднання
BATCH_PAUSE_EVERY = 200
BATCH_PAUSE_SECONDS = (12, 25)
# Після скількох акаунтів поспіль, заблокованих лімітом Instagram, пакет припиняє збір з Instagram
BATCH_MAX_CONSECUTIVE_BLOCKS = 2

# Скільки коментарів максимум збирати під одним постом (менше = швидше)
MAX_COMMENTS_PER_POST = 50
# Завантаження медіа: аватар і фото постів (прев'ю для відео) та, опційно, повні відео
DOWNLOAD_MEDIA = False
DOWNLOAD_VIDEOS = False
MEDIA_DIR = os.path.join(ROOT_DIR, "media")
MEDIA_MAX_SIDE = 640  # довша сторона зображення після стиснення, px
# У пакетному режимі не ставимо запитань про "забагато постів"
LARGE_DOWNLOAD_ASK = None  # застосунок підставляє свою функцію (requested, available) -> max_posts і питає у вікні
STOP_REQUESTED = None  # застосунок підставляє функцію () -> bool: кнопка «Stop» перериває паузи й повтори


def stop_requested() -> bool:
    return bool(STOP_REQUESTED and STOP_REQUESTED())


def wait(seconds: float):
    """Пауза, яку кнопка «Stop» перериває одразу, а не після її завершення."""
    end = time.time() + seconds
    while time.time() < end and not stop_requested():
        time.sleep(min(0.25, max(0.0, end - time.time())))


def _media_folder(username: str) -> str:
    folder = os.path.join(MEDIA_DIR, re.sub(r"[^\w.-]", "", username or "unknown"))
    os.makedirs(folder, exist_ok=True)
    return folder


def media_path(username: str, name: str, ext: str = "jpg") -> str:
    """Шлях до файлу медіа за угодою про імена: media/<username>/<name>.<ext> (без змін у БД)."""
    return os.path.join(MEDIA_DIR, re.sub(r"[^\w.-]", "", username or "unknown"), f"{name}.{ext}")


def download_image(url: str | None, dest: str) -> bool:
    """Завантажує зображення, стискає до MEDIA_MAX_SIDE й зберігає як JPEG. Пропускає, якщо файл уже є."""
    if not url:
        return False
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return True
    try:
        import requests
        from io import BytesIO
        r = requests.get(url, timeout=20)
        if r.status_code != 200 or not r.content:
            return False
        try:
            from PIL import Image
            img = Image.open(BytesIO(r.content)).convert("RGB")
            img.thumbnail((MEDIA_MAX_SIDE, MEDIA_MAX_SIDE))
            img.save(dest, "JPEG", quality=82)
        except Exception:
            with open(dest, "wb") as f:
                f.write(r.content)
        return True
    except Exception:
        return False


def download_file(url: str | None, dest: str) -> bool:
    """Завантажує великий файл (відео) потоково."""
    if not url:
        return False
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return True
    try:
        import requests
        with requests.get(url, timeout=30, stream=True) as r:
            if r.status_code != 200:
                return False
            with open(dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 16):
                    f.write(chunk)
        return True
    except Exception:
        try:
            os.remove(dest)
        except OSError:
            pass
        return False


def _best_image_url(node: dict) -> str | None:
    cands = ((node.get("image_versions2") or {}).get("candidates")) or []
    return cands[0].get("url") if cands else None


def save_post_media(username: str, sc: str, item: dict):
    """Зберігає фото поста (для каруселі — перший кадр; для відео — обкладинку) і, за потреби, відео."""
    folder = _media_folder(username)
    node = item
    if item.get("carousel_media"):
        node = item["carousel_media"][0]
    download_image(_best_image_url(node), os.path.join(folder, f"{sc}.jpg"))
    if DOWNLOAD_VIDEOS:
        vids = node.get("video_versions") or []
        if vids:
            download_file(vids[0].get("url"), os.path.join(folder, f"{sc}.mp4"))


def save_avatar(username: str, u_data: dict):
    url = ((u_data.get("hd_profile_pic_url_info") or {}).get("url")) or u_data.get("profile_pic_url")
    download_image(url, os.path.join(_media_folder(username), "avatar.jpg"))


def confirm_large_download(requested: int | None, available: int) -> int | None:
    """
    Якщо постів завелика кількість — застосунок питає у вікні (LARGE_DOWNLOAD_ASK).
    Повертає (можливо нове) max_posts; None = усі.
    """
    if LARGE_DOWNLOAD_ASK:
        return LARGE_DOWNLOAD_ASK(requested, available)
    return requested


def classify_instagram_error(err) -> str | None:
    """
    Визначає, чи помилка означає, що Instagram відмовляє цій сесії:
    'checkpoint' — треба підтвердити вхід у застосунку/браузері;
    'rate_limit' — тимчасове блокування за кількістю запитів (допомагає лише очікування);
    'login' — сесія (sessionid) більше не дійсна;
    None — інша помилка (мережа, профіль не знайдено тощо).
    """
    low = str(err).lower()
    if "checkpoint_required" in low or "challenge_required" in low:
        return "checkpoint"
    # Instagram часто відповідає 401 "Please wait a few minutes" разом із "require_login": true,
    # тому ліміт перевіряємо раніше за ознаки недійсної сесії
    if any(k in low for k in ("wait a few minutes", "too many requests", "feedback_required")):
        return "rate_limit"
    if "login_required" in low or "require_login" in low:
        return "login"
    if "401 unauthorized" in low or "403 forbidden" in low:
        return "rate_limit"
    return None


def short_error(err, limit: int = 220) -> str:
    """Стискає текст помилки в один рядок, щоб показати користувачу справжню відповідь Instagram."""
    text = re.sub(r"\s+", " ", str(err)).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def print_instagram_block(category: str, detail: str):
    """Пояснює, чому Instagram відмовив, і що з цим робити."""
    name = CURRENT_SESSION.get("username") or ""
    if CURRENT_SESSION.get("logged_in"):
        # Сесія з кукі без підтвердженого нікнейму зберігається як "невідомий ..." — не показуємо це як @нікнейм
        who = f"акаунта @{name}" if name and not name.startswith("невідомий") else "вашого акаунта"
    else:
        who = "вашої IP-адреси"
    if category == "checkpoint":
        print(f"\nInstagram просить підтвердити вхід для {who}. Підтвердіть у браузері й спробуйте ще раз.")
    elif category == "login":
        print(f"\nСесія {who} більше не працює. Введіть новий sessionid через пункт «Вхід в Instagram».")
    else:
        print(f"\nInstagram тимчасово блокує запити з {who}. Спробуйте через кілька годин.")
    print(f"  Відповідь Instagram: {detail}")


def iphone_json_with_retry(L, path: str, params: dict, attempts: int = 6):
    """Запит до мобільного API з повторами та зростаючою паузою при тайм-аутах / тимчасових помилках."""
    for i in range(attempts):
        try:
            return L.context.get_iphone_json(path, params)
        except Exception as e:
            # Недійсна сесія чи checkpoint не минають від очікування — одразу передаємо помилку далі
            if i == attempts - 1 or classify_instagram_error(e) in ("login", "checkpoint") or stop_requested():
                raise
            pause = min(30 * (2 ** i), 600)
            sys.stdout.write("\n")
            print(f"Помилка запиту ({type(e).__name__}). Повтор {i + 1}/{attempts - 1} через {pause} с...")
            wait(pause)
            if stop_requested():
                raise


AUTH_COOKIE_NAMES = ("sessionid", "ds_user_id", "csrftoken", "rur", "shbid", "shbts")


def reset_instagram_auth(L: instaloader.Instaloader):
    """
    Прибирає залишки попередньої сесії перед входом з новим sessionid або файлом сесії:
    старі кукі (крім ідентифікаторів пристрою) і токен мобільного API. Instaloader запам'ятовує
    токен з відповідей Instagram (ig-set-authorization) і надсилає його замість кукі,
    тож без скидання новий sessionid у вже запущеній програмі просто ігнорувався б.
    """
    jar = L.context._session.cookies
    # Не пов'язані з входом кукі (ідентифікатори пристрою тощо) лишаємо, але лише в одному екземплярі:
    # анонімна сесія Instaloader створює порожні кукі без домену, які дублювали б нові
    keep = {c.name: c.value for c in jar if c.value and c.name not in AUTH_COOKIE_NAMES}
    jar.clear()
    for k, v in keep.items():
        jar.set(k, v, domain=".instagram.com", path="/")
    L.context.iphone_headers = instaloader.instaloadercontext.default_iphone_headers()


def load_cached_session(L: instaloader.Instaloader) -> bool:
    """Автоматично підключає збережену сесію cookies при запуску програми."""
    if not os.path.exists(SESSION_CACHE_FILE):
        return False
    try:
        with open(SESSION_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        cookies = data.get("cookies", {})
        reset_instagram_auth(L)
        for k, v in cookies.items():
            # Лише з доменом .instagram.com: кука без домену лишилася б поруч із новою після
            # повторного входу, і Instagram отримував би старий і новий sessionid одночасно
            L.context._session.cookies.set(k, v, domain=".instagram.com", path="/")
        username = data.get("username")
        if username:
            L.context.username = username
            CURRENT_SESSION["logged_in"] = True
            CURRENT_SESSION["username"] = username
            print(f"Знайдено збережену сесію Instagram для @{username}. Підключено!")
            return True
        elif "sessionid" in cookies:
            CURRENT_SESSION["logged_in"] = True
            CURRENT_SESSION["username"] = "невідомий"
            print("Знайдено збережені кукі sessionid. Автоматично підключено!")
            return True
    except Exception:
        pass
    return False


def save_cached_session(L: instaloader.Instaloader, username: str | None = ""):
    """Зберігає сесію у локальний JSON-файл. username="" — взяти поточний, None — не зберігати нікнейм."""
    if username == "":
        username = CURRENT_SESSION.get("username")
    try:
        cookies = L.context._session.cookies.get_dict()
        filtered = {k: v for k, v in cookies.items() if k in ("sessionid", "ds_user_id", "csrftoken", "mid", "ig_did")}
        if not filtered and "sessionid" in cookies:
            filtered["sessionid"] = cookies["sessionid"]
        data = {
            "username": username,
            "cookies": filtered
        }
        with open(SESSION_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


class VisibleRateController(instaloader.RateController):
    """
    Стандартний ліміт Instaloader: до ~200 запитів до мобільного API за 30 хвилин.
    Без нього Instagram швидко блокує сесію ("Please wait a few minutes"), і пакетний збір падає
    на всіх акаунтах поспіль. Instaloader працює в тихому режимі (quiet=True), тому очікування
    показуємо самі — щоб програма не виглядала зависла.
    """

    def sleep(self, secs: float):
        if secs > 15:
            until = datetime.now() + timedelta(seconds=secs)
            sys.stdout.write("\n")
            print(f"Забагато запитів до Instagram. Чекаємо {format_duration(secs)}, до {until:%H:%M}...")
        super().sleep(secs)


def get_instaloader_instance() -> instaloader.Instaloader:
    """Повертає об'єкт Instaloader, зберігаючи авторизацію в оперативній пам'яті."""
    if CURRENT_SESSION["loader"] is None:
        loader = instaloader.Instaloader(
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            save_metadata=False,
            quiet=True,
            max_connection_attempts=1,
            rate_controller=lambda ctx: VisibleRateController(ctx)
        )
        loader.context.max_connection_attempts = 1
        # Короткий тайм-аут (за замовчуванням 300 с): повтори робить iphone_json_with_retry
        loader.context.request_timeout = 30.0
        # Запобігаємо нескінченному зависанню [retrying; skip with ^C] при блокуваннях 401 / 429
        loader.context.fatal_status_codes = [400, 401, 403, 429]
        load_cached_session(loader)
        CURRENT_SESSION["loader"] = loader
    return CURRENT_SESSION["loader"]


def shortcode_to_mediaid(code: str) -> int:
    """Конвертує shortcode Instagram у числовий media_id за прямим алгоритмом base64."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    media_id = 0
    for letter in str(code).strip():
        idx = alphabet.find(letter)
        if idx < 0:
            return 0  # некоректний shortcode (напр. "Post_1" з демо-даних) — не вгадуємо id
        media_id = (media_id * 64) + idx
    return media_id


def probe_instagram_session(L: instaloader.Instaloader) -> tuple[str | None, str | None, str]:
    """
    Одним запитом до мобільного REST API перевіряє, чи Instagram зараз приймає сесію.
    Повертає (нікнейм, категорія_блокування, текст_помилки); нікнейм не None — сесія робоча.
    """
    try:
        res = L.context.get_iphone_json("api/v1/accounts/current_user/?edit=true", {})
    except Exception as e:
        return None, classify_instagram_error(e), short_error(e)
    username = (res.get("user") or {}).get("username") if res.get("status") == "ok" else None
    if username:
        return username, None, ""
    return None, None, f"неочікувана відповідь Instagram: {short_error(res)}"


def fetch_comments_by_shortcode(sc: str, L: instaloader.Instaloader, max_comments: int = 50) -> list[dict]:
    """
    Надійно збирає коментарі для поста безпосередньо за шорткодом через офіційний REST API Instagram.
    Повністю уникає виклику Post.from_shortcode() та застарілого GraphQL, усуваючи помилку JSONDecodeError.
    """
    sc = str(sc).strip()
    if not sc:
        return []
    media_id = shortcode_to_mediaid(sc)
    if not media_id:
        return []

    comments = []
    params = {"can_support_threading": "true"}
    try:
        # Йдемо по сторінках, поки не набрали max_comments або не закінчились коментарі
        while len(comments) < max_comments:
            res = L.context.get_iphone_json(f"api/v1/media/{media_id}/comments/", dict(params))
            if res.get("status") != "ok":
                break
            page_items = res.get("comments", []) or []
            if not page_items:
                break  # порожня сторінка — захист від нескінченного циклу пагінації
            for item in page_items:
                txt = clean_xml_text(item.get("text", ""))
                author = (item.get("user") or {}).get("username", "unknown")
                if txt:
                    comments.append({
                        "shortcode": sc,
                        "author": author,
                        "comment_text": txt
                    })
                # Також збираємо дочірні відповіді на коментарі
                for child in item.get("preview_child_comments", []) or []:
                    c_txt = clean_xml_text(child.get("text", ""))
                    c_author = (child.get("user") or {}).get("username", "unknown")
                    if c_txt:
                        comments.append({
                            "shortcode": sc,
                            "author": c_author,
                            "comment_text": c_txt
                        })
            next_id = res.get("next_min_id")
            if not next_id or not res.get("has_more_comments", True):
                break
            if stop_requested():
                break
            params["min_id"] = next_id
            time.sleep(0.3)
    except Exception:
        pass

    return comments[:max_comments]


def get_username(link: str) -> str:
    """Витягує чистий нікнейм із посилання або рядка вводу Instagram."""
    link = link.strip().replace("\\", "/")
    match = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if match:
        username = match.group(1)
        if username not in {"p", "reel", "reels", "tv", "stories", "explore"}:
            return username
        return ""  # посилання на пост/рілс, а не на профіль
    clean = link.lstrip("@").split("/")[0].split("?")[0].strip()
    return clean if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", clean) else ""


def _is_threads_profile(df_prof) -> bool:
    """Чи належать таблиці в пам'яті Threads (визначаємо за посиланням на профіль)."""
    try:
        return df_prof is not None and not df_prof.empty and "threads." in str(df_prof.iloc[0].get("profile_url", "")).lower()
    except Exception:
        return False


def platform_label(df_prof) -> str:
    return "Threads" if _is_threads_profile(df_prof) else "Instagram"


def parse_profile_input(text: str):
    """Визначає платформу за посиланням. Для нікнейму без посилання повертає (None, нікнейм)."""
    low = (text or "").strip().lower()
    if "threads.net" in low or "threads.com" in low:
        return "threads", threads_parser.parse_threads_username(text)
    if "instagram.com" in low:
        return "instagram", get_username(text)
    return None, get_username(text)


def collect_profile(platform: str, target: str, max_posts: int | None,
                    progress_cb=None, should_stop=None):
    """Запускає збір для обраної платформи. Повертає (df_профіль, df_пости, df_коментарі)."""
    if platform == "threads":
        return threads_parser.get_or_sync_threads_profile(
            target, max_posts=max_posts, max_comments=MAX_COMMENTS_PER_POST,
            progress=progress_cb or render_progress_bar, should_stop=should_stop)
    return get_or_sync_profile(target, max_posts=max_posts, progress_cb=progress_cb, should_stop=should_stop)


def group_comments(df_comm: pd.DataFrame) -> dict:
    """Один раз групує коментарі за shortcode (замість фільтрації DataFrame для кожного поста)."""
    if df_comm is None or df_comm.empty:
        return {}
    return {str(k): g for k, g in df_comm.groupby(df_comm["shortcode"].astype(str), sort=False)}


def clean_xml_text(val) -> str:
    """Очищує текст від невидимих спецсимволів і безпечно працює з будь-якими типами даних."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    text_val = str(val)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text_val).strip()


def format_duration(seconds: float) -> str:
    """Форматує тривалість роботи у зрозумілий вигляд (наприклад, '1 хв 5 с')."""
    secs = max(0, int(round(seconds)))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} год {m:02d} хв {s:02d} с"
    if m:
        return f"{m} хв {s} с"
    return f"{s} с"


def render_progress_bar(current: int, total: int | None = None, prefix: str = "Збір постів", extra: str = "", bar_length: int = 24):
    """
    Відображає динамічну графічну шкалу прогресу в одному рядку консолі.
    Працює акуратно без спаму нових рядків (оновлення через \\r).
    """
    if total and total > 0:
        percent = min(100.0, float(current) / float(total) * 100.0)
        filled = int(bar_length * current // total)
        filled = min(bar_length, max(0, filled))
        bar = "█" * filled + "░" * (bar_length - filled)
        line = f"\r[{prefix}] [{bar}] {current}/{total} ({percent:4.0f}%) | {extra}"
    else:
        spinners = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        spin = spinners[current % len(spinners)]
        filled = (current % bar_length) + 1
        bar = ("■" * filled).ljust(bar_length, "·")
        line = f"\r[{prefix} {spin}] [{bar}] Зібрано: {current} постів | {extra}"

    line = line[:78].ljust(79)
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except Exception:
        pass


def extract_public_comments_fallback(post) -> list[dict]:
    """
    Витягує доступні публічні коментарі безпосередньо з об'єкта поста в пам'яті.
    Не робить ЖОДНИХ додаткових веб-запитів до Instagram, тому 100% захищений від помилок 401 і блокувань.
    """
    extracted = []
    try:
        node = getattr(post, "_node", {})
        # 1. Перевіряємо direct preview_comments list
        raw_previews = node.get("preview_comments", [])
        if isinstance(raw_previews, list):
            for item in raw_previews:
                if isinstance(item, dict):
                    t = clean_xml_text(item.get("text", ""))
                    a = item.get("user", {}).get("username", "unknown")
                    if t:
                        extracted.append({
                            "shortcode": post.shortcode,
                            "author": a,
                            "comment_text": t
                        })

        # 2. Якщо direct списку немає, перевіряємо GraphQL edge структури
        if not extracted:
            for key in ("edge_media_to_comment", "edge_media_to_parent_comment", "edge_media_preview_comment"):
                edges = node.get(key, {}).get("edges", [])
                for edge in edges:
                    c_node = edge.get("node", {})
                    text_val = clean_xml_text(c_node.get("text", ""))
                    author = c_node.get("owner", {}).get("username", "unknown")
                    if text_val:
                        extracted.append({
                            "shortcode": post.shortcode,
                            "author": author,
                            "comment_text": text_val
                        })
                if extracted:
                    break
    except Exception:
        pass
    return extracted


def get_or_sync_profile(url: str, max_posts: int | None = None, progress_cb=None, should_stop=None):
    """
    Розумна двостороння синхронізація з PostgreSQL:
    1. Перевіряє наявність даних у базі.
    2. Підключається до Instagram та перевіряє зміни:
       - Виявляє нові публікації, яких ще немає в базі, та додає їх.
       - Виявляє зміни в існуючих постах (зростання лайків, нові коментарі, редагування тексту) та оновлює їх.
    3. Якщо Instagram недоступний або лімітований (офлайн / 401 / 429) — плавно використовує збережені дані з PostgreSQL.
    """
    t_start = time.time()
    report_progress = progress_cb or render_progress_bar
    CURRENT_SESSION["last_block"] = None
    username = get_username(url)
    if not username:
        print("Не вдалося визначити нікнейм. Введіть нікнейм або посилання на профіль.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    print(f"\nПеревіряємо наявність даних для @{username} у базі PostgreSQL...")

    # 1. Завантажуємо наявні дані з бази для порівняння
    db_online = database.is_postgres_available()
    if db_online:
        db_prof, db_posts, db_comm = database.fetch_profile_from_db(username)
    else:
        db_prof, db_posts, db_comm = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        print("PostgreSQL не запущено, тому дані не зберігаються в базу.")

    existing_posts_map = {}
    if not db_posts.empty:
        for _, row in db_posts.iterrows():
            sc = str(row.get("shortcode", "")).strip()
            if sc:
                existing_posts_map[sc] = {
                    "likes": int(row.get("likes", 0) or 0),
                    "comments_count": int(row.get("comments_count", 0) or 0),
                    "post_caption": str(row.get("post_caption", "") or "").strip(),
                    "post_date": row.get("post_date")
                }

    if existing_posts_map:
        print(f"У базі знайдено {len(existing_posts_map)} збережених постів для @{username}.")
        print("Підключаємося до Instagram для перевірки нових постів та оновлень...")
    elif db_online:
        print(f"Профіль @{username} у базі відсутній. Починаємо первинне завантаження з Instagram...")

    new_prof_data = []
    posts_to_upsert = []
    new_comm_data = []
    
    new_posts_count = 0
    updated_posts_count = 0
    unchanged_posts_count = 0
    processed_count = 0
    consecutive_unchanged = 0
    total_comments = 0
    mobile_started = False
    db_down = False

    def flush_batch():
        """Зберігає накопичене в БД і очищає буфери лише після успішного запису (без повторних записів)."""
        nonlocal total_comments, db_down
        if db_down or not (posts_to_upsert or new_comm_data):
            return
        ok, msg = database.save_to_postgres(
            pd.DataFrame(new_prof_data),
            pd.DataFrame(posts_to_upsert),
            pd.DataFrame(new_comm_data)
        )
        if ok:
            total_comments += len(new_comm_data)
            posts_to_upsert.clear()
            new_comm_data.clear()
        else:
            db_down = True  # не повторюємо невдалі спроби (кожна може чекати тайм-аут)
            print(f"\nУвага: не вдалося зберегти в PostgreSQL ({msg}). Дані лишаються в пам'яті.")

    try:
        L = get_instaloader_instance()

        # 1. Пріоритет: Мобільний REST API Instagram (працює за наявності cookies / сесії)
        # Повністю виключає заблокований веб-ендпоінт GraphQL, рятуючи від помилок HTML-редиректу (Expecting value)
        mobile_synced = False
        if CURRENT_SESSION.get("logged_in") or L.context.is_logged_in:
            try:
                u_res = L.context.get_iphone_json(f"api/v1/users/{username}/usernameinfo/", {})
                if u_res.get("status") == "ok":
                    u_data = u_res.get("user", {})
                    mobile_started = True
                    user_pk = u_data.get("pk")
                    full_name = clean_xml_text(u_data.get("full_name", ""))
                    bio = clean_xml_text(u_data.get("biography", ""))
                    followers = int(u_data.get("follower_count", 0) or 0)
                    total_media = int(u_data.get("media_count", 0) or (len(existing_posts_map) + 1))

                    new_prof_data.append({
                        "username": username,
                        "full_name": full_name,
                        "bio": bio,
                        "followers": followers,
                        "posts_count": total_media,
                        "profile_url": f"https://www.instagram.com/{username}/"
                    })
                    if DOWNLOAD_MEDIA:
                        save_avatar(username, u_data)

                    max_posts = confirm_large_download(max_posts, total_media)
                    target_total = min(max_posts, total_media) if max_posts is not None else total_media
                    # Раннє завершення ("10 незмінених поспіль") доречне лише якщо база вже майже повна,
                    # інакше перервана раніше загрузка ніколи б не дозавантажилась
                    db_complete = len(existing_posts_map) >= 0.98 * total_media
                    max_id = None

                    while True:
                        feed_params = {"max_id": max_id} if max_id else {}
                        feed = iphone_json_with_retry(L, f"api/v1/feed/user/{user_pk}/", feed_params)
                        items = feed.get("items", [])
                        if not items:
                            break

                        for it in items:
                            if should_stop and should_stop():
                                break
                            sc = str(it.get("code", "")).strip()
                            if not sc:
                                continue

                            likes = int(it.get("like_count", 0) or 0)
                            comm_cnt = int(it.get("comment_count", 0) or 0)
                            cap_dict = it.get("caption") or {}
                            caption = clean_xml_text(cap_dict.get("text", "") if isinstance(cap_dict, dict) else "")
                            post_url = f"https://www.instagram.com/p/{sc}/"
                            taken_at = it.get("taken_at")
                            post_date = datetime.fromtimestamp(taken_at) if taken_at else None

                            processed_count += 1
                            is_new = sc not in existing_posts_map

                            if is_new:
                                new_posts_count += 1
                                consecutive_unchanged = 0
                                status_label = "Новий"
                                posts_to_upsert.append({
                                    "username": username,
                                    "shortcode": sc,
                                    "post_caption": caption,
                                    "likes": likes,
                                    "comments_count": comm_cnt,
                                    "post_url": post_url,
                                    "post_date": post_date
                                })
                            else:
                                old_meta = existing_posts_map[sc]
                                has_changed = (
                                    old_meta["likes"] != likes or
                                    old_meta["comments_count"] != comm_cnt or
                                    old_meta["post_caption"] != caption
                                )
                                if has_changed:
                                    updated_posts_count += 1
                                    consecutive_unchanged = 0
                                    status_label = "Оновлено"
                                    posts_to_upsert.append({
                                        "username": username,
                                        "shortcode": sc,
                                        "post_caption": caption,
                                        "likes": likes,
                                        "comments_count": comm_cnt,
                                        "post_url": post_url,
                                        "post_date": post_date
                                    })
                                else:
                                    unchanged_posts_count += 1
                                    consecutive_unchanged += 1
                                    status_label = "Актуальний"

                            report_progress(
                                current=processed_count,
                                total=target_total,
                                prefix="Синхронізація",
                                extra=f"[{sc}] {status_label} 👍{likes} 💬{comm_cnt}"
                            )

                            if DOWNLOAD_MEDIA:
                                save_post_media(username, sc, it)

                            # Коментарі збираємо лише для нових/змінених постів
                            if comm_cnt > 0 and status_label != "Актуальний":
                                comms = fetch_comments_by_shortcode(sc, L, max_comments=MAX_COMMENTS_PER_POST)
                                if comms:
                                    new_comm_data.extend(comms)

                            if len(posts_to_upsert) >= 5:
                                flush_batch()

                            # Затримка лише після реального запиту коментарів; пости з стрічки приходять пачкою
                            if comm_cnt > 0 and status_label != "Актуальний":
                                time.sleep(random.uniform(0.3, 0.7))

                            if processed_count % BATCH_PAUSE_EVERY == 0:
                                flush_batch()
                                pause = random.randint(*BATCH_PAUSE_SECONDS)
                                sys.stdout.write("\n")
                                print(f"Оброблено {processed_count} постів. Відпочиваємо {pause} с, щоб не отримати ліміт...")
                                wait(pause)

                            if max_posts is not None and processed_count >= max_posts:
                                break

                            if max_posts is None and not DOWNLOAD_MEDIA and db_complete and consecutive_unchanged >= 10 and len(existing_posts_map) >= 20:
                                break

                        if should_stop and should_stop():
                            print("\nЗбір Instagram зупинено користувачем. Зібране збережено.")
                            break
                        if max_posts is not None and processed_count >= max_posts:
                            break
                        if max_posts is None and not DOWNLOAD_MEDIA and db_complete and consecutive_unchanged >= 10 and len(existing_posts_map) >= 20:
                            break

                        max_id = feed.get("next_max_id")
                        if not max_id:
                            break

                    mobile_synced = True
            except Exception as mobile_err:
                # Якщо мобільний API вже віддав дані — не дублюємо їх резервним методом,
                # а передаємо помилку нижче (там збережеться зібране та буде офлайн-режим)
                if mobile_started:
                    raise
                # Instagram відмовляє самій сесії: резервний веб-метод отримає таку саму відмову
                # (і часто плутано повідомляє "Profile ... does not exist"), тож не робимо зайвих запитів
                if classify_instagram_error(mobile_err):
                    raise
                mobile_synced = False
                print(f"\nМобільний API не відповів: {short_error(mobile_err)}")
                print("Пробуємо резервний веб-метод...")

        # 2. Якщо мобільний API не був використаний (анонімний режим без cookies) — резервний Instaloader Profile
        if not mobile_synced:
            profile = instaloader.Profile.from_username(L.context, username)
            followers = profile.followers or 0
            bio = clean_xml_text(profile.biography)
            full_name = clean_xml_text(profile.full_name)
            total_media = getattr(profile, "mediacount", None) or (len(existing_posts_map) + 1)

            new_prof_data.append({
                "username": profile.username,
                "full_name": full_name,
                "bio": bio,
                "followers": followers,
                "posts_count": total_media,
                "profile_url": f"https://www.instagram.com/{profile.username}/"
            })

            max_posts = confirm_large_download(max_posts, total_media)
            target_total = max_posts if max_posts is not None else total_media

            for post in profile.get_posts():
                if should_stop and should_stop():
                    print("\nЗбір Instagram зупинено користувачем. Зібране збережено.")
                    break
                sc = str(post.shortcode).strip()
                likes = post.likes if post.likes is not None else 0
                comm_cnt = post.comments if post.comments is not None else 0
                caption = clean_xml_text(post.caption or "")
                post_url = f"https://www.instagram.com/p/{sc}/"
                post_date = getattr(post, "date_utc", None)

                processed_count += 1
                is_new = sc not in existing_posts_map

                if is_new:
                    new_posts_count += 1
                    consecutive_unchanged = 0
                    status_label = "Новий"
                    posts_to_upsert.append({
                        "username": profile.username,
                        "shortcode": sc,
                        "post_caption": caption,
                        "likes": likes,
                        "comments_count": comm_cnt,
                        "post_url": post_url,
                        "post_date": post_date
                    })
                else:
                    old_meta = existing_posts_map[sc]
                    has_changed = (
                        old_meta["likes"] != likes or
                        old_meta["comments_count"] != comm_cnt or
                        old_meta["post_caption"] != caption
                    )
                    if has_changed:
                        updated_posts_count += 1
                        consecutive_unchanged = 0
                        status_label = "Оновлено"
                        posts_to_upsert.append({
                            "username": profile.username,
                            "shortcode": sc,
                            "post_caption": caption,
                            "likes": likes,
                            "comments_count": comm_cnt,
                            "post_url": post_url,
                            "post_date": post_date
                        })
                    else:
                        unchanged_posts_count += 1
                        consecutive_unchanged += 1
                        status_label = "Актуальний"

                report_progress(
                    current=processed_count,
                    total=target_total,
                    prefix="Синхронізація",
                    extra=f"[{sc}] {status_label} 👍{likes} 💬{comm_cnt}"
                )

                fallback_comms = extract_public_comments_fallback(post)
                if fallback_comms:
                    new_comm_data.extend(fallback_comms)

                if len(posts_to_upsert) >= 5:
                    flush_batch()

                time.sleep(0.7)

                if max_posts is not None and processed_count >= max_posts:
                    break

                if max_posts is None and consecutive_unchanged >= 10 and len(existing_posts_map) >= 20:
                    break

        # Завершення шкали прогресу
        sys.stdout.write("\n")
        sys.stdout.flush()

    except Exception as e:
        sys.stdout.write("\n")
        sys.stdout.flush()
        block = classify_instagram_error(e)
        if block:
            CURRENT_SESSION["last_block"] = (block, short_error(e))
            print_instagram_block(block, short_error(e))
        else:
            print(f"\nНе вдалося перевірити онлайн-оновлення в Instagram: {e}")

        # Зберігаємо все, що встигли зібрати до помилки
        if posts_to_upsert or new_comm_data or new_prof_data:
            database.save_to_postgres(
                pd.DataFrame(new_prof_data),
                pd.DataFrame(posts_to_upsert),
                pd.DataFrame(new_comm_data)
            )

        # Перечитуємо базу, щоб у офлайн-вибірку потрапило вже збережене під час цього запуску
        fresh_prof, fresh_posts, fresh_comm = database.fetch_profile_from_db(username)
        if not fresh_posts.empty:
            db_prof, db_posts, db_comm = fresh_prof, fresh_posts, fresh_comm

        if not db_posts.empty:
            print(f"Instagram недоступний, беремо {len(db_posts)} постів із бази.")
            print(f"  • Витрачено часу: {format_duration(time.time() - t_start)}")
            sliced_posts = db_posts.head(max_posts) if max_posts is not None else db_posts
            valid_scs = set(sliced_posts["shortcode"])
            sliced_comm = db_comm[db_comm["shortcode"].isin(valid_scs)] if not db_comm.empty else pd.DataFrame()
            return db_prof, sliced_posts, sliced_comm

    # Зберігаємо всі зафіксовані зміни в PostgreSQL
    df_new_prof = pd.DataFrame(new_prof_data)
    df_upsert_posts = pd.DataFrame(posts_to_upsert)
    df_new_comm = pd.DataFrame(new_comm_data)

    if not df_upsert_posts.empty or not df_new_comm.empty or not df_new_prof.empty:
        ok, msg = database.save_to_postgres(df_new_prof, df_upsert_posts, df_new_comm)
        if not ok and not db_down:
            print(f"\nУвага: не вдалося зберегти в PostgreSQL ({msg}). Дані лишаються в пам'яті.")

    # Виводимо детальний звіт синхронізації
    print(f"\nРезультат перевірки з Instagram для @{username}:")
    print(f"  • Перевірено публікацій: {processed_count}")
    if new_posts_count > 0:
        print(f"  • Нових публікацій додано до бази: {new_posts_count}")
    if updated_posts_count > 0:
        print(f"  • Оновлено публікацій: {updated_posts_count}")
    if unchanged_posts_count > 0:
        print(f"  • Без змін: {unchanged_posts_count}")
    if total_comments + len(new_comm_data) > 0:
        print(f"  • Отримано коментарів: {total_comments + len(new_comm_data)}")
    if new_posts_count == 0 and updated_posts_count == 0 and processed_count > 0:
        print(f"  • Усі {processed_count} публікацій уже актуальні.")
    print(f"  • Витрачено часу: {format_duration(time.time() - t_start)}")

    # Отримуємо фінальні актуальні дані з PostgreSQL
    final_prof, final_posts, final_comm = database.fetch_profile_from_db(username)
    if not final_posts.empty:
        if max_posts is not None:
            final_posts = final_posts.head(max_posts)
            valid_scs = set(final_posts["shortcode"])
            final_comm = final_comm[final_comm["shortcode"].isin(valid_scs)] if not final_comm.empty else pd.DataFrame()
        print(f"Завантажено {len(final_posts)} актуальних постів з бази даних PostgreSQL.")
        return final_prof, final_posts, final_comm

    # Якщо PostgreSQL виявився недоступним — використовуємо таблиці в пам'яті
    merged_prof = pd.concat([db_prof, df_new_prof], ignore_index=True)
    if not merged_prof.empty and "username" in merged_prof.columns:
        merged_prof = merged_prof.drop_duplicates(subset=["username"], keep="last")
    merged_posts = pd.concat([db_posts, df_upsert_posts], ignore_index=True)
    if not merged_posts.empty and "shortcode" in merged_posts.columns:
        merged_posts = merged_posts.drop_duplicates(subset=["shortcode"], keep="first")
    merged_comm = pd.concat([db_comm, df_new_comm], ignore_index=True)
    if not merged_comm.empty and {"shortcode", "author", "comment_text"}.issubset(merged_comm.columns):
        merged_comm = merged_comm.drop_duplicates(subset=["shortcode", "author", "comment_text"], keep="first")
    if max_posts is not None and not merged_posts.empty:
        merged_posts = merged_posts.head(max_posts)
    return merged_prof, merged_posts, merged_comm


def load_demo_data():
    """Тестові дані кав'ярні для швидкої перевірки застосунку та експорту."""
    df_prof = pd.DataFrame([{
        "username": "coffee_lviv",
        "full_name": "Кав'ярня Львів",
        "bio": "Свіжа кава щодня. Доставка по всій Україні. Замовлення в Direct.",
        "followers": 14500,
        "posts_count": 2,
        "profile_url": "https://www.instagram.com/coffee_lviv/"
    }])
    df_posts = pd.DataFrame([
        {
            "username": "coffee_lviv",
            "shortcode": "Post_1",
            "post_caption": "Нова арабіка з Ефіопії вже у продажу! Яка ціна за пачку та чи є доставка у ваше місто? Напишіть у коментарях!",
            "likes": 430,
            "comments_count": 2,
            "post_url": "https://www.instagram.com/p/Post_1/",
            "post_date": "2026-12-01 10:00:00"
        },
        {
            "username": "coffee_lviv",
            "shortcode": "Post_2",
            "post_caption": "Великий розіграш кавового набору! Умови: підписка, лайк та відмітити друга у коментарях через @.",
            "likes": 890,
            "comments_count": 2,
            "post_url": "https://www.instagram.com/p/Post_2/",
            "post_date": "2026-12-08 18:30:00"
        }
    ])
    df_comm = pd.DataFrame([
        {"shortcode": "Post_1", "author": "anya.tvtv", "comment_text": "Яка ціна за 250 грамів і чи є швидка доставка у Львів?"},
        {"shortcode": "Post_1", "author": "bohdan_k", "comment_text": "Дуже смачна кава, замовляю вже втретє! Дякую!"},
        {"shortcode": "Post_2", "author": "katya_123", "comment_text": "Беру участь у розіграші! @anya.tvtv @bohdan_k"},
        {"shortcode": "Post_2", "author": "oleh_coffee", "comment_text": "Крутий подарунок, теж беру участь! @marta_p"}
    ])

    # Демо-дані тримаємо лише в пам'яті, щоб не засмічувати реальну базу фейковими записами
    return df_prof, df_posts, df_comm


def make_export_stem(df_prof) -> str:
    """Унікальна основа імені файлу: нікнейм + дата й час (щоб файли не перезаписувались)."""
    from datetime import datetime
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    user = ""
    try:
        if df_prof is not None and not df_prof.empty:
            user = re.sub(r"[^\w.-]", "", str(df_prof.iloc[0].get("username", "")))
    except Exception:
        pass
    return f"{user}_{stamp}" if user else stamp


EXPORT_FILE_KINDS = {"1": ("data", ".xlsx"), "2": ("report", ".docx"), "3": ("report", ".pdf")}


def find_existing_export(folder: str, platform: str, username: str, fmt: str) -> str | None:
    """Шлях до вже створеного звіту цього акаунта в цьому форматі в теці (або None)."""
    kind = EXPORT_FILE_KINDS.get(str(fmt))
    if not kind or not folder or not os.path.isdir(folder):
        return None
    user = re.sub(r"[^\w.-]", "", username or "")
    pattern = re.compile(rf"^{re.escape(platform)}_{kind[0]}_{re.escape(user)}_"
                         rf"\d{{4}}-\d{{2}}-\d{{2}}_\d{{2}}-\d{{2}}-\d{{2}}{re.escape(kind[1])}$", re.IGNORECASE)
    for name in sorted(os.listdir(folder)):
        if pattern.match(name):
            return os.path.join(folder, name)
    return None


def _add_picture(doc, path: str, width_cm: float):
    """Вставляє зображення у Word, якщо файл існує (помилки вставки не зупиняють експорт)."""
    from docx.shared import Cm
    if path and os.path.exists(path):
        try:
            doc.add_picture(path, width=Cm(width_cm))
        except Exception:
            pass


def keep_text_in_excel(book):
    """
    openpyxl зберігає кожен рядок, що починається з «=», як формулу: коментар «=)) дякую» ламав файл
    (Excel показував помилку або пропонував «відновити» книгу). Тут такі клітинки знову стають текстом,
    і текст лишається точно таким, як його написали.
    """
    for ws in book.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"


# Для CSV: Excel виконує як формулу текст, що починається з «=», а також «+ - @» разом із викликом функції
# («+HYPERLINK(...)», «@SUM(...)»). Перед таким текстом ставимо «'», і Excel показує його як текст.
_CSV_FORMULA_RE = re.compile(r"^\s*(=|[+\-@].*\()", re.S)


def protect_csv_formulas(df: pd.DataFrame) -> pd.DataFrame:
    """Копія df, де текст, який Excel прийняв би за формулу, починається з «'»."""
    if df is None or df.empty:
        return df
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_string_dtype(out[col]) or out[col].dtype == object:
            out[col] = out[col].map(lambda v: "'" + v if isinstance(v, str) and _CSV_FORMULA_RE.match(v) else v)
    return out


def _sanitize_df_for_excel(df: pd.DataFrame) -> pd.DataFrame:
    """Очищує DataFrame від XML-небезпечних символів та часових поясів перед експортом у Excel."""
    if df is None or df.empty:
        return pd.DataFrame()
    clean_df = df.copy()
    for col in clean_df.columns:
        if isinstance(clean_df[col].dtype, pd.DatetimeTZDtype):
            clean_df[col] = clean_df[col].dt.tz_localize(None)
        elif pd.api.types.is_string_dtype(clean_df[col]) or clean_df[col].dtype == object:
            clean_df[col] = clean_df[col].apply(
                lambda v: clean_xml_text(v.replace(tzinfo=None) if hasattr(v, "tzinfo") and v.tzinfo is not None else v)
                if isinstance(v, str) else (v.replace(tzinfo=None) if hasattr(v, "tzinfo") and v.tzinfo is not None else v)
            )
    return clean_df


def export_data(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame,
                fmt: str = "1", folder: str | None = None) -> list[str]:
    """
    Експорт у Excel (.xlsx з 3 аркушами), CSV, Word (.docx) або PDF (.pdf),
    де фото йде на початку поста (перед посиланням, текстом і коментарями).
    fmt: "1" - Excel + CSV, "2" - Word, "3" - PDF.
    Повертає список шляхів до створених файлів.
    """
    folder = folder or "."
    os.makedirs(folder, exist_ok=True)
    stem = make_export_stem(df_prof)
    platform = platform_label(df_prof)
    prefix = platform.lower()
    is_threads = platform == "Threads"  # фото/відео для Threads не завантажуються
    created_files: list[str] = []

    if fmt == "1":
        excel_path = os.path.join(folder, f"{prefix}_data_{stem}.xlsx")
        s_prof = _sanitize_df_for_excel(df_prof)
        s_posts = _sanitize_df_for_excel(df_posts)
        s_comm = _sanitize_df_for_excel(df_comm)
        with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
            s_prof.to_excel(writer, index=False, sheet_name="Профіль")
            s_posts.to_excel(writer, index=False, sheet_name="Пости")
            s_comm.to_excel(writer, index=False, sheet_name="Коментарі")
            keep_text_in_excel(writer.book)

            for sheet_name in writer.sheets:
                worksheet = writer.sheets[sheet_name]
                for col in worksheet.columns:
                    max_len = max((len(str(cell.value or "")) for cell in col), default=12)
                    col_letter = col[0].column_letter
                    worksheet.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 70)

        prof_csv = os.path.join(folder, f"profiles_{stem}.csv")
        posts_csv = os.path.join(folder, f"posts_{stem}.csv")
        comm_csv = os.path.join(folder, f"comments_{stem}.csv")
        protect_csv_formulas(s_prof).to_csv(prof_csv, index=False, encoding="utf-8-sig")
        protect_csv_formulas(s_posts).to_csv(posts_csv, index=False, encoding="utf-8-sig")
        protect_csv_formulas(s_comm).to_csv(comm_csv, index=False, encoding="utf-8-sig")
        created_files.extend([excel_path, prof_csv, posts_csv, comm_csv])
        print(f"Таблиці збережено у теку: {os.path.abspath(folder)}")

    elif fmt in ("2", "3"):
        docx_path = os.path.join(folder, f"{prefix}_report_{stem}.docx")
        doc = Document()

        title = doc.add_heading(f"Звіт зі збору текстових даних з {platform}", level=0)
        title.runs[0].font.color.rgb = RGBColor(30, 58, 138)

        # 1. Дані профілю
        doc.add_heading("1. Дані профілю та опис (Біо)", level=1)
        if df_prof is None or df_prof.empty:
            doc.add_paragraph("Дані профілю відсутні.")
        else:
            for _, r in df_prof.iterrows():
                if not is_threads:
                    _add_picture(doc, media_path(str(r.get("username", "")), "avatar"), 3.0)
                p = doc.add_paragraph()
                p.add_run("Нікнейм: ").bold = True
                p.add_run(f"@{r.get('username', '')} ({clean_xml_text(r.get('full_name', ''))})\n")
                p.add_run("Підписників: ").bold = True
                p.add_run(f"{r.get('followers', 0)} | ")
                p.add_run("Усього постів у профілі: ").bold = True
                p.add_run(f"{r.get('posts_count', 0)}\n")
                p.add_run("Посилання: ").bold = True
                p.add_run(f"{r.get('profile_url', '')}\n")
                p.add_run("Опис профілю (Біо):\n").bold = True
                p.add_run(clean_xml_text(r.get("bio", "")) or "(Без опису)")

        # 2. Пости та коментарі під ними
        doc.add_heading("2. Публікації та коментарі під ними", level=1)
        if df_posts is None or df_posts.empty:
            doc.add_paragraph("Публікації відсутні.")
        else:
            comm_by_post = group_comments(df_comm)
            for idx, r in enumerate(df_posts.to_dict("records"), start=1):
                sc = str(r.get("shortcode", ""))
                post_user = str(r.get("username", "") or (df_prof.iloc[0].get("username", "") if df_prof is not None and not df_prof.empty else ""))
                head_p = doc.add_paragraph()
                head_run = head_p.add_run(
                    f"Пост #{idx} [{sc}] — Лайків: {r.get('likes', 0)} | Коментарів у пості: {r.get('comments_count', 0)}"
                )
                head_run.bold = True
                head_run.font.size = Pt(11)

                # За відгуком користувача: фото поста вставляємо на самому початку (перед текстом і коментарями)
                if not is_threads:
                    _add_picture(doc, media_path(post_user, sc), 8.0)
                if not is_threads and os.path.exists(media_path(post_user, sc, "mp4")):
                    doc.add_paragraph(f"Відео збережено окремо: {os.path.abspath(media_path(post_user, sc, 'mp4'))}")

                p = doc.add_paragraph()
                p.add_run("Посилання: ").bold = True
                p.add_run(f"{r.get('post_url', '')}\n")
                p.add_run("Текст допису:\n").bold = True
                p.add_run(clean_xml_text(r.get("post_caption", "")) or "(Без тексту)")

                post_comms = comm_by_post.get(sc, pd.DataFrame())
                c_head = doc.add_paragraph()
                c_head.add_run(f"Коментарі до поста [{sc}] ({len(post_comms)} шт.):").bold = True

                if post_comms.empty:
                    doc.add_paragraph("Коментарі відсутні або приховані.", style="List Bullet")
                else:
                    for _, c_row in post_comms.iterrows():
                        item = doc.add_paragraph(style="List Bullet")
                        item.add_run(f"@{c_row.get('author', 'unknown')}: ").bold = True
                        item.add_run(clean_xml_text(c_row.get("comment_text", "")))

        doc.save(docx_path)

        if fmt == "2":
            created_files.append(docx_path)
            print(f"Word-файл збережено: {os.path.abspath(docx_path)}")
        else:
            pdf_path = os.path.join(folder, f"{prefix}_report_{stem}.pdf")
            try:
                from docx2pdf import convert
                convert(docx_path, pdf_path)
                created_files.append(pdf_path)
                print(f"PDF-файл збережено: {os.path.abspath(pdf_path)}")
            except Exception as e:
                created_files.append(docx_path)
                print(f"Не вдалося конвертувати у PDF ({e}). Збережено Word: {os.path.abspath(docx_path)}")

    return created_files


BATCH_PROGRESS_FILE = os.path.join(ROOT_DIR, "batch_progress.json")


def _load_batch_progress() -> dict:
    try:
        with open(BATCH_PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_batch_progress(progress: dict):
    try:
        with open(BATCH_PROGRESS_FILE, "w", encoding="utf-8") as f:
            json.dump(progress, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def split_account_tokens(raw: str) -> list[str]:
    """
    Розбиває список акаунтів (через кому / пробіл / новий рядок) на окремі посилання чи нікнейми.
    Ігнорує нумерацію списку: "1. https://...", "2) @name", "3.https://...".
    """
    tokens = []
    for t in re.split(r"[,\s;]+", raw or ""):
        t = t.strip()
        if not t or re.fullmatch(r"\d+[.)]", t):
            continue  # "1." / "12)" — це номер у списку, а не нікнейм (нікнейм не може закінчуватись крапкою)
        t = re.sub(r"^\d+[.)](?=https?://|www\.|@)", "", t)  # "1.https://..." або "4)@name" без пробілу
        if t:
            tokens.append(t)
    return tokens


def _analysis_texts(df_posts: pd.DataFrame, df_comm: pd.DataFrame, source: str) -> list[str]:
    """Збирає тексти для аналізу: коментарі (c), описи постів (p) або все разом (a)."""
    texts = []
    if source in ("c", "a") and df_comm is not None and not df_comm.empty:
        texts += df_comm["comment_text"].fillna("").astype(str).tolist()
    if source in ("p", "a") and df_posts is not None and not df_posts.empty:
        texts += df_posts["post_caption"].fillna("").astype(str).tolist()
    return [t for t in texts if t.strip()]
