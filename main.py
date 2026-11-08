import os
import sys
import re
import time
import getpass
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

# Глобальний стан сесії (зберігається лише в оперативній пам'яті під час роботи)
CURRENT_SESSION = {
    "logged_in": False,
    "auth_attempted": False,
    "comments_blocked": False,
    "loader": None
}


def get_instaloader_instance() -> instaloader.Instaloader:
    """Повертає об'єкт Instaloader, зберігаючи авторизацію в оперативній пам'яті."""
    if CURRENT_SESSION["loader"] is None:
        loader = instaloader.Instaloader(
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            save_metadata=False,
            quiet=True,
            max_connection_attempts=1
        )
        loader.context.max_connection_attempts = 1
        # Запобігаємо нескінченному зависанню [retrying; skip with ^C] при блокуваннях 401 / 429
        loader.context.fatal_status_codes = [400, 401, 403, 429]
        CURRENT_SESSION["loader"] = loader
    return CURRENT_SESSION["loader"]


def request_instagram_login(L: instaloader.Instaloader) -> bool:
    """
    Запитує облікові дані, якщо Instagram блокує доступ до коментарів без входу.
    Важливо: облікові дані НІДЕ не зберігаються і не записуються в базу даних!
    """
    if CURRENT_SESSION["logged_in"]:
        return True
    if CURRENT_SESSION["auth_attempted"]:
        return False

    CURRENT_SESSION["auth_attempted"] = True

    print("\n" + "=" * 65)
    print("   [!] ДЛЯ ЗАВАНТАЖЕННЯ КОМЕНТАРІВ НЕОБХІДНА АВТОРИЗАЦІЯ")
    print("=" * 65)
    print("Instagram приховує коментарі від анонімних запитів.")
    print("🔒 Ваші дані щодо профілю ніде не зберігаються в цілях безпеки")
    print("   (вони використовуються виключно в пам'яті під час цієї сесії).")
    print("   Натисніть Enter без вводу логіну, щоб пропустити вхід.\n")

    login_user = input("Профіль в Instagram (нікнейм): ").strip()
    if not login_user:
        print("[!] Авторизацію пропущено. Продовжуємо збір публічних прев'ю без входу.\n")
        return False

    try:
        login_pass = getpass.getpass("Пароль в Instagram: ").strip()
    except Exception:
        login_pass = input("Пароль в Instagram: ").strip()

    if not login_pass:
        print("[!] Пароль не введено. Продовжуємо без авторизації.\n")
        return False

    print(f"Виконуємо авторизацію під акаунтом @{login_user}...")
    try:
        L.login(login_user, login_pass)
        CURRENT_SESSION["logged_in"] = True
        print("[OK] Успішно авторизовано в сесії! Продовжуємо збір даних.\n")
        return True
    except instaloader.exceptions.TwoFactorAuthRequiredException:
        code = input("Введіть код двофакторної автентифікації (2FA): ").strip()
        try:
            L.two_factor_login(code)
            CURRENT_SESSION["logged_in"] = True
            print("[OK] 2FA успішно пройдено! Продовжуємо збір коментарів.\n")
            return True
        except Exception as e:
            print(f"[Помилка 2FA]: {e}\n")
            return False
    except Exception as e:
        print(f"[Помилка авторизації]: {e}")
        print("[!] Продовжуємо роботу в анонімному режимі (коментарі будуть обмежені).\n")
        # Очищуємо пошкоджену сесію, щоб вона не блокувала подальший публічний збір
        CURRENT_SESSION["loader"] = None
        CURRENT_SESSION["logged_in"] = False
        return False


def get_username(link: str) -> str:
    """Витягує чистий нікнейм із посилання або рядка вводу Instagram."""
    link = link.strip().replace("\\", "/")
    match = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if match:
        username = match.group(1)
        if username not in {"p", "reel", "tv", "stories", "explore"}:
            return username
    clean = link.lstrip("@").split("/")[0].split("?")[0].strip()
    return clean


def clean_xml_text(val) -> str:
    """Очищує текст від невидимих спецсимволів і безпечно працює з будь-якими типами даних."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    text_val = str(val)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text_val).strip()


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

    for idx, (_, post_row) in enumerate(df_posts.iterrows(), start=1):
        sc = str(post_row.get("shortcode", "")).strip()
        likes = post_row.get("likes", 0)
        c_count = post_row.get("comments_count", 0)
        caption = clean_xml_text(post_row.get("post_caption", "") or "(Без тексту)")

        post_comments = (
            df_comm[df_comm["shortcode"].astype(str) == sc]
            if df_comm is not None and not df_comm.empty else pd.DataFrame()
        )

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
    """Витягує доступні коментарі з прев'ю без входу в обліковий запис."""
    extracted = []
    try:
        node = getattr(post, "_node", {})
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


def get_or_sync_profile(url: str, max_posts: int | None = None):
    """
    Автоматично дістає дані з PostgreSQL.
    Якщо в БД даних немає або не вистачає потрібної кількості постів —
    програма САМОСТІЙНО довантажує лише відсутні пости з Instagram без зайвих запитань.
    Якщо коментарі закриті — пропонує безпечну авторизацію (пароль ніде не зберігається).
    """
    username = get_username(url)
    print(f"\n[Перевірка] Перевіряємо наявність даних для @{username} у базі PostgreSQL...")

    # 1. Завантажуємо все, що вже збережено в базі
    db_prof, db_posts, db_comm = database.fetch_profile_from_db(username)
    existing_shortcodes = set(db_posts["shortcode"].dropna().astype(str)) if not db_posts.empty else set()

    # 2. Перевіряємо, чи в базі вже є ВСІ пости, які просив користувач
    if not db_prof.empty and not db_posts.empty:
        if max_posts is not None and len(db_posts) >= max_posts:
            print(f"[БД] Усі необхідні публікації ({max_posts} шт.) вже є в базі даних. Миттєво підтягуємо з БД!")
            sliced_posts = db_posts.head(max_posts)
            valid_sc = set(sliced_posts["shortcode"])
            sliced_comm = db_comm[db_comm["shortcode"].isin(valid_sc)] if not db_comm.empty else pd.DataFrame()
            return db_prof, sliced_posts, sliced_comm
        elif max_posts is not None:
            diff = max_posts - len(db_posts)
            print(f"[БД] У базі знайдено {len(db_posts)} постів. Автоматично довантажуємо ще {diff} відсутніх з Instagram...")
        else:
            print(f"[БД] У базі є {len(db_posts)} постів. Шукаємо нові/відсутні публікації в Instagram...")
    else:
        print(f"[БД] Профіль @{username} у базі відсутній. Починаємо первинне завантаження з Instagram...")

    # 3. Підвантаження відсутніх постів з Instagram
    new_prof_data, new_posts_data, new_comm_data = [], [], []

    try:
        L = get_instaloader_instance()

        profile = instaloader.Profile.from_username(L.context, username)
        followers = profile.followers or 0
        bio = clean_xml_text(profile.biography)
        full_name = clean_xml_text(profile.full_name)

        new_prof_data.append({
            "username": profile.username,
            "full_name": full_name,
            "bio": bio,
            "followers": followers,
            "posts_count": getattr(profile, "mediacount", None) or (len(db_posts) + 1),
            "profile_url": f"https://www.instagram.com/{profile.username}/"
        })

        collected_total_posts = len(db_posts)
        consecutive_existing = 0

        for post in profile.get_posts():
            sc = str(post.shortcode).strip()

            # Якщо цей пост вже є в БД — пропускаємо його, бо він вже збережений!
            if sc in existing_shortcodes:
                consecutive_existing += 1
                # Якщо користувач не вказав ліміт і 4 пости поспіль вже є в БД — вся історія вже актуальна
                if max_posts is None and consecutive_existing >= 4 and len(db_posts) >= 10:
                    break
                continue

            consecutive_existing = 0

            # Новий пост, якого ще немає в базі
            collected_total_posts += 1
            post_url = f"https://www.instagram.com/p/{sc}/"
            caption = clean_xml_text(post.caption or "")
            likes = post.likes if post.likes is not None else 0
            comm_cnt = post.comments if post.comments is not None else 0

            new_posts_data.append({
                "username": profile.username,
                "shortcode": sc,
                "post_caption": caption,
                "likes": likes,
                "comments_count": comm_cnt,
                "post_url": post_url
            })

            # Відображення динамічної шкали прогресу
            target_total = max_posts if max_posts is not None else getattr(profile, "mediacount", None)
            render_progress_bar(
                current=collected_total_posts,
                total=target_total,
                prefix="Збір постів",
                extra=f"[{sc}] 👍{likes} 💬{comm_cnt}"
            )

            # Автозбереження кожні 3 пости, щоб жоден пост не загубився при раптовому таймауті
            if len(new_posts_data) % 3 == 0:
                database.save_to_postgres(
                    pd.DataFrame(new_prof_data),
                    pd.DataFrame(new_posts_data),
                    pd.DataFrame(new_comm_data)
                )

            # Збір коментарів для нового поста (безпечно, без зупинки всього парсингу)
            try:
                # 1. Завжди спочатку забираємо доступні публічні прев'ю-коментарі з об'єкта поста
                fallback_comms = extract_public_comments_fallback(post)
                new_comm_data.extend(fallback_comms)

                # 2. Якщо Instagram ще не блокував коментарі і є вхід або запитуємо авторизацію
                if not CURRENT_SESSION.get("comments_blocked"):
                    if CURRENT_SESSION["logged_in"]:
                        try:
                            for comm in post.get_comments():
                                new_comm_data.append({
                                    "shortcode": sc,
                                    "author": comm.owner.username,
                                    "comment_text": clean_xml_text(comm.text)
                                })
                        except Exception as c_err:
                            CURRENT_SESSION["comments_blocked"] = True
                            err_str = str(c_err)
                            if "401" in err_str or "wait a few minutes" in err_str.lower():
                                sys.stdout.write("\n")
                                print("  [!] Instagram обмежив автоматичний збір коментарів через веб-запити (захист Meta 401).")
                                print("      Усі публікації продовжують надійно завантажуватися. Коментарі можна імпортувати через пункт 7.")
                    elif comm_cnt > 0 and not CURRENT_SESSION["auth_attempted"]:
                        # Пропонуємо вхід один раз за сесію
                        if request_instagram_login(L):
                            try:
                                for comm in post.get_comments():
                                    new_comm_data.append({
                                        "shortcode": sc,
                                        "author": comm.owner.username,
                                        "comment_text": clean_xml_text(comm.text)
                                    })
                            except Exception as c_err:
                                CURRENT_SESSION["comments_blocked"] = True
                                err_str = str(c_err)
                                if "401" in err_str or "wait a few minutes" in err_str.lower():
                                    sys.stdout.write("\n")
                                    print("  [!] Instagram обмежив автоматичний збір коментарів через веб-запити (захист Meta 401).")
                                    print("      Усі публікації продовжують надійно завантажуватися. Коментарі можна імпортувати через пункт 7.")
            except Exception:
                pass

            time.sleep(0.8)
            if max_posts is not None and collected_total_posts >= max_posts:
                break

        # Завершення шкали прогресу новим рядком після завершення циклу
        sys.stdout.write("\n")
        sys.stdout.flush()

    except Exception as e:
        sys.stdout.write("\n")
        sys.stdout.flush()
        err_msg = str(e)
        if "429" in err_msg or "too many requests" in err_msg.lower():
            print("\n[Ліміт Instagram] Instagram тимчасово обмежив швидкість запитів (код 429).")
            print("  Усі зібрані пости вже збережено в базі! Завдяки автосинхронізації ви можете продовжити пізніше.")
        elif "401" in err_msg or "wait a few minutes" in err_msg.lower():
            print("\n[Ліміт Instagram] Instagram попросив зробити невелику паузу (захист від масового парсингу).")
            print("  Усі зібрані пости збережено в базі!")
        else:
            print(f"\n[Увага] Instagram повідомив: {e}")

        if not db_posts.empty and not new_posts_data:
            print("[БД] Використовуємо всі наявні дані, збережені раніше в базі даних.")
            return db_prof, db_posts, db_comm

    # 4. Зберігаємо нові унікальні записи в PostgreSQL
    df_new_prof = pd.DataFrame(new_prof_data)
    df_new_posts = pd.DataFrame(new_posts_data)
    df_new_comm = pd.DataFrame(new_comm_data)

    if not df_new_posts.empty or not df_new_comm.empty:
        database.save_to_postgres(df_new_prof, df_new_posts, df_new_comm)
        print(f"[БД] Успішно збережено в PostgreSQL: {len(df_new_posts)} нових постів та {len(df_new_comm)} коментарів.")
    elif not df_new_prof.empty and db_prof.empty:
        database.save_to_postgres(df_new_prof, pd.DataFrame(), pd.DataFrame())
        print(f"[БД] Збережено профіль @{username} у базі даних.")
    else:
        print("[БД] Нових постів в Instagram не виявлено (усі наявні вже збережено в базі).")

    # 5. Отримуємо фінальну повну картину з бази даних
    final_prof, final_posts, final_comm = database.fetch_profile_from_db(username)
    if not final_posts.empty:
        if max_posts is not None:
            final_posts = final_posts.head(max_posts)
            valid_scs = set(final_posts["shortcode"])
            final_comm = final_comm[final_comm["shortcode"].isin(valid_scs)] if not final_comm.empty else pd.DataFrame()
        print(f"[Готово] Завантажено {len(final_posts)} постів з бази даних PostgreSQL.")
        return final_prof, final_posts, final_comm

    # Якщо база недоступна — об'єднуємо таблиці в пам'яті через Pandas
    merged_prof = pd.concat([db_prof, df_new_prof], ignore_index=True).drop_duplicates(subset=["username"], keep="last")
    merged_posts = pd.concat([db_posts, df_new_posts], ignore_index=True).drop_duplicates(subset=["shortcode"], keep="first")
    merged_comm = pd.concat([db_comm, df_new_comm], ignore_index=True).drop_duplicates(subset=["shortcode", "author", "comment_text"], keep="first")
    if max_posts is not None:
        merged_posts = merged_posts.head(max_posts)
    return merged_prof, merged_posts, merged_comm


def ask_and_get_profile():
    """Запитує посилання на профіль та автоматично отримує або синхронізує дані з БД."""
    url = input("Введіть посилання або нікнейм профілю Instagram: ").strip()
    limit_str = input("Скільки постів потрібно? (Натисніть Enter, щоб зібрати ВСІ доступні): ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    return get_or_sync_profile(url, max_posts=max_posts)


def import_comments_from_file(df_comm_existing: pd.DataFrame, df_posts_existing: pd.DataFrame) -> pd.DataFrame:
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

        database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), clean_imported)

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

    database.save_to_postgres(df_prof, df_posts, df_comm)
    return df_prof, df_posts, df_comm


def export_data(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """
    Експорт у Excel (.xlsx з 3 аркушами), CSV, Word (.docx) або PDF (.pdf),
    де коментарі йдуть безпосередньо під своїм постом.
    """
    print("\n--- ОБЕРІТЬ ФОРМАТ ЕКСПОРТУ ---")
    print("1 - Таблиця Excel (.xlsx) та CSV")
    print("2 - Документ Word (.docx) з коментарями під кожним постом")
    print("3 - Документ PDF (.pdf)")
    fmt = input("Ваш вибір (1, 2 або 3): ").strip()

    folder = input("Введіть шлях до теки (Enter = поточна тека): ").strip().strip('"')
    if not folder:
        folder = "."
    os.makedirs(folder, exist_ok=True)

    if fmt == "1":
        excel_path = os.path.join(folder, "instagram_data.xlsx")
        with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
            (df_prof if df_prof is not None else pd.DataFrame()).to_excel(writer, index=False, sheet_name="Профіль")
            (df_posts if df_posts is not None else pd.DataFrame()).to_excel(writer, index=False, sheet_name="Пости")
            (df_comm if df_comm is not None else pd.DataFrame()).to_excel(writer, index=False, sheet_name="Коментарі")

            for sheet_name in writer.sheets:
                worksheet = writer.sheets[sheet_name]
                for col in worksheet.columns:
                    max_len = max((len(str(cell.value or "")) for cell in col), default=12)
                    col_letter = col[0].column_letter
                    worksheet.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 70)

        (df_prof if df_prof is not None else pd.DataFrame()).to_csv(os.path.join(folder, "profiles.csv"), index=False, encoding="utf-8-sig")
        (df_posts if df_posts is not None else pd.DataFrame()).to_csv(os.path.join(folder, "posts.csv"), index=False, encoding="utf-8-sig")
        (df_comm if df_comm is not None else pd.DataFrame()).to_csv(os.path.join(folder, "comments.csv"), index=False, encoding="utf-8-sig")
        print(f"[OK] Таблиці збережено у теку: {os.path.abspath(folder)}")

    elif fmt in ("2", "3"):
        docx_path = os.path.join(folder, "instagram_report.docx")
        doc = Document()

        title = doc.add_heading("Звіт зі збору текстових даних з Instagram", level=0)
        title.runs[0].font.color.rgb = RGBColor(30, 58, 138)

        # 1. Дані профілю
        doc.add_heading("1. Дані профілю та опис (Біо)", level=1)
        if df_prof is None or df_prof.empty:
            doc.add_paragraph("Дані профілю відсутні.")
        else:
            for _, r in df_prof.iterrows():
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
            for idx, r in enumerate(df_posts.to_dict("records"), start=1):
                sc = str(r.get("shortcode", ""))
                p = doc.add_paragraph()
                head_run = p.add_run(
                    f"Пост #{idx} [{sc}] — Лайків: {r.get('likes', 0)} | Коментарів у пості: {r.get('comments_count', 0)}\n"
                )
                head_run.bold = True
                head_run.font.size = Pt(11)
                p.add_run("Посилання: ").bold = True
                p.add_run(f"{r.get('post_url', '')}\n")
                p.add_run("Текст допису:\n").bold = True
                p.add_run(clean_xml_text(r.get("post_caption", "")) or "(Без тексту)")

                post_comms = (
                    df_comm[df_comm["shortcode"].astype(str) == sc]
                    if df_comm is not None and not df_comm.empty else pd.DataFrame()
                )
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
            print(f"[OK] Word-файл збережено: {os.path.abspath(docx_path)}")
        else:
            pdf_path = os.path.join(folder, "instagram_report.pdf")
            try:
                from docx2pdf import convert
                convert(docx_path, pdf_path)
                print(f"[OK] PDF-файл збережено: {os.path.abspath(pdf_path)}")
            except Exception as e:
                print(f"[Увага] Не вдалося конвертувати у PDF ({e}). Збережено Word: {os.path.abspath(docx_path)}")


def main():
    print("=== КОНСОЛЬНИЙ ПАРСЕР INSTAGRAM ===")

    # Перевірка наявності підключення до Docker
    db_stats = database.get_db_stats()
    if db_stats["connected"]:
        print(f"[БД] PostgreSQL у Docker підключено (порт 5433). Збережено: {db_stats['profiles']} проф., {db_stats['posts']} постів.")
    else:
        print("[БД] Docker офлайн — дані зберігаються в оперативній пам'яті (Pandas).")

    print("\nЯк завантажити початкові дані?")
    print("1 - Ввести посилання на профіль Instagram")
    print("2 - Завантажити готові тестові дані (без очікування)")
    start_choice = input("Ваш вибір (1 або 2): ").strip()

    if start_choice == "1":
        df_prof, df_posts, df_comm = ask_and_get_profile()
    else:
        df_prof, df_posts, df_comm = load_demo_data()

    while True:
        p_len = len(df_prof) if df_prof is not None else 0
        posts_len = len(df_posts) if df_posts is not None else 0
        comm_len = len(df_comm) if df_comm is not None else 0

        print("\n================ ГОЛОВНЕ МЕНЮ ================")
        print(f"У пам'яті: Профілів ({p_len}), Постів ({posts_len}), Коментарів ({comm_len})")
        print("1 - Вивести таблицю з коментарями")
        print("2 - Вивести таблицю з даними профілю та описом (біо)")
        print("3 - Вивести таблицю з постами та описами постів")
        print("4 - Вивести пости разом із їхніми коментарями")
        print("5 - Експорт у файл (вибір формату та теки)")
        print("6 - Зібрати інший профіль (з автоматичною перевіркою БД)")
        print("7 - Імпортувати коментарі з файлу (CSV / Excel / JSON) без входу в акаунт")
        print("0 - Вихід")

        choice = input("Оберіть дію (0-7): ").strip()

        if choice == "1":
            print("\n--- ТАБЛИЦЯ КОМЕНТАРІВ ---")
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
            df_comm = import_comments_from_file(df_comm, df_posts)
        elif choice == "0":
            print("\nРоботу завершено.")
            break
        else:
            print("Невірний вибір, спробуйте ще раз.")


if __name__ == "__main__":
    main()
