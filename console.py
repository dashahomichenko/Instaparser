"""
Instaparser, console version: the same collection and analysis as the desktop app, in a numbered menu.

    py -3.12 console.py

It uses the same core/ as the app (collecting, database, text analysis, BM25, OSINT, giveaway),
so a fix in core/ reaches both versions. Only the menu and the questions it asks live here.
"""
import html
import os
import random
import re
import sys
import time
from collections import Counter
from datetime import datetime

import instaloader
import networkx as nx
import pandas as pd

from core import database, giveaway, nlp_engine, scraper, threads_parser
from core.scraper import (  # noqa: F401  (the menu below uses these by name)
    _analysis_texts,
    _is_threads_profile,
    _load_batch_progress,
    _sanitize_df_for_excel,
    _save_batch_progress,
    clean_xml_text,
    collect_profile,
    export_data,
    extract_public_comments_fallback,
    fetch_comments_by_shortcode,
    find_existing_export,
    format_duration,
    get_instaloader_instance,
    group_comments,
    load_demo_data,
    parse_profile_input,
    print_instagram_block,
    probe_instagram_session,
    render_progress_bar,
    reset_instagram_auth,
    save_cached_session,
    short_error,
    split_account_tokens,
)


# ---------------------------------------------------------------- big profiles: ask in the console
def ask_large_download(requested: int | None, available: int) -> int | None:
    """
    Якщо кількість постів до завантаження завелика — просить підтвердження.
    'n' -> користувач вводить інше число. Повертає (можливо нове) max_posts; None = усі.
    """
    if AUTO_CONFIRM_LARGE:
        return requested
    while True:
        target = min(requested, available) if requested else available
        if target <= scraper.LARGE_DOWNLOAD_THRESHOLD:
            return requested
        print(f"\nЦе багато постів: {target}. Збір буде довгим, Instagram може заблокувати запити.")
        ans = input(f"Завантажити всі {target}? y/n: ").strip().lower()
        if ans in ("y", "yes", "т", "так", "д"):
            return requested
        new_val = input(f"Скільки постів тоді? Enter = {scraper.LARGE_DOWNLOAD_THRESHOLD}: ").strip()
        if not new_val:
            return scraper.LARGE_DOWNLOAD_THRESHOLD
        if new_val.isdigit() and int(new_val) > 0:
            requested = int(new_val)
        else:
            print("Введіть додатне ціле число.")


scraper.LARGE_DOWNLOAD_ASK = ask_large_download


# ---------------------------------------------------------------- graphs as HTML pages (PyVis)
def save_graph_html(G: nx.Graph, path: str, title: str = "", max_nodes: int = 300) -> tuple[str, int]:
    """
    Зберігає граф як інтерактивну сторінку (vis.js вбудовано, працює без інтернету).
    Якщо вузлів забагато, лишає max_nodes найзв'язаніших. Повертає (шлях, скільки вузлів показано).
    """
    from pyvis.network import Network

    H = G
    if G.number_of_nodes() > max_nodes:
        keep = sorted(G.nodes, key=lambda n: (-G.degree(n, weight="weight"), str(n)))[:max_nodes]
        H = G.subgraph(keep).copy()
    net = Network(height="92vh", width="100%", directed=H.is_directed(), bgcolor="#201c25",
                  font_color="#d5d3d6", cdn_resources="in_line")
    for n, d in H.nodes(data=True):
        net.add_node(str(n), label=d.get("label", str(n)), title=d.get("title", str(n)), color=d.get("color"),
                     size=d.get("size", 12), shape=d.get("shape", "dot"))
    for a, b, d in H.edges(data=True):
        w = d.get("weight", 1)
        net.add_edge(str(a), str(b), value=w, title=str(w), color="#5d5566")
    net.barnes_hut(gravity=-6000, spring_length=140)
    page = net.generate_html(notebook=False)
    if title:  # заголовок сторінки та підпис над графом
        safe = html.escape(title)
        page = page.replace("<head>", f"<head>\n<title>{safe}</title>", 1).replace(
            "<body>", f'<body style="margin:0;background:#201c25;font-family:sans-serif">\n'
                      f'<div style="color:#d5d3d6;padding:10px 14px;font-size:15px">{safe}</div>', 1)
    with open(path, "w", encoding="utf-8") as f:  # pyvis.write_html пише в кодуванні Windows і падає на кирилиці
        f.write(page)
    return path, H.number_of_nodes()


# ---------------------------------------------------------------- Threads sign-in from the console
def login_threads_via_browser(timeout_s: int = 300) -> bool:
    """
    Відкриває вікно браузера на сторінці входу Threads. Користувач входить сам (програма
    не бачить і не зберігає пароль). Вхід визначається автоматично; Enter — завершити раніше.
    Сесія лишається в браузерному профілі.
    """
    try:
        sync_playwright = threads_parser._import_playwright()
        print("\n--- ВХІД У THREADS ---")
        print("Зараз відкриється браузер. Увійдіть через Instagram.")
        print("Якщо Threads покаже кнопку «Продовжити як ...», натисніть її.")
        print("Вікно закриється само. Enter = завершити раніше.")
        logged = False
        with sync_playwright() as pw:
            ctx = threads_parser._launch_context(pw, headless=False)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto("https://www.threads.com/login", wait_until="domcontentloaded")
                deadline = time.time() + timeout_s
                while time.time() < deadline:
                    if threads_parser._is_logged_in(ctx):
                        page.wait_for_timeout(3000)  # даємо сторінці дописати всі cookies
                        break
                    if threads_parser._enter_pressed():
                        break
                    try:
                        page.wait_for_timeout(1000)
                    except Exception:
                        break  # вікно закрито вручну
                logged = threads_parser._is_logged_in(ctx)
            except Exception as e:
                print(f"Під час входу сталася помилка: {e}")
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except RuntimeError as e:
        print(f"{e}")
        return False
    if logged:
        print("Вхід у Threads збережено. Тепер можна збирати всі пости та відповіді.")
    else:
        print("Вхід не знайдено. Спробуйте ще раз.")
    return logged


# ---------------------------------------------------------------- the menu and its steps
# У пакетному режимі не ставимо запитань про "забагато постів"
AUTO_CONFIRM_LARGE = False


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
    if scraper.CURRENT_SESSION.get("logged_in"):
        print(f"\nВи вже підключені як @{scraper.CURRENT_SESSION.get('username')}.")
        print("1 - Ввести новий sessionid")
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
        print("1 - Ввести sessionid з браузера")
        print("2 - Завантажити готовий файл сесії Instaloader")
        print("0 - Повернутися назад\n")

        auth_choice = input("Ваш вибір (0-2): ").strip()
    L = get_instaloader_instance()

    if auth_choice == "1":
        print("\nЯк знайти sessionid:")
        print("  1. Відкрийте instagram.com, де ви вже увійшли.")
        print("  2. Натисніть F12 і відкрийте Application -> Cookies.")
        print("  3. Скопіюйте значення sessionid.\n")

        raw_cookie = input("Вставте sessionid, Enter = скасувати: ").strip().strip('"').strip("'")
        if not raw_cookie:
            print("Авторизацію скасовано.")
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
            print("Не знайдено параметра sessionid у введених даних.")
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
                scraper.CURRENT_SESSION["logged_in"] = True
                scraper.CURRENT_SESSION["username"] = username
                save_cached_session(L, username)
                print(f"Успішно підключено сесію Instagram для акаунта @{username}!")
                print("  🔒 Сесію збережено: вона діятиме автоматично при наступних запусках.\n")
                return True
            else:
                # Нікнейм не підтверджено — не вигадуємо його і не зберігаємо на диск
                display_name = f"невідомий (id {ds_user_id})" if ds_user_id else "невідомий"
                scraper.CURRENT_SESSION["logged_in"] = True
                scraper.CURRENT_SESSION["username"] = display_name
                save_cached_session(L, None)
                print(f"Кукі встановлено, але Instagram не підтвердив сесію ({display_name}).")
                if block:
                    print_instagram_block(block, detail)
                else:
                    print(f"  Відповідь Instagram: {detail}")
                print("  Якщо збір не працює — увійдіть в Instagram у браузері заново і введіть новий sessionid.\n")
                return True
        except Exception as e:
            print(f"Помилка підключення sessionid: {e}\n")
            return False

    elif auth_choice == "2":
        username = input("Введіть нікнейм профілю для сесії: ").strip()
        filename = input("Шлях до файлу сесії: ").strip().strip('"')
        try:
            reset_instagram_auth(L)
            if filename and os.path.exists(filename):
                L.load_session_from_file(username, filename)
            else:
                L.load_session_from_file(username)
            L.context.username = username
            scraper.CURRENT_SESSION["logged_in"] = True
            scraper.CURRENT_SESSION["username"] = username
            save_cached_session(L, username)
            print(f"Успішно завантажено файл сесії для @{username}!\n")
            return True
        except Exception as e:
            print(f"Помилка файлу сесії: {e}\n")
            return False

    return False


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
        print("Немає завантажених постів для збору коментарів.")
        return df_comm_existing

    L = get_instaloader_instance()
    if not (scraper.CURRENT_SESSION.get("logged_in") or L.context.is_logged_in):
        print("Для збору коментарів спочатку підключіть кукі через пункт 8.")
        return df_comm_existing

    print(f"\nПочинаємо збір коментарів для {len(df_posts)} публікацій...")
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
        print(f"Успішно завантажено {len(new_comms)} коментарів та збережено в PostgreSQL!\n")
        return updated_comm
    else:
        print("Не вдалося отримати коментарі.\n")
        return df_comm_existing


def ask_platform() -> str:
    ans = input("Платформа: 1 - Instagram, 2 - Threads. Enter = Instagram: ").strip().lower()
    return "threads" if ans in ("2", "t", "threads", "тредс") else "instagram"


def print_clean_table(df: pd.DataFrame, max_col_width: int = 42):
    """
    Красиво та рівно виводить таблицю з рамками в консоль.
    Повністю захищена від помилок TypeError з float/NaN/None.
    """
    if df is None or df.empty:
        print("\nДаних поки немає\n")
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
        print("\nПости відсутні\n")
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

        print(f"\nПОСТ #{idx} · {sc} · лайків: {likes} · коментарів: {c_count}")
        print(f"  Опис: {caption[:120]}..." if len(caption) > 120 else f"  Опис: {caption}")
        print(f"  Зібрано коментарів: {len(post_comments)}")

        if post_comments.empty:
            print("    └─ коментарів немає")
        else:
            for c_idx, (_, c_row) in enumerate(post_comments.iterrows(), start=1):
                author = c_row.get("author", "unknown")
                text = clean_xml_text(c_row.get("comment_text", ""))
                is_last = (c_idx == len(post_comments))
                prefix = "    └──" if is_last else "    ├──"
                print(f"{prefix} @{author}: {text}")

    print("\n" + "=" * 65)


def ask_and_get_profile():
    """Запитує посилання на профіль та автоматично отримує або синхронізує дані з БД."""
    url = input("Посилання або нікнейм профілю: ").strip()
    platform, _ = parse_profile_input(url)
    if platform is None:
        platform = ask_platform()
    limit_str = input("Скільки постів зібрати? Enter = усі: ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    return collect_profile(platform, url, max_posts)


def import_comments_from_file(df_comm_existing: pd.DataFrame, df_posts_existing: pd.DataFrame,
                              platform: str = "instagram") -> pd.DataFrame:
    """Імпортує коментарі з файлу CSV, Excel (.xlsx) або JSON без потреби входити в Instagram."""
    print("\n--- ІМПОРТ КОМЕНТАРІВ ІЗ ФАЙЛУ ---")
    file_path = input("Шлях до файлу .csv, .xlsx або .json: ").strip().strip('"')

    if not os.path.exists(file_path):
        print("Файл не знайдено.")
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
                print("Не вдалося розпізнати кодування CSV файлу.")
                return df_comm_existing
        elif file_path.endswith((".xlsx", ".xls")):
            raw_df = pd.read_excel(file_path)
        elif file_path.endswith(".json"):
            raw_df = pd.read_json(file_path)
        else:
            print("Підтримуються лише .csv, .xlsx та .json")
            return df_comm_existing

        if raw_df.empty:
            print("Обраний файл порожній.")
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
            default_post = input(f"Код поста для цих коментарів, Enter = {fallback_sc}: ").strip()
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
        print(f"Успішно імпортовано {len(clean_imported)} коментарів!")
        return updated_comm

    except Exception as e:
        print(f"Помилка імпорту файлу: {e}")
        return df_comm_existing


def _ask_yes_no(question: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    ans = input(f"{question} {hint}: ").strip().lower()
    if not ans:
        return default
    return ans in ("y", "yes", "т", "так", "д", "1")


def configure_collection_settings():
    """Запитує налаштування швидкості та медіа (діють для всіх наступних збірок)."""
    print("\n--- НАЛАШТУВАННЯ ЗБОРУ ---")
    val = input(f"Коментарів на пост, зараз {scraper.MAX_COMMENTS_PER_POST}. Enter = залишити: ").strip()
    if val.isdigit() and int(val) > 0:
        scraper.MAX_COMMENTS_PER_POST = int(val)
    scraper.DOWNLOAD_MEDIA = _ask_yes_no("Завантажувати аватар і фото постів (для відео — обкладинка)?", scraper.DOWNLOAD_MEDIA)
    scraper.DOWNLOAD_VIDEOS = _ask_yes_no("Завантажувати ще й повні відео (великі файли, значно довше)?", scraper.DOWNLOAD_VIDEOS) if scraper.DOWNLOAD_MEDIA else False
    print(f"Коментарів на пост: {scraper.MAX_COMMENTS_PER_POST} | Фото: {'так' if scraper.DOWNLOAD_MEDIA else 'ні'} | Відео: {'так' if scraper.DOWNLOAD_VIDEOS else 'ні'}")


def check_instagram_before_batch() -> bool:
    """
    Перед пакетним збором одним запитом перевіряє, чи Instagram зараз приймає сесію.
    Інакше пакет довго стукатиме в заблокований акаунт, лише подовжуючи блокування.
    Повертає False, якщо користувач вирішив пакет не запускати.
    """
    L = get_instaloader_instance()
    if not (scraper.CURRENT_SESSION.get("logged_in") or L.context.is_logged_in):
        print("Ви не авторизовані в Instagram: без cookies Instagram віддає мало даних і швидко блокує запити.")
        return True
    print("Перевіряємо, чи Instagram приймає вашу сесію...")
    username, block, detail = probe_instagram_session(L)
    if username:
        print(f"Сесія Instagram @{username} працює.")
        return True
    if block:
        print_instagram_block(block, detail)
    else:
        print(f"Не вдалося перевірити сесію Instagram: {detail}")
    return _ask_yes_no("Все одно запустити пакет?", False)


def run_batch_mode():
    """
    Пакетний режим: список акаунтів обробляється по черзі без запитань,
    прогрес зберігається (після збою можна продовжити), кожен акаунт експортується окремо.
    """
    global AUTO_CONFIRM_LARGE
    print("\n=== ПАКЕТНИЙ РЕЖИМ ===")
    src = input("Нікнейми через кому або шлях до .txt файлу: ").strip().strip('"')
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
        print("Не знайдено жодного нікнейму.")
        return

    limit_str = input("Скільки постів з кожного акаунту? Enter = усі: ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    configure_collection_settings()

    print("\nФормат файлів: 1 - Excel + CSV, 2 - Word, 3 - PDF, 0 - без файлів")
    fmt = input("Ваш вибір, Enter = 2: ").strip() or "2"
    folder = "."
    if fmt in ("1", "2", "3"):
        folder = input("Тека для файлів, Enter = поточна: ").strip().strip('"') or "."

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

    # Акаунти, уже зібрані/експортовані раніше: повторно з Instagram їх не збираємо.
    # Пропускаємо лише ті, чий звіт у цьому форматі вже лежить у вибраній теці;
    # решту експортуємо в теку з PostgreSQL без запитів до Instagram.
    previous = [a for a in accounts if _key(a) in fmt_done]
    in_folder = [a for a in previous if find_existing_export(folder, a[0], a[1], fmt)]
    skip_previous = False
    if previous:
        if fmt in ("1", "2", "3"):
            missing = len(previous) - len(in_folder)
            question = (f"{len(previous)} акаунтів уже експортовано в цей формат раніше "
                        f"({len(in_folder)} з них уже є в цій теці"
                        + (f", {missing} буде збережено в теку з бази без повторного збору" if missing else "")
                        + "). Не збирати їх повторно?")
        else:
            question = f"{len(previous)} акаунтів уже збережено в базу раніше. Пропустити їх?"
        skip_previous = _ask_yes_no(question, True)
    already_done = (in_folder if fmt in ("1", "2", "3") else previous) if skip_previous else []
    todo = [a for a in accounts if a not in already_done]
    from_db_only = set(_key(a) for a in previous) if skip_previous else set()

    print(f"\nАкаунтів у черзі: {len(todo)}")
    if not database.is_postgres_available():
        print("PostgreSQL не запущено, тому дані не зберігаються в базу.")

    def _may_export_from_db(acc):
        return fmt in ("1", "2", "3") and (_key(acc) in done or _key(acc) in from_db_only)

    # (категорія, текст відповіді Instagram), коли збір з Instagram у цьому пакеті зупинено через блокування
    instagram_stop = None

    def _skipped_by_block(acc):
        return instagram_stop is not None and acc[0] == "instagram" and not _may_export_from_db(acc)

    if any(a[0] == "instagram" and not _may_export_from_db(a) for a in todo):
        if not check_instagram_before_batch():
            print("Пакет не запущено.")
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
            scraper.CURRENT_SESSION["last_block"] = None
            try:
                # Якщо профіль уже зібраний раніше (наприклад, у іншому форматі) і є в PostgreSQL —
                # експортуємо новий формат миттєво з БД без повторного парсингу й очікувань
                if _may_export_from_db(acc):
                    db_p, db_ps, db_c = database.fetch_profile_from_db(acc[1], platform=acc[0])
                    if db_ps is not None and not db_ps.empty:
                        if max_posts is not None:
                            db_ps = db_ps.head(max_posts)
                            valid_scs = set(db_ps["shortcode"])
                            db_c = db_c[db_c["shortcode"].isin(valid_scs)] if (db_c is not None and not db_c.empty) else pd.DataFrame()
                        print(f"Беремо {len(db_ps)} постів із бази, без нового збору...")
                        export_data(db_p, db_ps, db_c, fmt=fmt, folder=folder)
                        fmt_done.add(_key(acc))
                        _persist_progress()
                        exported_from_db = True
                        succeeded.append(u)
                        print(f"{u} експортовано з БД за {format_duration(time.time() - t0)}: "
                              f"постів {len(db_ps)}, коментарів {0 if db_c is None else len(db_c)}")
                    elif not database.is_postgres_available():
                        print("Профіль уже збирали, але база вимкнена, тож збираємо заново.")
                    else:
                        print("Профілю немає в базі — збираємо його з Instagram заново.")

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
                    print(f"{u} готово за {format_duration(time.time() - t0)}: "
                          f"постів {len(df_ps)}, коментарів {0 if df_c is None else len(df_c)}")
            except KeyboardInterrupt:
                raise
            except Exception as e:
                failed.append(u)
                print(f"{u} пропущено через помилку: {e}")

            if acc[0] == "instagram" and not exported_from_db:
                block = scraper.CURRENT_SESSION.get("last_block")
                if not block:
                    consecutive_blocks = 0
                else:
                    consecutive_blocks += 1
                    if block[0] in ("login", "checkpoint"):
                        # Недійсна сесія чи checkpoint самі не минуть — далі пробувати марно
                        instagram_stop = block
                        print("\nБез робочої сесії Instagram решту Instagram-акаунтів пропускаємо.")
                    elif consecutive_blocks >= scraper.BATCH_MAX_CONSECUTIVE_BLOCKS:
                        instagram_stop = block
                        print(f"\nInstagram заблокував {consecutive_blocks} акаунти поспіль, зупиняємо збір.")

            more_work = any(not _skipped_by_block(a) for a in todo[n:])
            if more_work and not exported_from_db:
                pause = random.randint(15, 30)
                print(f"Між акаунтами {pause} с...")
                time.sleep(pause)
    except KeyboardInterrupt:
        print("\nЗупинено користувачем. Прогрес збережено — під час наступного запуску можна продовжити.")
    finally:
        AUTO_CONFIRM_LARGE = False

    print(f"\nЗавершено за {format_duration(time.time() - started)}. Успішно в цьому запуску: {len(succeeded)}/{len(todo)}.")
    if already_done:
        where = "їхні файли вже є в цій теці" if fmt in ("1", "2", "3") else "вони вже є в базі"
        print(f"Ще {len(already_done)} акаунтів пропущено — {where}.")
    if failed:
        print(f"З помилкою: {', '.join(failed)} — під час наступного запуску пакет повторить лише їх.")
    if blocked_skipped:
        print(f"Не оброблено через блокування Instagram: {', '.join(blocked_skipped)}.")
    if instagram_stop:
        when = {
            "login": "після того, як введете новий sessionid",
            "checkpoint": "після того, як підтвердите вхід в Instagram",
        }.get(instagram_stop[0], "через кілька годин")
        print(f"Запустіть пакет повторно {when} — він продовжить з необроблених акаунтів.")


def load_profile_from_db_cli():
    """Завантажує збережений профіль безпосередньо з PostgreSQL без мережевих запитів."""
    if not database.is_postgres_available():
        print("\nPostgreSQL не запущено. Спочатку запустіть базу.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    profiles = database.list_profiles("all")
    if not profiles:
        print("\nУ базі PostgreSQL поки немає збережених профілів.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    print("\n--- ЗБЕРЕЖЕНІ ПРОФІЛІ У POSTGRESQL ---")
    for i, p in enumerate(profiles, 1):
        plat_tag = "Threads" if p["platform"] == "threads" else "IG"
        print(f"{i:>3}. @{p['username']} · {plat_tag} · постів: {p['stored_posts']}, коментарів: {p['stored_comments']}")
    ans = input("Номер або нікнейм, Enter = скасувати: ").strip()
    if not ans:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    chosen = None
    if ans.isdigit() and 1 <= int(ans) <= len(profiles):
        chosen = profiles[int(ans) - 1]
    else:
        clean = ans.lstrip("@").lower()
        chosen = next((p for p in profiles if p["username"].lower() == clean), None)
    if not chosen:
        print("Профіль не знайдено.")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    return database.fetch_profile_from_db(chosen["username"], platform=chosen["platform"])


def run_linguistic_analysis(df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Етап 4: частоти лем, біграми, @згадки та хмара слів."""
    src = input("Що аналізувати? c - коментарі, p - описи постів, a - все. Enter = c: ").strip().lower() or "c"
    texts = _analysis_texts(df_posts, df_comm, src if src in ("c", "p", "a") else "c")
    if not texts:
        print("\nНемає текстів для аналізу. Спершу зберіть профіль або імпортуйте коментарі.")
        return

    print(f"\n--- АНАЛІЗ ТЕКСТУ · {len(texts)} текстів ---")
    words = nlp_engine.get_word_frequencies(texts, top_n=25)
    print("\nТоп-25 слів:")
    for i, (w, c) in enumerate(words, 1):
        print(f"{i:>3}. {w:<22} {c}")

    bigrams = nlp_engine.get_bigram_frequencies(texts, top_n=15)
    print("\nТоп-15 пар слів:")
    for i, (b, c) in enumerate(bigrams, 1):
        print(f"{i:>3}. {b:<30} {c}")

    mentions = pd.Series([m for t in texts for m in nlp_engine.extract_mentions(t)]).value_counts().head(10)
    if not mentions.empty:
        print("\nНайчастіше згадувані акаунти (@):")
        for name, c in mentions.items():
            print(f"  @{name:<25} {c}")

    if _ask_yes_no("Створити хмару слів (PNG)?", default=True):
        folder = input("Тека для картинки, Enter = поточна: ").strip().strip('"') or "."
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            print(f"Не вдалося використати теку «{folder}»: {e}")
            return
        path = nlp_engine.generate_wordcloud(dict(nlp_engine.get_word_frequencies(texts, top_n=100)),
                                             os.path.join(folder, "wordcloud.png"))
        print(f"Хмару слів збережено: {os.path.abspath(path)}" if path else "Не вдалося створити хмару слів.")


def _build_corpus_search(profiles):
    """Готує пошук по коментарях профілів бази (None = усіх) зі шкалою прогресу в консолі."""
    import threading
    from core import corpus_search
    progress, box = {}, {}

    def work():
        try:
            box["engine"] = corpus_search.CorpusSearch(profiles, progress)
        except Exception as e:  # покажемо в головному потоці
            box["error"] = e

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    print("Готуємо коментарі. Перший раз це може зайняти хвилину.")
    while worker.is_alive():
        worker.join(0.5)
        if progress.get("stage") == "lemmatizing" and progress.get("total"):
            render_progress_bar(progress["done"], progress["total"], prefix="Підготовка коментарів")
    print()
    if "error" in box:
        print(f"Не вдалося підготувати пошук: {short_error(box['error'])}")
    return box.get("engine")


def run_bm25_search(df_prof: pd.DataFrame, df_comm: pd.DataFrame):
    """Етап 5: ранжований пошук коментарів за Okapi BM25 — у відкритому профілі, кількох або всіх профілях бази."""
    from core import corpus_search
    owner = _profile_owner(df_prof)
    have_local = df_comm is not None and not df_comm.empty
    scope = ""
    if database.is_postgres_available():
        saved = database.list_profiles("all")
        print("\n--- ПОШУК OKAPI BM25 ---\nДе шукати?")
        if have_local:
            print(f"  Enter - у відкритому профілі{' @' + owner if owner else ''}")
        print(f"  a - в усіх профілях бази, {len(saved)} шт.")
        print("  або нікнейми через кому, наприклад: tsnua, usa")
        scope = input("Ваш вибір: ").strip()
        if not scope and not have_local:
            print("Коментарів у пам'яті немає — введіть a або нікнейми профілів.")
            return
    elif not have_local:
        print("\nКоментарів у пам'яті немає, а PostgreSQL офлайн — шукати ніде.")
        return

    if scope:
        if scope.lower() in ("a", "all", "усі", "все", "всі"):
            profiles, label = None, "усі профілі бази"
        else:
            profiles, missing = corpus_search.resolve_profiles(scope, saved)
            if missing:
                print("Не знайдено в базі: " + ", ".join(missing))
            if not profiles:
                return
            label = ", ".join(f"@{u}" + (" (Threads)" if plat == "threads" else "") for plat, u in profiles)
        engine = _build_corpus_search(profiles)
        if engine is None:
            return
        size, many, searched_all = engine.size, profiles is None or len(profiles) > 1, profiles is None
    else:
        engine, size, many, searched_all = nlp_engine.BM25Search(df_comm), len(df_comm), False, False
        label = f"@{owner}" if owner else "відкритий профіль"
    if not size:
        print("У вибраних профілях немає коментарів.")
        return
    print(f"\nКорпус: {size} коментарів · {label}")
    while True:
        query = input("Пошуковий запит, Enter = назад: ").strip()
        if not query:
            return
        res, similar = engine.search_with_suggestions(query, top_k=15)
        if similar:
            spelled = "; ".join(f"«{w}» → {', '.join(opts)}" for w, opts in similar.items())
            print(f"Точних збігів немає. Шукаємо за схожим написанням: {spelled}")
        if res.empty:
            print("Нічого не знайдено. Спробуйте інше слово" + ("." if searched_all else " або пошук в усіх профілях."))
            continue
        if many:  # той самий нікнейм може бути і в Instagram, і в Threads
            res = res.assign(profile=[f"{u} (Threads)" if plat == "threads" else u
                                      for u, plat in zip(res["profile"], res["platform"])])
        cols = [c for c in ("bm25_score", "profile", "author", "comment_text", "shortcode")
                if c in res.columns and (c != "profile" or many)]
        print_clean_table(res[cols])


def _ask_int(question: str, default: int, minimum: int = 0) -> int:
    while True:
        raw = input(f"{question}, Enter = {default}: ").strip()
        if not raw:
            return default
        if raw.isdigit() and int(raw) >= minimum:
            return int(raw)
        print(f"Введіть ціле число від {minimum}.")


def _ask_output_folder(prompt: str = "Тека для файлу (Enter = поточна): ") -> str | None:
    folder = input(prompt).strip().strip('"') or "."
    try:
        os.makedirs(folder, exist_ok=True)
        return folder
    except OSError as e:
        print(f"Не вдалося використати теку «{folder}»: {e}")
        return None


def _profile_owner(df_prof: pd.DataFrame) -> str:
    if df_prof is None or df_prof.empty or "username" not in df_prof:
        return ""
    return str(df_prof.iloc[0].get("username") or "").strip()


def _one_line(text, limit: int) -> str:
    text = re.sub(r"\s+", " ", clean_xml_text(text)).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _short_date(value) -> str:
    d = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(d) else d.strftime("%d.%m.%Y")


def run_giveaway(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Етап 7: розіграш серед коментарів — правила відбору, чесне відтворюване жеребкування, звіт у Excel."""
    if df_comm is None or df_comm.empty:
        print("\nКоментарів немає. Спершу зберіть профіль.")
        return
    owner = _profile_owner(df_prof)
    counts = df_comm["shortcode"].astype(str).value_counts()
    print(f"\n--- РОЗІГРАШ · {len(df_comm)} коментарів ---")

    choices = []  # (shortcode, коментарів, дата, опис) — найновіші пости спершу
    if df_posts is not None and not df_posts.empty:
        ordered = df_posts.assign(_d=pd.to_datetime(df_posts.get("post_date"), errors="coerce")).sort_values(
            "_d", ascending=False, na_position="last")
        for r in ordered.to_dict("records"):
            sc = str(r.get("shortcode") or "")
            if counts.get(sc):
                choices.append((sc, int(counts[sc]), _short_date(r.get("post_date")), _one_line(r.get("post_caption"), 50)))
    known = {c[0] for c in choices}
    choices += [(sc, int(n), "", "") for sc, n in counts.items() if sc not in known]
    shown = choices[:20]
    for i, (sc, n, date, cap) in enumerate(shown, 1):
        print(f"{i:>3}. {sc:<13} {date:<10} {n:>6} комент.  {cap}")
    if len(choices) > len(shown):
        print(f"     … і ще {len(choices) - len(shown)} постів")

    pick = input("Номер, код або посилання на пост, Enter = усі: ").strip()
    post = ""
    if pick.isdigit() and 1 <= int(pick) <= len(shown):
        post = shown[int(pick) - 1][0]
    elif pick:
        m = re.search(r"/(?:p|reel|post)/([\w-]+)", pick)
        post = m.group(1) if m else pick
        if post not in counts:
            print(f"Коментарів під постом «{post}» у пам'яті немає.")
            return
    sub = df_comm if not post else df_comm[df_comm["shortcode"].astype(str) == post]

    print("\nПравила відбору:")
    word = input("Обов'язкове слово, Enter = без нього: ").strip()
    min_tags = _ask_int("Скільки друзів треба відмітити через @", 0)
    one_per_user = _ask_yes_no("Один автор = один шанс (повторні коментарі не збільшують шанси)?", True)
    filter_bots = []
    if _ask_yes_no("Відсіяти схожих на ботів?", True):
        keys = list(giveaway.BOT_CHECKS)
        print("Ознаки бота:")
        for i, k in enumerate(keys, 1):
            print(f"  {i} - {giveaway.BOT_CHECKS[k]}")
        default = ",".join(str(keys.index(k) + 1) for k in giveaway.DEFAULT_BOT_CHECKS)
        picked = input(f"Які ознаки враховувати? Номери через кому (Enter = {default}): ").strip() or default
        filter_bots = [keys[int(x) - 1] for x in re.findall(r"\d+", picked) if 1 <= int(x) <= len(keys)]
        filter_bots = list(dict.fromkeys(filter_bots)) or list(giveaway.DEFAULT_BOT_CHECKS)
    extra = input("Кого ще виключити? Нікнейми через кому, Enter = нікого: ").strip()
    exclude = {owner} | {x.strip().lstrip("@") for x in re.split(r"[,;\s]+", extra) if x.strip()}
    exclude.discard("")

    bot_details = Counter()
    pool, rejected = giveaway.screen_comments(sub.to_dict("records"), word, min_tags, one_per_user, filter_bots,
                                              exclude, bot_details=bot_details)
    print(f"\nДопущено учасників: {len(pool)} із {len(sub)} коментарів.")
    for reason, n in rejected.most_common():
        print(f"  відсіяно — {giveaway.REJECT_REASONS[reason]}: {n}")
        if reason == "bot":
            for check, m in bot_details.most_common():
                print(f"      • {giveaway.BOT_CHECKS[check]}: {m}")
    if not pool:
        print("Ніхто не відповідає цим правилам. Спробуйте м'якші умови.")
        return

    authors = len({c["author"].lower() for c in pool})
    count = min(_ask_int("Скільки переможців обрати", 1, minimum=1), authors)
    seed = input("Зерно жеребкування, Enter = зараз: ").strip() or giveaway.make_seed()
    winners = giveaway.draw_winners(pool, seed, count)
    print(f"\n🎉 Переможці · зерно «{seed}» · учасників {len(pool)}:")
    for i, w in enumerate(winners, 1):
        print(f"  {i}. @{w['author']} — {_one_line(w['comment_text'], 100)}")
    print("З тим самим зерном результат завжди однаковий.")

    reserve = 0
    while len(winners) < authors and _ask_yes_no("Обрати запасного переможця (наприклад, хтось не відповів)?", False):
        reserve += 1
        extra_win = giveaway.draw_winners(pool, f"{seed}/запасний {reserve}", 1, exclude={w["author"] for w in winners})
        winners += extra_win
        print(f"  Запасний {reserve}: @{extra_win[0]['author']} — {_one_line(extra_win[0]['comment_text'], 100)}")

    if not _ask_yes_no("Зберегти правила, переможців і список учасників у Excel (.xlsx)?", True):
        return
    folder = _ask_output_folder()
    if folder is None:
        return
    rules = {
        "Профіль": f"@{owner}" if owner else "—", "Пост": post or "усі коментарі",
        "Обов'язкове слово": word or "—", "Мінімум відмічених друзів @": min_tags,
        "Один автор = один шанс": "так" if one_per_user else "ні", "Фільтр ботів": "; ".join(giveaway.BOT_CHECKS[k] for k in filter_bots) or "ні",
        "Виключені акаунти": ", ".join(f"@{x}" for x in sorted(exclude)) or "—",
        "Коментарів усього": len(sub), "Допущено учасників": len(pool),
        "Зерно жеребкування": seed, "Запасних переможців": reserve,
        "Дата розіграшу": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    stem = re.sub(r"[^\w.-]", "", owner) or "comments"
    path = os.path.join(folder, f"giveaway_{stem}_{post or 'all'}_{datetime.now():%Y-%m-%d_%H-%M-%S}.xlsx")
    try:
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            for sheet, table in giveaway.result_tables(pool, winners, rules).items():
                _sanitize_df_for_excel(table).to_excel(writer, sheet_name=sheet, index=False)
        print(f"Звіт розіграшу збережено: {os.path.abspath(path)}")
    except Exception as e:
        print(f"Не вдалося зберегти звіт: {short_error(e)}")


def _offer_graph_html(G, filename: str, title: str):
    """Пропонує зберегти граф як інтерактивну HTML-сторінку і відкриває її в браузері."""
    import webbrowser
    from pathlib import Path
    if not _ask_yes_no("Зберегти інтерактивний граф (HTML) і відкрити в браузері?", True):
        return
    folder = _ask_output_folder()
    if folder is None:
        return
    try:
        path, shown = save_graph_html(G, os.path.join(folder, filename), title)
    except Exception as e:
        print(f"Не вдалося зберегти граф: {short_error(e)}")
        return
    note = f" (показано {shown} найзв'язаніших вузлів із {G.number_of_nodes()})" if shown < G.number_of_nodes() else ""
    print(f"Граф збережено: {os.path.abspath(path)}{note}")
    webbrowser.open(Path(os.path.abspath(path)).as_uri())


def _osint_mentions(df_comm: pd.DataFrame, owner: str, stem: str):
    from core import osint
    G = osint.build_mention_graph(df_comm, owner)
    s = osint.mention_summary(G)
    if not s["edges"]:
        print("\nУ коментарях ніхто нікого не відмічає через @ — граф порожній.")
        return
    print(f"\nГраф згадок: {s['nodes']} акаунтів, {s['edges']} зв'язків, {s['tags']} відміток.")
    print("\nКого відмічають найчастіше:")
    for i, (n, c) in enumerate(s["most_mentioned"], 1):
        print(f"{i:>3}. @{n:<30} {c:>5}" + ("   ← власник" if n == owner.lower() else ""))
    print("\nХто відмічає найбільше різних людей:")
    for i, (n, distinct, total) in enumerate(s["top_taggers"], 1):
        print(f"{i:>3}. @{n:<30} {distinct:>4} людей, {total} відміток"
              + ("   ← власник" if n == owner.lower() else ""))
    if s["communities"]:
        print(f"\nГрупи, що відмічають одне одного: {len(s['communities'])}")
        for i, c in enumerate(s["communities"][:5], 1):
            print(f"{i:>3}. {len(c)} акаунтів: " + ", ".join(f"@{m}" for m in c[:6]) + (" …" if len(c) > 6 else ""))
    if s["mutual"]:
        print(f"\nВзаємні відмітки: {len(s['mutual'])} пар, напр. "
              + ", ".join(f"@{a} ↔ @{b}" for a, b in s["mutual"][:4]))
    sus = osint.suspicious_accounts(df_comm, G, owner)
    if any(sus.values()):
        print("\nПідозрілі ознаки:")
        if sus["tag_farms"]:
            print("  Відмічають 10+ різних людей: " + ", ".join(f"@{n} ({d})" for n, d, _ in sus["tag_farms"]))
        for text, authors in sus["copy_paste"][:5]:
            print(f"  Однаковий текст від {len(authors)} акаунтів «{_one_line(text, 60)}»: "
                  + ", ".join(f"@{a}" for a in authors[:5]) + (" …" if len(authors) > 5 else ""))
        if sus["digit_names"]:
            names = sus["digit_names"]
            print(f"  Нікнейми з 5+ цифр поспіль: {len(names)}, напр. " + ", ".join(f"@{a}" for a in names[:5]))
    _offer_graph_html(G, f"mention_graph_{stem}.html", f"Граф згадок @{owner}: хто кого відмічає" if owner
                      else "Граф згадок: хто кого відмічає")


MAP_MAX_POSTS = 300  # скільки найновіших постів лематизувати для мапи «пости -> леми» (на мапі — 40)


def _osint_keywords(df_posts: pd.DataFrame, df_comm: pd.DataFrame, owner: str, stem: str):
    from core import osint
    n_posts = 0 if df_posts is None else len(df_posts)
    print("\nЛематизуємо описи й коментарі" + (f" {MAP_MAX_POSTS} найновіших постів…" if n_posts > MAP_MAX_POSTS
                                             else "…"))
    docs = osint.post_documents(df_posts, df_comm, max_posts=MAP_MAX_POSTS)
    if not docs:
        print("Немає текстів для мапи.")
        return
    keys = osint.key_lemmas_by_post(docs)
    G = osint.build_keyword_graph(df_posts, keys)
    rows = [{"post": n[5:], "date": d["label"] if d["label"] != n[5:] else "",
             "key lemmas": ", ".join(w for w, _ in keys[n[5:]])}
            for n, d in G.nodes(data=True) if n.startswith("post:")]
    print("\nГоловні слова постів, TF-IDF:")
    print_clean_table(pd.DataFrame(rows[:15]), max_col_width=80)
    shared = sorted(((d["label"], d["posts"]) for n, d in G.nodes(data=True)
                     if n.startswith("lemma:") and d["posts"] > 1), key=lambda x: (-x[1], x[0]))[:12]
    if shared:
        print("Теми, що повторюються в кількох постах: " + ", ".join(f"{w} ({c})" for w, c in shared))
    _offer_graph_html(G, f"keyword_map_{stem}.html", f"Пости → ключові леми @{owner}" if owner
                      else "Пости → ключові леми")


def _osint_dossier(df_posts: pd.DataFrame, df_comm: pd.DataFrame, owner: str):
    from core import osint
    raw = input("Нікнейм, Enter = назад: ").strip()
    if not raw:
        return
    u = raw.lstrip("@").lower()
    d = osint.user_dossier(u, df_posts, df_comm)
    print(f"\n=========== ДОСЬЄ @{u} ===========")
    if d is None:
        print("У цьому профілі цей акаунт не коментував і його ніхто не відмічав.")
    else:
        if d["comments"]:
            print(f"Коментарів: {d['comments']} під {len(d['posts'])} із {d['posts_total']} постів · "
                  f"місце за активністю: {d['rank']} із {d['commenters']} коментаторів")
        else:
            print("Сам цей акаунт не коментував, але його відмічали інші.")
        if d["flags"]:
            print("Ознаки бота: " + "; ".join(d["flags"]))
        if d["posts"]:
            print("\nПід якими постами:")
            for p in d["posts"][:10]:
                date = "" if p["date"] is None else p["date"].strftime("%d.%m.%Y")
                print(f"  {p['shortcode']:<13} {date:<10} {p['comments']:>3} комент.  {_one_line(p['caption'], 50)}")
            if len(d["posts"]) > 10:
                print(f"  … ще {len(d['posts']) - 10}")
        if d["mentions_made"]:
            print("\nКого відмічає: " + ", ".join(f"@{m} ({c})" for m, c in d["mentions_made"]))
        if d["mentioned_by"]:
            print("Хто відмічає цей акаунт: " + ", ".join(f"@{m} ({c})" for m, c in d["mentioned_by"]))
        if d["lemmas"]:
            print("Найчастіші слова: " + ", ".join(f"{w} ({c})" for w, c in d["lemmas"]))
        if d["samples"]:
            print("\nПриклади коментарів:")
            for t in d["samples"][:3]:
                print(f"  «{_one_line(t, 150)}»")
    if not database.is_postgres_available():
        print("\nPostgreSQL офлайн — пошук цього акаунта в інших профілях бази недоступний.")
        return
    other = database.find_author_comments(u)
    if owner and not other.empty:
        other = other[other["profile"].astype(str).str.lower() != owner.lower()]
    if other.empty:
        print("\nВ інших профілях бази цей акаунт не коментував.")
        return
    per_profile = other.groupby(["platform", "profile"]).size().sort_values(ascending=False)
    print(f"\nВ інших профілях: {len(other)} коментарів у {len(per_profile)} профілях:")
    for (plat, prof), n in per_profile.head(10).items():
        print(f"  @{prof:<30} {'Threads' if plat == 'threads' else 'Instagram':<10} {n:>4}")
    if len(per_profile) > 10:
        print(f"  … ще {len(per_profile) - 10} профілів")


def _osint_overlap(df_posts: pd.DataFrame, df_comm: pd.DataFrame, owner: str):
    from core import osint
    pairs = osint.audience_overlap(df_comm, df_posts, owner)
    if pairs.empty:
        print("\nПостів зі спільною аудиторією немає.")
    else:
        print("\nПости зі спільними коментаторами:")
        print_clean_table(pairs)
    loyal = osint.loyal_commenters(df_comm, owner)
    loyal = loyal[loyal["posts"] >= 2]
    if not loyal.empty:
        print("\nНайактивніші коментатори:")
        print_clean_table(loyal)


def run_osint_analysis(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Етап 6: OSINT — граф згадок, смислова мапа «пости → леми», досьє, перетин аудиторії."""
    try:
        import pyvis  # noqa: F401  (HTML graphs)
    except ImportError:
        print("\nПотрібно встановити бібліотеки: pip install networkx pyvis")
        return
    if (df_comm is None or df_comm.empty) and (df_posts is None or df_posts.empty):
        print("\nДаних немає. Спершу зберіть профіль.")
        return
    owner = _profile_owner(df_prof)
    stem = re.sub(r"[^\w.-]", "", owner) or "profile"
    while True:
        print(f"\n--- OSINT-АНАЛІТИКА{' · @' + owner if owner else ''} ---")
        print("1 - Граф згадок")
        print("2 - Мапа тем постів")
        print("3 - Досьє на користувача")
        print("4 - Спільна аудиторія постів")
        print("0 - Назад")
        sub_choice = input("Ваш вибір (0-4): ").strip()
        if sub_choice in ("0", ""):
            return
        if sub_choice == "1":
            _osint_mentions(df_comm, owner, stem)
        elif sub_choice == "2":
            _osint_keywords(df_posts, df_comm, owner, stem)
        elif sub_choice == "3":
            _osint_dossier(df_posts, df_comm, owner)
        elif sub_choice == "4":
            _osint_overlap(df_posts, df_comm, owner)
        else:
            print("Оберіть число від 0 до 4.")


def main():
    scraper.LARGE_DOWNLOAD_ASK = ask_large_download  # великі профілі — питання в консолі
    print("=== КОНСОЛЬНИЙ ПАРСЕР INSTAGRAM / THREADS ===")

    # Перевірка наявності підключення до Docker
    db_stats = database.get_db_stats()
    if db_stats["connected"]:
        print(f"База підключена: {db_stats['profiles']} профілів, {db_stats['posts']} постів.")
    else:
        print("База вимкнена, дані будуть лише в пам'яті.")

    # Ініціалізація сесії та перевірка збережених cookies
    get_instaloader_instance()

    df_prof, df_posts, df_comm = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    while True:
        auth_status = f"🟢 @{scraper.CURRENT_SESSION['username']}" if scraper.CURRENT_SESSION.get("logged_in") else "⚪ без входу"
        db_line = "🟢 онлайн" if database.is_postgres_available() else "🔴 вимкнена"
        print("\nЯк почати роботу?")
        print(f"Instagram: {auth_status}")
        print(f"База: {db_line}")
        print("1 - Зібрати профіль Instagram або Threads")
        print("2 - Вхід в Instagram")
        print("3 - Тестові дані")
        print("4 - Пакетний режим")
        print("5 - Налаштування збору")
        print("6 - Вхід у Threads")
        print("7 - Відкрити профіль із бази")
        start_choice = input("Ваш вибір (1-7): ").strip()

        if start_choice == "1":
            df_prof, df_posts, df_comm = ask_and_get_profile()
            break
        elif start_choice == "4":
            run_batch_mode()
        elif start_choice == "5":
            configure_collection_settings()
        elif start_choice == "6":
            login_threads_via_browser()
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

        auth_status = f"🟢 @{scraper.CURRENT_SESSION['username']}" if scraper.CURRENT_SESSION.get("logged_in") else "⚪ без входу"
        db_line = "🟢 онлайн" if database.is_postgres_available() else "🔴 вимкнена"
        print("\n================ ГОЛОВНЕ МЕНЮ ================")
        print(f"Instagram: {auth_status} · База: {db_line}")
        print(f"У пам'яті: {p_len} профілів, {posts_len} постів, {comm_len} коментарів")
        print("1 - Коментарі")
        print("2 - Профіль")
        print("3 - Пости")
        print("4 - Пости з коментарями")
        print("5 - Експорт у файл")
        print("6 - Зібрати інший профіль")
        print("7 - Імпорт коментарів з файлу")
        print("8 - Вхід в Instagram")
        print("9 - Пакетний режим")
        print("10 - Налаштування збору")
        print("11 - Вхід у Threads")
        print("12 - Аналіз тексту")
        print("13 - Пошук по коментарях")
        print("14 - Відкрити профіль із бази")
        print("15 - OSINT-аналітика")
        print("16 - Розіграш")
        print("0 - Вихід")

        choice = input("Оберіть дію (0-16): ").strip()

        if choice == "15":
            run_osint_analysis(df_prof, df_posts, df_comm)
        elif choice == "16":
            run_giveaway(df_prof, df_posts, df_comm)
        elif choice == "12":
            run_linguistic_analysis(df_posts, df_comm)
        elif choice == "13":
            run_bm25_search(df_prof, df_comm)
        elif choice == "14":
            new_p, new_ps, new_c = load_profile_from_db_cli()
            if not new_p.empty or not new_ps.empty:
                df_prof, df_posts, df_comm = new_p, new_ps, new_c
        elif choice == "11":
            login_threads_via_browser()
        elif choice == "9":
            run_batch_mode()
        elif choice == "10":
            configure_collection_settings()
        elif choice == "1":
            print("\n--- ТАБЛИЦЯ КОМЕНТАРІВ ---")
            if df_comm is None or df_comm.empty:
                print("\nКоментарів у пам'яті поки немає.")
                if _is_threads_profile(df_prof):
                    print("Під цими постами відповідей немає.\n")
                elif scraper.CURRENT_SESSION.get("logged_in") and df_posts is not None and not df_posts.empty:
                    ask_c = input("Завантажити коментарі зараз? y/n: ").strip().lower()
                    if ask_c in ("y", "yes", "так", "т", "1"):
                        df_comm = sync_comments_for_current_posts(df_posts, df_comm)
                else:
                    print("Увійдіть в Instagram, пункт 8, або імпортуйте коментарі, пункт 7.\n")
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
                ask_c = input("Завантажити коментарі зараз? y/n: ").strip().lower()
                if ask_c in ("y", "yes", "так", "т", "1"):
                    df_comm = sync_comments_for_current_posts(df_posts, df_comm)
        elif choice == "0":
            print("\nРоботу завершено.")
            break
        else:
            print("Невірний вибір, спробуйте ще раз.")


if __name__ == "__main__":
    main()
