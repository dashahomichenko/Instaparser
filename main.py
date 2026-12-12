import os
import sys
import re
import json
import time
import random
import getpass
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

import database
import threads_parser
import nlp_engine

# Кешування сесії Instagram на диску для автоматичного входу без повторного введення
SESSION_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instagram_session.json")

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
MEDIA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "media")
MEDIA_MAX_SIDE = 640  # довша сторона зображення після стиснення, px
# У пакетному режимі не ставимо запитань про "забагато постів"
AUTO_CONFIRM_LARGE = False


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
    Якщо кількість постів до завантаження завелика — просить підтвердження.
    'n' -> користувач вводить інше число. Повертає (можливо нове) max_posts; None = усі.
    """
    if AUTO_CONFIRM_LARGE:
        return requested
    while True:
        target = min(requested, available) if requested else available
        if target <= LARGE_DOWNLOAD_THRESHOLD:
            return requested
        print(f"\n[Увага] Кількість постів завелика: {target} (понад {LARGE_DOWNLOAD_THRESHOLD}). "
              f"Це займе багато часу й може спричинити ліміти Instagram.")
        ans = input(f"Продовжити й завантажити всі {target}? (y/n): ").strip().lower()
        if ans in ("y", "yes", "т", "так", "д"):
            return requested
        new_val = input(f"Введіть іншу кількість постів (1-{available}, Enter = {LARGE_DOWNLOAD_THRESHOLD}): ").strip()
        if not new_val:
            return LARGE_DOWNLOAD_THRESHOLD
        if new_val.isdigit() and int(new_val) > 0:
            requested = int(new_val)
        else:
            print("[Помилка] Введіть додатне ціле число.")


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
        who = "вашої IP-адреси (без входу в акаунт)"
    if category == "checkpoint":
        print(f"\n[Сесія] Instagram вимагає підтвердити вхід для {who}. "
              "Відкрийте Instagram у браузері або застосунку, підтвердьте, що це ви, і повторіть збір.")
    elif category == "login":
        print(f"\n[Сесія] Instagram більше не приймає збережену сесію {who}. "
              "Увійдіть в Instagram у браузері, скопіюйте новий sessionid і введіть його через пункт меню "
              "«Авторизація через cookies (sessionid)».")
    else:
        print(f"\n[Ліміт Instagram] Instagram тимчасово блокує запити з {who}. "
              "Зачекайте кілька годин і не запускайте збір у цей час: кожна нова спроба подовжує блокування.")
    print(f"  Відповідь Instagram: {detail}")


def iphone_json_with_retry(L, path: str, params: dict, attempts: int = 6):
    """Запит до мобільного API з повторами та зростаючою паузою при тайм-аутах / тимчасових помилках."""
    for i in range(attempts):
        try:
            return L.context.get_iphone_json(path, params)
        except Exception as e:
            # Недійсна сесія чи checkpoint не минають від очікування — одразу передаємо помилку далі
            if i == attempts - 1 or classify_instagram_error(e) in ("login", "checkpoint"):
                raise
            wait = min(30 * (2 ** i), 600)
            sys.stdout.write("\n")
            print(f"[Мережа] Помилка запиту ({type(e).__name__}). Повтор {i + 1}/{attempts - 1} через {wait} с...")
            time.sleep(wait)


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
            print(f"[Сесія] Знайдено збережену сесію Instagram для @{username}. Підключено!")
            return True
        elif "sessionid" in cookies:
            CURRENT_SESSION["logged_in"] = True
            CURRENT_SESSION["username"] = "невідомий"
            print("[Сесія] Знайдено збережені кукі sessionid. Автоматично підключено!")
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
            print(f"[Ліміт запитів] Забагато запитів до Instagram за останні 30 хв. "
                  f"Чекаємо {format_duration(secs)} (до {until:%H:%M}), щоб сесію не заблокували...")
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


def check_login_via_api(L: instaloader.Instaloader) -> str | None:
    """
    Перевіряє валідність сесії та повертає нікнейм користувача через мобільний REST API Instagram.
    Повністю позбавлений застарілих GraphQL-запитів, тому не викликає помилок JSONDecodeError.
    """
    return probe_instagram_session(L)[0]


def login_via_cookie() -> bool:
    """
    Безпечна авторизація в Instagram через кукі сесії (sessionid) або файл сесії Instaloader.
    Цей підхід повністю обходить блокування Meta 401 / checkpoints, які виникають при вході через логін і пароль.
    """
    if CURRENT_SESSION.get("logged_in"):
        print(f"\n[Сесія активна] Ви вже підключені як @{CURRENT_SESSION.get('username')}.")
        print("1 - Оновити sessionid (ввести нові кукі)")
        print("2 - Завантажити інший файл сесії")
        print("0 - Повернутися до головного меню\n")
        re_choice = input("Ваш вибір (0-2): ").strip()
        if re_choice == "1":
            auth_choice = "1"
        elif re_choice == "2":
            auth_choice = "2"
        else:
            return True
    else:
        print("\n" + "=" * 65)
        print("   🔑 АВТОРИЗАЦІЯ В INSTAGRAM ЧЕРЕЗ COOKIES / ФАЙЛ СЕСІЇ")
        print("=" * 65)
        print("Цей метод використовує відкриту сесію з браузера без виклику перевірок Meta.")
        print("1 - Ввести значення куки 'sessionid' з браузера (Chrome / Edge / Firefox)")
        print("2 - Завантажити готовий файл сесії Instaloader")
        print("0 - Повернутися назад\n")

        auth_choice = input("Ваш вибір (0-2): ").strip()
    L = get_instaloader_instance()

    if auth_choice == "1":
        print("\nЯк знайти sessionid у браузері (Chrome / Firefox / Edge):")
        print("  1. Відкрийте instagram.com у браузері, де ви вже увійшли у свій профіль.")
        print("  2. Натисніть клавішу F12 (або праву кнопку миші -> Перевірити / Inspect).")
        print("  3. Перейдіть на вкладку Application (у Chrome/Edge) або Storage (у Firefox).")
        print("  4. Зліва у списку відкрийте Cookies -> https://www.instagram.com.")
        print("  5. Скопіюйте значення 'sessionid' (або можна весь рядок кукі з заголовка Cookie).\n")

        raw_cookie = input("Вставте sessionid або рядок кукі (Enter для відміни): ").strip().strip('"').strip("'")
        if not raw_cookie:
            print("[!] Авторизацію скасовано.")
            return False

        # Парсимо кукі: користувач міг вставити повний рядок кукі або просто sessionid
        cookies_to_set = {}
        if ";" in raw_cookie or "=" in raw_cookie:
            for part in raw_cookie.split(";"):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    cookies_to_set[k.strip()] = v.strip().strip('"').strip("'")
        else:
            cookies_to_set["sessionid"] = raw_cookie

        session_id = cookies_to_set.get("sessionid")
        if not session_id:
            print("[Помилка] Не знайдено параметра sessionid у введених даних.")
            return False

        try:
            reset_instagram_auth(L)
            # Встановлюємо sessionid
            L.context._session.cookies.set("sessionid", session_id, domain=".instagram.com", path="/")

            # Визначаємо ds_user_id (перша цифрова частина sessionid до %3A або :)
            ds_user_id = cookies_to_set.get("ds_user_id")
            if not ds_user_id:
                candidate = session_id.split("%3A")[0].split(":")[0].strip()
                if candidate.isdigit():
                    ds_user_id = candidate

            if ds_user_id:
                L.context._session.cookies.set("ds_user_id", str(ds_user_id), domain=".instagram.com", path="/")

            csrf = cookies_to_set.get("csrftoken") or "missing"
            L.context._session.cookies.set("csrftoken", csrf, domain=".instagram.com", path="/")

            for k, v in cookies_to_set.items():
                if k not in ("sessionid", "ds_user_id", "csrftoken"):
                    L.context._session.cookies.set(k, v, domain=".instagram.com", path="/")

            # Перевіряємо валідність сесії через надійний REST API
            username, block, detail = probe_instagram_session(L)
            if username:
                L.context.username = username
                CURRENT_SESSION["logged_in"] = True
                CURRENT_SESSION["username"] = username
                save_cached_session(L, username)
                print(f"[OK] Успішно підключено сесію Instagram для акаунта @{username}!")
                print(f"  🔒 Сесію збережено: вона діятиме автоматично при наступних запусках.\n")
                return True
            else:
                # Нікнейм не підтверджено — не вигадуємо його і не зберігаємо на диск
                display_name = f"невідомий (id {ds_user_id})" if ds_user_id else "невідомий"
                CURRENT_SESSION["logged_in"] = True
                CURRENT_SESSION["username"] = display_name
                save_cached_session(L, None)
                print(f"[Увага] Кукі встановлено, але Instagram не підтвердив сесію ({display_name}).")
                if block:
                    print_instagram_block(block, detail)
                else:
                    print(f"  Відповідь Instagram: {detail}")
                print("  Якщо збір не працює — увійдіть в Instagram у браузері заново і введіть новий sessionid.\n")
                return True
        except Exception as e:
            print(f"[Помилка підключення sessionid]: {e}\n")
            return False

    elif auth_choice == "2":
        username = input("Введіть нікнейм профілю для сесії: ").strip()
        filename = input("Введіть шлях до файлу сесії (наприклад session-username): ").strip().strip('"')
        try:
            reset_instagram_auth(L)
            if filename and os.path.exists(filename):
                L.load_session_from_file(username, filename)
            else:
                L.load_session_from_file(username)
            L.context.username = username
            CURRENT_SESSION["logged_in"] = True
            CURRENT_SESSION["username"] = username
            save_cached_session(L, username)
            print(f"[OK] Успішно завантажено файл сесії для @{username}!\n")
            return True
        except Exception as e:
            print(f"[Помилка файлу сесії]: {e}\n")
            return False

    return False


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
            params["min_id"] = next_id
            time.sleep(0.3)
    except Exception:
        pass

    return comments[:max_comments]


def fetch_post_comments(post, L: instaloader.Instaloader, max_comments: int = 50) -> list[dict]:
    """Збирає коментарі для поста через fetch_comments_by_shortcode з резервним зчитуванням прев'ю."""
    sc = getattr(post, "shortcode", "")
    comms = fetch_comments_by_shortcode(sc, L, max_comments=max_comments)
    if not comms:
        comms = extract_public_comments_fallback(post)
    return comms


def sync_comments_for_current_posts(df_posts: pd.DataFrame, df_comm_existing: pd.DataFrame) -> pd.DataFrame:
    """
    Завантажує коментарі для вже відкритих постів за допомогою підключеної сесії cookies.
    """
    if df_posts is None or df_posts.empty:
        print("[!] Немає завантажених постів для збору коментарів.")
        return df_comm_existing

    L = get_instaloader_instance()
    if not (CURRENT_SESSION.get("logged_in") or L.context.is_logged_in):
        print("[!] Для збору коментарів спочатку підключіть кукі через пункт 8.")
        return df_comm_existing

    print(f"\n[Коментарі] Починаємо збір коментарів для {len(df_posts)} публікацій...")
    new_comms = []
    saved_upto = 0       # скільки елементів new_comms уже збережено в БД
    posts_since_save = 0
    total_posts = len(df_posts)

    for idx, (_, row) in enumerate(df_posts.iterrows(), start=1):
        sc = str(row.get("shortcode", "")).strip()
        comm_cnt = int(row.get("comments_count", 0) or 0)
        if not sc:
            continue

        render_progress_bar(
            current=idx,
            total=total_posts,
            prefix="Збір коментарів",
            extra=f"[{sc}] Очікується коментарів: {comm_cnt}"
        )

        if comm_cnt == 0:
            continue

        try:
            post_comms = fetch_comments_by_shortcode(sc, L, max_comments=50)
            if post_comms:
                new_comms.extend(post_comms)
                posts_since_save += 1
                # Автозбереження кожні 5 постів із коментарями (лише нові, ще не збережені)
                if posts_since_save >= 5:
                    ok, _ = database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(new_comms[saved_upto:]))
                    if ok:
                        saved_upto = len(new_comms)
                    posts_since_save = 0
        except Exception:
            pass

        time.sleep(0.4)

    sys.stdout.write("\n")
    sys.stdout.flush()

    if new_comms:
        df_new_c = pd.DataFrame(new_comms)
        if saved_upto < len(new_comms):
            database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(new_comms[saved_upto:]))
        updated_comm = pd.concat([df_comm_existing, df_new_c], ignore_index=True)
        updated_comm = updated_comm.drop_duplicates(subset=["shortcode", "author", "comment_text"], keep="first")
        print(f"[OK] Успішно завантажено {len(new_comms)} коментарів та збережено в PostgreSQL!\n")
        return updated_comm
    else:
        print("[!] Не вдалося отримати коментарі (можливо, коментарі відсутні або Instagram вимагає оновлення sessionid).\n")
        return df_comm_existing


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


def ask_platform() -> str:
    ans = input("Платформа: 1 - Instagram, 2 - Threads (Enter = Instagram): ").strip().lower()
    return "threads" if ans in ("2", "t", "threads", "тредс") else "instagram"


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


def print_clean_table(df: pd.DataFrame, max_col_width: int = 42):
    """
    Красиво та рівно виводить таблицю з рамками в консоль.
    Повністю захищена від помилок TypeError з float/NaN/None.
    """
    if df is None or df.empty:
        print("\n[Даних поки немає]\n")
        return

    cols = [str(c) for c in df.columns]
    formatted_rows = []

    for _, row in df.iterrows():
        row_vals = []
        for col in df.columns:
            val = row[col]
            if pd.isna(val) or val is None:
                cell_str = ""
            else:
                cell_str = str(val).replace("\r", " ").replace("\n", " ").replace("\t", " ")
                cell_str = re.sub(r"\s+", " ", cell_str).strip()

            if len(cell_str) > max_col_width:
                cell_str = cell_str[: max_col_width - 3] + "..."
            row_vals.append(cell_str)
        formatted_rows.append(row_vals)

    col_widths = [len(c) for c in cols]
    for row in formatted_rows:
        for idx, cell in enumerate(row):
            if len(cell) > col_widths[idx]:
                col_widths[idx] = len(cell)

    sep_line = "+-" + "-+-".join("-" * w for w in col_widths) + "-+"
    header_line = "| " + " | ".join(cols[i].ljust(col_widths[i]) for i in range(len(cols))) + " |"
    sep_header = "+=" + "=+=".join("=" * w for w in col_widths) + "=+"

    print(sep_line)
    print(header_line)
    print(sep_header)
    for row in formatted_rows:
        print("| " + " | ".join(row[i].ljust(col_widths[i]) for i in range(len(cols))) + " |")
    print(sep_line)
    print(f"Всього рядків: {len(df)}")


def print_posts_with_comments(df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Виводить кожен пост і одразу під ним список коментарів, які до нього належать."""
    if df_posts is None or df_posts.empty:
        print("\n[Пости відсутні]\n")
        return

    print("\n" + "=" * 65)
    print("      СТРУКТУРОВАНИЙ ВИВІД: ПОСТИ ТА КОМЕНТАРІ ПІД НИМИ")
    print("=" * 65)

    comm_by_post = group_comments(df_comm)
    for idx, (_, post_row) in enumerate(df_posts.iterrows(), start=1):
        sc = str(post_row.get("shortcode", "")).strip()
        likes = post_row.get("likes", 0)
        c_count = post_row.get("comments_count", 0)
        caption = clean_xml_text(post_row.get("post_caption", "") or "(Без тексту)")

        post_comments = comm_by_post.get(sc, pd.DataFrame())

        print(f"\n[ПОСТ #{idx}] Код: [{sc}] | Лайків: {likes} | Коментарів в Instagram: {c_count}")
        print(f"  Опис: {caption[:120]}..." if len(caption) > 120 else f"  Опис: {caption}")
        print(f"  Зібрано коментарів: {len(post_comments)}")

        if post_comments.empty:
            print("    └─ (Коментарі відсутні або приховані Instagram)")
        else:
            for c_idx, (_, c_row) in enumerate(post_comments.iterrows(), start=1):
                author = c_row.get("author", "unknown")
                text = clean_xml_text(c_row.get("comment_text", ""))
                is_last = (c_idx == len(post_comments))
                prefix = "    └──" if is_last else "    ├──"
                print(f"{prefix} [@{author}]: {text}")

    print("\n" + "=" * 65)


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
        print("[Помилка] Не вдалося визначити нікнейм. Введіть нікнейм або посилання на профіль (не на пост).")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    print(f"\n[Перевірка] Перевіряємо наявність даних для @{username} у базі PostgreSQL...")

    # 1. Завантажуємо наявні дані з бази для порівняння
    db_online = database.is_postgres_available()
    if db_online:
        db_prof, db_posts, db_comm = database.fetch_profile_from_db(username)
    else:
        db_prof, db_posts, db_comm = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        print("[БД] УВАГА: PostgreSQL не запущено (порт 5433 недоступний) — дані НЕ читаються і НЕ зберігаються в базу (працюємо лише в пам'яті).")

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
        print(f"[БД] У базі знайдено {len(existing_posts_map)} збережених постів для @{username}.")
        print("[Синхронізація] Підключаємося до Instagram для перевірки нових постів та оновлень...")
    elif db_online:
        print(f"[БД] Профіль @{username} у базі відсутній. Починаємо первинне завантаження з Instagram...")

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
            print(f"\n[БД] Увага: не вдалося зберегти в PostgreSQL ({msg}). Дані лишаються в пам'яті.")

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
                                print(f"[Пауза] Оброблено {processed_count} постів. Відпочиваємо {pause} с, щоб не отримати ліміт...")
                                time.sleep(pause)

                            if max_posts is not None and processed_count >= max_posts:
                                break

                            if max_posts is None and not DOWNLOAD_MEDIA and db_complete and consecutive_unchanged >= 10 and len(existing_posts_map) >= 20:
                                break

                        if should_stop and should_stop():
                            print("\n[Зупинка] Збір Instagram зупинено користувачем. Зібране збережено.")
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
                print(f"\n[Instagram API] Мобільний API не відповів: {short_error(mobile_err)}")
                print("[Instagram API] Пробуємо резервний веб-метод...")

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
                    print("\n[Зупинка] Збір Instagram зупинено користувачем. Зібране збережено.")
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
            print(f"\n[Увага] Не вдалося перевірити онлайн-оновлення в Instagram: {e}")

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
            print(f"[БД] Працюємо в автономному режимі: використовуємо збережені дані з бази PostgreSQL ({len(db_posts)} постів).")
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
            print(f"\n[БД] Увага: не вдалося зберегти в PostgreSQL ({msg}). Дані лишаються в пам'яті.")

    # Виводимо детальний звіт синхронізації
    print(f"\n[Синхронізація] Результат перевірки з Instagram для @{username}:")
    print(f"  • Перевірено публікацій: {processed_count}")
    if new_posts_count > 0:
        print(f"  • Нових публікацій додано до бази: {new_posts_count}")
    if updated_posts_count > 0:
        print(f"  • Існуючих публікацій оновлено (змінилися лайки/коментарі/опис): {updated_posts_count}")
    if unchanged_posts_count > 0:
        print(f"  • Без змін (вже актуальні в базі): {unchanged_posts_count}")
    if total_comments + len(new_comm_data) > 0:
        print(f"  • Отримано коментарів: {total_comments + len(new_comm_data)}")
    if new_posts_count == 0 and updated_posts_count == 0 and processed_count > 0:
        print(f"  • Усі перевірені публікації ({processed_count} шт.) в базі даних повністю актуальні.")
    print(f"  • Витрачено часу: {format_duration(time.time() - t_start)}")

    # Отримуємо фінальні актуальні дані з PostgreSQL
    final_prof, final_posts, final_comm = database.fetch_profile_from_db(username)
    if not final_posts.empty:
        if max_posts is not None:
            final_posts = final_posts.head(max_posts)
            valid_scs = set(final_posts["shortcode"])
            final_comm = final_comm[final_comm["shortcode"].isin(valid_scs)] if not final_comm.empty else pd.DataFrame()
        print(f"[Готово] Завантажено {len(final_posts)} актуальних постів з бази даних PostgreSQL.")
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


def ask_and_get_profile():
    """Запитує посилання на профіль та автоматично отримує або синхронізує дані з БД."""
    url = input("Введіть посилання або нікнейм профілю (Instagram або Threads): ").strip()
    platform, _ = parse_profile_input(url)
    if platform is None:
        platform = ask_platform()
    limit_str = input("Скільки постів потрібно? (Натисніть Enter, щоб зібрати ВСІ доступні): ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    return collect_profile(platform, url, max_posts)


def import_comments_from_file(df_comm_existing: pd.DataFrame, df_posts_existing: pd.DataFrame,
                              platform: str = "instagram") -> pd.DataFrame:
    """Імпортує коментарі з файлу CSV, Excel (.xlsx) або JSON без потреби входити в Instagram."""
    print("\n--- ІМПОРТ КОМЕНТАРІВ ІЗ ФАЙЛУ ---")
    file_path = input("Введіть шлях до файлу (.csv, .xlsx або .json): ").strip().strip('"')

    if not os.path.exists(file_path):
        print("[Помилка] Файл не знайдено.")
        return df_comm_existing

    try:
        if file_path.endswith(".csv"):
            raw_df = None
            for enc in ("utf-8-sig", "utf-8", "cp1251", "latin1"):
                try:
                    raw_df = pd.read_csv(file_path, encoding=enc)
                    break
                except Exception:
                    continue
            if raw_df is None:
                print("[Помилка] Не вдалося розпізнати кодування CSV файлу.")
                return df_comm_existing
        elif file_path.endswith((".xlsx", ".xls")):
            raw_df = pd.read_excel(file_path)
        elif file_path.endswith(".json"):
            raw_df = pd.read_json(file_path)
        else:
            print("[Помилка] Підтримуються лише .csv, .xlsx та .json")
            return df_comm_existing

        if raw_df.empty:
            print("[Увага] Обраний файл порожній.")
            return df_comm_existing

        col_map = {}
        for col in raw_df.columns:
            c_low = str(col).lower().strip()
            if c_low in ("shortcode", "post_shortcode", "post", "post_id", "code", "пост"):
                col_map[col] = "shortcode"
            elif c_low in ("author", "username", "user", "owner", "comment_author", "автор", "нікнейм"):
                col_map[col] = "author"
            elif c_low in ("comment_text", "text", "comment", "body", "коментар", "текст"):
                col_map[col] = "comment_text"

        raw_df = raw_df.rename(columns=col_map)

        if "shortcode" not in raw_df.columns:
            fallback_sc = str(df_posts_existing["shortcode"].iloc[0]) if (df_posts_existing is not None and not df_posts_existing.empty) else "Post_1"
            default_post = input(f"Вкажіть код поста для прив'язки коментарів (Enter = {fallback_sc}): ").strip()
            raw_df["shortcode"] = default_post if default_post else fallback_sc

        if "author" not in raw_df.columns:
            raw_df["author"] = "unknown_user"
        if "comment_text" not in raw_df.columns:
            raw_df["comment_text"] = raw_df.iloc[:, -1].astype(str)

        clean_imported = raw_df[["shortcode", "author", "comment_text"]].copy()
        for col in ("shortcode", "author", "comment_text"):
            clean_imported[col] = clean_imported[col].apply(clean_xml_text)

        database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), clean_imported, platform=platform)

        updated_comm = pd.concat([df_comm_existing, clean_imported], ignore_index=True)
        updated_comm = updated_comm.drop_duplicates(subset=["shortcode", "author", "comment_text"], keep="first")
        print(f"[OK] Успішно імпортовано {len(clean_imported)} коментарів!")
        return updated_comm

    except Exception as e:
        print(f"[Помилка імпорту файлу]: {e}")
        return df_comm_existing


def load_demo_data():
    """Тестові дані кав'ярні для швидкої перевірки меню та експорту."""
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
            "post_url": "https://www.instagram.com/p/Post_1/"
        },
        {
            "username": "coffee_lviv",
            "shortcode": "Post_2",
            "post_caption": "Великий розіграш кавового набору! Умови: підписка, лайк та відмітити друга у коментарях через @.",
            "likes": 890,
            "comments_count": 2,
            "post_url": "https://www.instagram.com/p/Post_2/"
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


def _add_picture(doc, path: str, width_cm: float):
    """Вставляє зображення у Word, якщо файл існує (помилки вставки не зупиняють експорт)."""
    from docx.shared import Cm
    if path and os.path.exists(path):
        try:
            doc.add_picture(path, width=Cm(width_cm))
        except Exception:
            pass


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
                fmt: str | None = None, folder: str | None = None) -> list[str]:
    """
    Експорт у Excel (.xlsx з 3 аркушами), CSV, Word (.docx) або PDF (.pdf),
    де фото йде на початку поста (перед посиланням, текстом і коментарями).
    Якщо fmt і folder передані (пакетний режим) — запитань не ставить.
    Повертає список шляхів до створених файлів.
    """
    if fmt is None:
        print("\n--- ОБЕРІТЬ ФОРМАТ ЕКСПОРТУ ---")
        print("1 - Таблиця Excel (.xlsx) та CSV")
        print("2 - Документ Word (.docx) з коментарями під кожним постом (+ фото, якщо завантажені)")
        print("3 - Документ PDF (.pdf)")
        fmt = input("Ваш вибір (1, 2 або 3): ").strip()

    if folder is None:
        folder = input("Введіть шлях до теки (Enter = поточна тека): ").strip().strip('"')
    if not folder:
        folder = "."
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

            for sheet_name in writer.sheets:
                worksheet = writer.sheets[sheet_name]
                for col in worksheet.columns:
                    max_len = max((len(str(cell.value or "")) for cell in col), default=12)
                    col_letter = col[0].column_letter
                    worksheet.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 70)

        prof_csv = os.path.join(folder, f"profiles_{stem}.csv")
        posts_csv = os.path.join(folder, f"posts_{stem}.csv")
        comm_csv = os.path.join(folder, f"comments_{stem}.csv")
        s_prof.to_csv(prof_csv, index=False, encoding="utf-8-sig")
        s_posts.to_csv(posts_csv, index=False, encoding="utf-8-sig")
        s_comm.to_csv(comm_csv, index=False, encoding="utf-8-sig")
        created_files.extend([excel_path, prof_csv, posts_csv, comm_csv])
        print(f"[OK] Таблиці збережено у теку: {os.path.abspath(folder)}")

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
            print(f"[OK] Word-файл збережено: {os.path.abspath(docx_path)}")
        else:
            pdf_path = os.path.join(folder, f"{prefix}_report_{stem}.pdf")
            try:
                from docx2pdf import convert
                convert(docx_path, pdf_path)
                created_files.append(pdf_path)
                print(f"[OK] PDF-файл збережено: {os.path.abspath(pdf_path)}")
            except Exception as e:
                created_files.append(docx_path)
                print(f"[Увага] Не вдалося конвертувати у PDF ({e}). Збережено Word: {os.path.abspath(docx_path)}")

    return created_files


BATCH_PROGRESS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "batch_progress.json")


def _ask_yes_no(question: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    ans = input(f"{question} ({hint}): ").strip().lower()
    if not ans:
        return default
    return ans in ("y", "yes", "т", "так", "д", "1")


def configure_collection_settings():
    """Запитує налаштування швидкості та медіа (діють для всіх наступних збірок)."""
    global MAX_COMMENTS_PER_POST, DOWNLOAD_MEDIA, DOWNLOAD_VIDEOS
    print("\n--- НАЛАШТУВАННЯ ЗБОРУ ---")
    val = input(f"Максимум коментарів під одним постом (зараз {MAX_COMMENTS_PER_POST}, Enter = без змін, менше = швидше): ").strip()
    if val.isdigit() and int(val) > 0:
        MAX_COMMENTS_PER_POST = int(val)
    DOWNLOAD_MEDIA = _ask_yes_no("Завантажувати аватар і фото постів (для відео — обкладинка)?", DOWNLOAD_MEDIA)
    DOWNLOAD_VIDEOS = _ask_yes_no("Завантажувати ще й повні відео (великі файли, значно довше)?", DOWNLOAD_VIDEOS) if DOWNLOAD_MEDIA else False
    print(f"[OK] Коментарів на пост: {MAX_COMMENTS_PER_POST} | Фото: {'так' if DOWNLOAD_MEDIA else 'ні'} | Відео: {'так' if DOWNLOAD_VIDEOS else 'ні'}")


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


def check_instagram_before_batch() -> bool:
    """
    Перед пакетним збором одним запитом перевіряє, чи Instagram зараз приймає сесію.
    Інакше пакет довго стукатиме в заблокований акаунт, лише подовжуючи блокування.
    Повертає False, якщо користувач вирішив пакет не запускати.
    """
    L = get_instaloader_instance()
    if not (CURRENT_SESSION.get("logged_in") or L.context.is_logged_in):
        print("[Сесія] Ви не авторизовані в Instagram: без cookies Instagram віддає мало даних і швидко блокує запити.")
        return True
    print("[Сесія] Перевіряємо, чи Instagram приймає вашу сесію...")
    username, block, detail = probe_instagram_session(L)
    if username:
        print(f"[Сесія] Сесія Instagram @{username} працює.")
        return True
    if block:
        print_instagram_block(block, detail)
    else:
        print(f"[Сесія] Не вдалося перевірити сесію Instagram: {detail}")
    return _ask_yes_no("Все одно запустити пакет?", False)


def run_batch_mode():
    """
    Пакетний режим: список акаунтів обробляється по черзі без запитань,
    прогрес зберігається (після збою можна продовжити), кожен акаунт експортується окремо.
    """
    global AUTO_CONFIRM_LARGE
    print("\n=== ПАКЕТНИЙ РЕЖИМ (кілька акаунтів) ===")
    src = input("Введіть нікнейми/посилання через кому або шлях до .txt файлу (по одному в рядку): ").strip().strip('"')
    raw = ""
    if src and os.path.isfile(src):
        with open(src, "r", encoding="utf-8-sig") as f:
            raw = f.read()
    else:
        raw = src
    tokens = split_account_tokens(raw)
    default_platform = None
    if any(parse_profile_input(t)[0] is None for t in tokens):
        print("Для нікнеймів без посилання потрібно вказати платформу.")
        default_platform = ask_platform()
    accounts = []  # (платформа, нікнейм)
    for token in tokens:
        platform, u = parse_profile_input(token)
        platform = platform or default_platform
        if u and (platform, u) not in accounts:
            accounts.append((platform, u))
    if not accounts:
        print("[Помилка] Не знайдено жодного нікнейму.")
        return

    limit_str = input("Скільки останніх постів брати з кожного акаунту? (Enter = усі): ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    configure_collection_settings()

    print("\nФормат експорту для кожного акаунту: 1 - Excel+CSV, 2 - Word, 3 - PDF, 0 - не експортувати (лише в базу)")
    fmt = input("Ваш вибір (0-3, Enter = 2): ").strip() or "2"
    folder = "."
    if fmt in ("1", "2", "3"):
        folder = input("Тека для файлів (Enter = поточна): ").strip().strip('"') or "."

    progress = _load_batch_progress()
    done = set(progress.get("done", []))
    done_by_fmt = {str(k): set(v) for k, v in (progress.get("done_by_fmt") or {}).items()}
    fmt_done = done_by_fmt.setdefault(fmt, set())

    def _key(acc):
        # Instagram зберігається як раніше (просто нікнейм) — старий прогрес лишається чинним
        return acc[1] if acc[0] == "instagram" else f"{acc[0]}:{acc[1]}"

    def _name(acc):
        return f"@{acc[1]}" + (" (Threads)" if acc[0] == "threads" else "")

    def _persist_progress():
        progress["done"] = sorted(done)
        progress["done_by_fmt"] = {k: sorted(v) for k, v in done_by_fmt.items() if v}
        _save_batch_progress(progress)

    todo = [a for a in accounts if _key(a) not in fmt_done]
    if len(todo) < len(accounts):
        if _ask_yes_no(f"{len(accounts) - len(todo)} акаунтів вже експортовано в цей формат раніше. Пропустити їх?", True):
            pass
        else:
            todo = list(accounts)

    print(f"\n[Пакет] Акаунтів у черзі: {len(todo)}")
    if not database.is_postgres_available():
        print("[БД] УВАГА: PostgreSQL не запущено (порт 5433 недоступний)! Миттєвий експорт із бази та збереження в БД зараз не працюють — запустіть Docker (docker start instagram_postgres).")

    def _may_export_from_db(acc):
        return fmt in ("1", "2", "3") and _key(acc) in done

    # (категорія, текст відповіді Instagram), коли збір з Instagram у цьому пакеті зупинено через блокування
    instagram_stop = None

    def _skipped_by_block(acc):
        return instagram_stop is not None and acc[0] == "instagram" and not _may_export_from_db(acc)

    if any(a[0] == "instagram" and not _may_export_from_db(a) for a in todo):
        if not check_instagram_before_batch():
            print("[Пакет] Пакет не запущено.")
            return

    AUTO_CONFIRM_LARGE = True
    failed = []
    succeeded = []
    blocked_skipped = []
    consecutive_blocks = 0
    started = time.time()
    try:
        for n, acc in enumerate(todo, start=1):
            u = _name(acc)
            if _skipped_by_block(acc):
                blocked_skipped.append(u)
                continue
            print(f"\n=========== [{n}/{len(todo)}] {u} ===========")
            t0 = time.time()
            exported_from_db = False
            CURRENT_SESSION["last_block"] = None
            try:
                # Якщо профіль уже зібраний раніше (наприклад, у іншому форматі) і є в PostgreSQL —
                # експортуємо новий формат миттєво з БД без повторного парсингу й очікувань
                if fmt in ("1", "2", "3") and _key(acc) in done:
                    db_p, db_ps, db_c = database.fetch_profile_from_db(acc[1], platform=acc[0])
                    if db_ps is not None and not db_ps.empty:
                        if max_posts is not None:
                            db_ps = db_ps.head(max_posts)
                            valid_scs = set(db_ps["shortcode"])
                            db_c = db_c[db_c["shortcode"].isin(valid_scs)] if (db_c is not None and not db_c.empty) else pd.DataFrame()
                        print(f"[БД] Миттєвий експорт із PostgreSQL без повторного збору ({len(db_ps)} постів)...")
                        export_data(db_p, db_ps, db_c, fmt=fmt, folder=folder)
                        fmt_done.add(_key(acc))
                        _persist_progress()
                        exported_from_db = True
                        succeeded.append(u)
                        print(f"[Пакет] {u} експортовано з БД за {format_duration(time.time() - t0)}: "
                              f"постів {len(db_ps)}, коментарів {0 if db_c is None else len(db_c)}")
                    elif not database.is_postgres_available():
                        print("[БД] Профіль уже був у batch_progress.json, але PostgreSQL зараз офлайн — неможливо експортувати з бази без повторного збору.")

                if not exported_from_db:
                    df_p, df_ps, df_c = collect_profile(acc[0], acc[1], max_posts)
                    if df_ps is None or df_ps.empty:
                        raise RuntimeError("не отримано жодного поста")
                    if fmt in ("1", "2", "3"):
                        export_data(df_p, df_ps, df_c, fmt=fmt, folder=folder)
                    done.add(_key(acc))
                    fmt_done.add(_key(acc))
                    _persist_progress()
                    succeeded.append(u)
                    print(f"[Пакет] {u} готово за {format_duration(time.time() - t0)}: "
                          f"постів {len(df_ps)}, коментарів {0 if df_c is None else len(df_c)}")
            except KeyboardInterrupt:
                raise
            except Exception as e:
                failed.append(u)
                print(f"[Пакет] {u} пропущено через помилку: {e}")

            if acc[0] == "instagram" and not exported_from_db:
                block = CURRENT_SESSION.get("last_block")
                if not block:
                    consecutive_blocks = 0
                else:
                    consecutive_blocks += 1
                    if block[0] in ("login", "checkpoint"):
                        # Недійсна сесія чи checkpoint самі не минуть — далі пробувати марно
                        instagram_stop = block
                        print("\n[Пакет] Без робочої сесії Instagram решту Instagram-акаунтів пропускаємо.")
                    elif consecutive_blocks >= BATCH_MAX_CONSECUTIVE_BLOCKS:
                        instagram_stop = block
                        print(f"\n[Пакет] Instagram заблокував запити для {consecutive_blocks} акаунтів поспіль. "
                              "Зупиняємо збір з Instagram, щоб не подовжувати блокування.")

            more_work = any(not _skipped_by_block(a) for a in todo[n:])
            if more_work and not exported_from_db:
                pause = random.randint(15, 30)
                print(f"[Пауза] Між акаунтами {pause} с...")
                time.sleep(pause)
    except KeyboardInterrupt:
        print("\n[Пакет] Зупинено користувачем. Прогрес збережено — під час наступного запуску можна продовжити.")
    finally:
        AUTO_CONFIRM_LARGE = False

    print(f"\n[Пакет] Завершено за {format_duration(time.time() - started)}. Успішно в цьому запуску: {len(succeeded)}/{len(todo)}.")
    if len(todo) < len(accounts):
        print(f"[Пакет] Ще {len(accounts) - len(todo)} акаунтів експортовано в цей формат раніше — їх пропущено.")
    if failed:
        print(f"[Пакет] З помилкою: {', '.join(failed)} — під час наступного запуску пакет повторить лише їх.")
    if blocked_skipped:
        print(f"[Пакет] Не оброблено через блокування Instagram: {', '.join(blocked_skipped)}.")
    if instagram_stop:
        when = {
            "login": "після того, як введете новий sessionid",
            "checkpoint": "після того, як підтвердите вхід в Instagram",
        }.get(instagram_stop[0], "через кілька годин")
        print(f"[Пакет] Запустіть пакет повторно {when} — він продовжить з необроблених акаунтів.")


def load_profile_from_db_cli():
    """Завантажує збережений профіль безпосередньо з PostgreSQL без мережевих запитів."""
    if not database.is_postgres_available():
        print("\n[БД] PostgreSQL не запущено (порт 5433 недоступний). Спочатку запустіть Docker-контейнер.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    profiles = database.list_profiles("all")
    if not profiles:
        print("\n[БД] У базі PostgreSQL поки немає збережених профілів.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    print("\n--- ЗБЕРЕЖЕНІ ПРОФІЛІ У POSTGRESQL ---")
    for i, p in enumerate(profiles, 1):
        plat_tag = "Threads" if p["platform"] == "threads" else "IG"
        print(f"{i:>3}. [{plat_tag}] @{p['username']} — постів: {p['stored_posts']}, коментарів: {p['stored_comments']}")
    ans = input("Введіть номер або нікнейм (Enter = скасувати): ").strip()
    if not ans:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    chosen = None
    if ans.isdigit() and 1 <= int(ans) <= len(profiles):
        chosen = profiles[int(ans) - 1]
    else:
        clean = ans.lstrip("@").lower()
        chosen = next((p for p in profiles if p["username"].lower() == clean), None)
    if not chosen:
        print("[Помилка] Профіль не знайдено.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    return database.fetch_profile_from_db(chosen["username"], platform=chosen["platform"])


def _analysis_texts(df_posts: pd.DataFrame, df_comm: pd.DataFrame, source: str) -> list[str]:
    """Збирає тексти для аналізу: коментарі (c), описи постів (p) або все разом (a)."""
    texts = []
    if source in ("c", "a") and df_comm is not None and not df_comm.empty:
        texts += df_comm["comment_text"].fillna("").astype(str).tolist()
    if source in ("p", "a") and df_posts is not None and not df_posts.empty:
        texts += df_posts["post_caption"].fillna("").astype(str).tolist()
    return [t for t in texts if t.strip()]


def run_linguistic_analysis(df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Етап 4: частоти лем, біграми, @згадки та хмара слів."""
    src = input("Що аналізувати? c - коментарі, p - описи постів, a - все (Enter = c): ").strip().lower() or "c"
    texts = _analysis_texts(df_posts, df_comm, src if src in ("c", "p", "a") else "c")
    if not texts:
        print("\n[Немає текстів для аналізу. Спершу зберіть профіль або імпортуйте коментарі.]")
        return

    print(f"\n--- ЛІНГВІСТИЧНИЙ АНАЛІЗ ({len(texts)} текстів) ---")
    words = nlp_engine.get_word_frequencies(texts, top_n=25)
    print("\nТоп-25 лем (початкових форм слів):")
    for i, (w, c) in enumerate(words, 1):
        print(f"{i:>3}. {w:<22} {c}")

    bigrams = nlp_engine.get_bigram_frequencies(texts, top_n=15)
    print("\nТоп-15 словосполучень (біграм):")
    for i, (b, c) in enumerate(bigrams, 1):
        print(f"{i:>3}. {b:<30} {c}")

    mentions = pd.Series([m for t in texts for m in nlp_engine.extract_mentions(t)]).value_counts().head(10)
    if not mentions.empty:
        print("\nНайчастіше згадувані акаунти (@):")
        for name, c in mentions.items():
            print(f"  @{name:<25} {c}")

    if _ask_yes_no("Створити хмару слів (PNG)?", default=True):
        folder = input("Тека для картинки (Enter = поточна): ").strip().strip('"') or "."
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            print(f"Не вдалося використати теку «{folder}»: {e}")
            return
        path = nlp_engine.generate_wordcloud(dict(nlp_engine.get_word_frequencies(texts, top_n=100)),
                                             os.path.join(folder, "wordcloud.png"))
        print(f"Хмару слів збережено: {os.path.abspath(path)}" if path else "Не вдалося створити хмару слів.")


def run_bm25_search(df_comm: pd.DataFrame):
    """Етап 5: ранжований пошук коментарів за Okapi BM25."""
    if df_comm is None or df_comm.empty:
        print("\n[Коментарів у пам'яті немає — шукати ніде.]")
        return
    print(f"\n--- ПОШУК OKAPI BM25 (корпус: {len(df_comm)} коментарів) ---")
    engine = nlp_engine.BM25Search(df_comm)
    while True:
        query = input("Пошуковий запит (Enter = повернутись у меню): ").strip()
        if not query:
            return
        res = engine.search(query, top_k=15)
        if res.empty:
            print("Нічого не знайдено.")
            continue
        cols = [c for c in ("bm25_score", "author", "comment_text", "shortcode") if c in res.columns]
        print_clean_table(res[cols])


def main():
    print("=== КОНСОЛЬНИЙ ПАРСЕР INSTAGRAM / THREADS ===")

    # Перевірка наявності підключення до Docker
    db_stats = database.get_db_stats()
    if db_stats["connected"]:
        print(f"[БД] PostgreSQL у Docker підключено (порт 5433). Збережено: {db_stats['profiles']} проф., {db_stats['posts']} постів.")
    else:
        print("[БД] Docker офлайн — дані зберігаються в оперативній пам'яті (Pandas).")

    # Ініціалізація сесії та перевірка збережених cookies
    get_instaloader_instance()

    df_prof, df_posts, df_comm = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    while True:
        auth_status = f"🟢 Авторизовано (@{CURRENT_SESSION['username']})" if CURRENT_SESSION.get("logged_in") else "⚪ Анонімно (без cookies)"
        db_line = "🟢 PostgreSQL онлайн (порт 5433)" if database.is_postgres_available() else "🔴 PostgreSQL офлайн (не запущено — docker start instagram_postgres)"
        print("\nЯк почати роботу?")
        print(f"Поточний статус Instagram: {auth_status}")
        print(f"Статус БД: {db_line}")
        print("1 - Ввести посилання на профіль Instagram або Threads (парсинг постів та коментарів)")
        print("2 - Авторизація через cookies (sessionid) або файл сесії [перед збором даних]")
        print("3 - Завантажити готові тестові дані (без очікування)")
        print("4 - Пакетний режим: кілька акаунтів по черзі")
        print("5 - Налаштування збору (ліміт коментарів, фото/відео)")
        print("6 - Вхід у Threads (відкриє вікно браузера) [потрібен для повного збору Threads]")
        print("7 - Відкрити профіль із бази PostgreSQL (без парсингу)")
        start_choice = input("Ваш вибір (1-7): ").strip()

        if start_choice == "1":
            df_prof, df_posts, df_comm = ask_and_get_profile()
            break
        elif start_choice == "4":
            run_batch_mode()
        elif start_choice == "5":
            configure_collection_settings()
        elif start_choice == "6":
            threads_parser.login_threads_via_browser()
        elif start_choice == "7":
            df_prof, df_posts, df_comm = load_profile_from_db_cli()
            if not df_prof.empty or not df_posts.empty:
                break
        elif start_choice == "2":
            login_via_cookie()
        elif start_choice == "3":
            df_prof, df_posts, df_comm = load_demo_data()
            break
        else:
            print("Будь ласка, оберіть число від 1 до 7.")

    while True:
        p_len = len(df_prof) if df_prof is not None else 0
        posts_len = len(df_posts) if df_posts is not None else 0
        comm_len = len(df_comm) if df_comm is not None else 0

        auth_status = f"🟢 Авторизовано (@{CURRENT_SESSION['username']})" if CURRENT_SESSION.get("logged_in") else "⚪ Анонімно (без cookies)"
        db_line = "🟢 PostgreSQL онлайн (порт 5433)" if database.is_postgres_available() else "🔴 PostgreSQL офлайн (не запущено — docker start instagram_postgres)"
        print("\n================ ГОЛОВНЕ МЕНЮ ================")
        print(f"Статус Instagram: {auth_status}")
        print(f"Статус БД: {db_line}")
        print(f"У пам'яті: Профілів ({p_len}), Постів ({posts_len}), Коментарів ({comm_len})")
        print("1 - Вивести таблицю з коментарями")
        print("2 - Вивести таблицю з даними профілю та описом (біо)")
        print("3 - Вивести таблицю з постами та описами постів")
        print("4 - Вивести пости разом із їхніми коментарями")
        print("5 - Експорт у файл (вибір формату та теки)")
        print("6 - Зібрати інший профіль (з автоматичною перевіркою БД)")
        print("7 - Імпортувати коментарі з файлу (CSV / Excel / JSON) без входу в акаунт")
        print("8 - Авторизація через cookies (sessionid) або файл сесії [опціонально]")
        print("9 - Пакетний режим: кілька акаунтів по черзі")
        print("10 - Налаштування збору (ліміт коментарів, фото/відео)")
        print("11 - Вхід у Threads (відкриє вікно браузера)")
        print("12 - Лінгвістичний аналіз (леми, біграми, @згадки, хмара слів)")
        print("13 - Пошук по коментарях (Okapi BM25)")
        print("14 - Відкрити профіль із бази PostgreSQL")
        print("0 - Вихід")

        choice = input("Оберіть дію (0-14): ").strip()

        if choice == "12":
            run_linguistic_analysis(df_posts, df_comm)
        elif choice == "13":
            run_bm25_search(df_comm)
        elif choice == "14":
            new_p, new_ps, new_c = load_profile_from_db_cli()
            if not new_p.empty or not new_ps.empty:
                df_prof, df_posts, df_comm = new_p, new_ps, new_c
        elif choice == "11":
            threads_parser.login_threads_via_browser()
        elif choice == "9":
            run_batch_mode()
        elif choice == "10":
            configure_collection_settings()
        elif choice == "1":
            print("\n--- ТАБЛИЦЯ КОМЕНТАРІВ ---")
            if df_comm is None or df_comm.empty:
                print("\n[Коментарів у пам'яті поки немає].")
                if _is_threads_profile(df_prof):
                    print("Для Threads відповіді збираються разом із постами: під цими постами відповідей немає "
                          "або їх не вдалося отримати (без входу Threads віддає не все).\n")
                elif CURRENT_SESSION.get("logged_in") and df_posts is not None and not df_posts.empty:
                    ask_c = input("Бажаєте зараз завантажити коментарі для відкритих постів через підключену сесію? (y/n): ").strip().lower()
                    if ask_c in ("y", "yes", "так", "т", "1"):
                        df_comm = sync_comments_for_current_posts(df_posts, df_comm)
                else:
                    print("Для отримання коментарів авторизуйтесь через cookies (пункт 8) або імпортуйте їх з файлу (пункт 7).\n")
            else:
                print_clean_table(df_comm)
        elif choice == "2":
            print("\n--- ТАБЛИЦЯ ДАНИХ ПРОФІЛЮ ---")
            print_clean_table(df_prof)
        elif choice == "3":
            print("\n--- ТАБЛИЦЯ ПОСТІВ ---")
            print_clean_table(df_posts)
        elif choice == "4":
            print_posts_with_comments(df_posts, df_comm)
        elif choice == "5":
            export_data(df_prof, df_posts, df_comm)
        elif choice == "6":
            df_prof, df_posts, df_comm = ask_and_get_profile()
        elif choice == "7":
            df_comm = import_comments_from_file(
                df_comm, df_posts, platform="threads" if _is_threads_profile(df_prof) else "instagram")
        elif choice == "8":
            success = login_via_cookie()
            if success and df_posts is not None and not df_posts.empty and not _is_threads_profile(df_prof):
                ask_c = input(f"Бажаєте зараз завантажити коментарі для відкритого профілю ({len(df_posts)} постів)? (y/n): ").strip().lower()
                if ask_c in ("y", "yes", "так", "т", "1"):
                    df_comm = sync_comments_for_current_posts(df_posts, df_comm)
        elif choice == "0":
            print("\nРоботу завершено.")
            break
        else:
            print("Невірний вибір, спробуйте ще раз.")


if __name__ == "__main__":
    main()
