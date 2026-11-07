import os
import re
import time
import pandas as pd
import instaloader
from docx import Document
from docx.shared import Pt, RGBColor
from sqlalchemy import create_engine

# Підключення до локального контейнера PostgreSQL (порт 5433)
DB_URL = "postgresql+psycopg2://postgres:postgres@localhost:5433/instagram_nlp"


def get_username(link: str) -> str:
    """Витягує чистий нікнейм із посилання на профіль Instagram."""
    link = link.strip()
    match = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if match:
        username = match.group(1)
        if username not in {"p", "reel", "tv", "stories", "explore"}:
            return username
    return link.lstrip("@").split("/")[0].split("?")[0]


def clean_xml_text(text: str) -> str:
    """Очищує текст від невидимих спецсимволів, які можуть ламати Word або Excel."""
    if not text:
        return ""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text)).strip()


def print_clean_table(df: pd.DataFrame, max_col_width: int = 55):
    """Рівно і красиво виводить таблицю в консоль (прибирає переноси рядків для екрана)."""
    if df.empty:
        print("Даних поки немає.")
        return

    display_df = df.copy()
    for col in display_df.columns:
        display_df[col] = (
            display_df[col]
            .astype(str)
            .str.replace(r"[\r\n]+", " ", regex=True)
            .str.strip()
            .apply(lambda s: s[:max_col_width] + "..." if len(s) > max_col_width else s)
        )
    print(display_df.to_string(index=False))


def save_to_postgres(df_prof, df_posts, df_comm):
    """Автоматично зберігає всі 3 таблиці в контейнер PostgreSQL."""
    try:
        engine = create_engine(DB_URL)
        saved_any = False
        if not df_prof.empty:
            df_prof.to_sql("profiles", engine, if_exists="append", index=False)
            saved_any = True
        if not df_posts.empty:
            df_posts.to_sql("posts", engine, if_exists="append", index=False)
            saved_any = True
        if not df_comm.empty:
            df_comm.to_sql("comments", engine, if_exists="append", index=False)
            saved_any = True

        if saved_any:
            print("[БД] Дані успішно збережено в контейнер PostgreSQL (порт 5433)!")
    except Exception as e:
        print(f"[БД Помилка] Не вдалося записати в контейнер: {e}")


def load_from_postgres():
    """Завантажує всі збережені раніше дані напряму з контейнера PostgreSQL."""
    try:
        engine = create_engine(DB_URL)
        df_prof = pd.read_sql("SELECT * FROM profiles", engine)
        df_posts = pd.read_sql("SELECT * FROM posts", engine)
        df_comm = pd.read_sql("SELECT * FROM comments", engine)
        print(
            f"[БД] Завантажено з контейнера: Профілів ({len(df_prof)}), "
            f"Постів ({len(df_posts)}), Коментарів ({len(df_comm)})"
        )
        return df_prof, df_posts, df_comm
    except Exception as e:
        print(f"[БД Інфо] Не вдалося прочитати таблиці з БД (можливо, вони ще порожні): {e}")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()


def extract_public_comments_fallback(post) -> list:
    """Намагається витягнути доступні прев'ю-коментарі з JSON-вузла поста без входу в акаунт."""
    extracted = []
    try:
        node = getattr(post, "_node", {})
        for key in ("edge_media_to_comment", "edge_media_to_parent_comment", "edge_media_preview_comment"):
            edges = node.get(key, {}).get("edges", [])
            for edge in edges:
                c_node = edge.get("node", {})
                text = clean_xml_text(c_node.get("text", ""))
                author = c_node.get("owner", {}).get("username", "unknown")
                if text:
                    extracted.append({
                        "shortcode": post.shortcode,
                        "author": author,
                        "comment_text": text
                    })
            if extracted:
                break
    except Exception:
        pass
    return extracted


def parse_profile(url, max_posts=None, max_comments=50):
    """Збирає профіль, усі пости (або за лімітом) та доступні коментарі за посиланням."""
    username = get_username(url)
    L = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        save_metadata=False,
        quiet=True
    )

    profiles, posts, comments = [], [], []
    print(f"\nЗбираємо дані для @{username}...")

    try:
        profile = instaloader.Profile.from_username(L.context, username)

        # 1. Дані профілю та опис (біо)
        profiles.append({
            "username": profile.username,
            "full_name": clean_xml_text(profile.full_name),
            "bio": clean_xml_text(profile.biography),
            "followers": profile.followers,
            "posts_count": profile.mediacount,
            "profile_url": f"https://www.instagram.com/{profile.username}/"
        })
        print(f"[OK] Профіль @{profile.username}: усього публікацій у профілі — {profile.mediacount}")

        # 2. Пости та описи постів (без жорсткого ліміту в 5 постів)
        closed_comments_warned = False
        for i, post in enumerate(profile.get_posts()):
            if max_posts is not None and i >= max_posts:
                break

            post_url = f"https://www.instagram.com/p/{post.shortcode}/"
            posts.append({
                "username": profile.username,
                "shortcode": post.shortcode,
                "post_caption": clean_xml_text(post.caption or ""),
                "likes": post.likes,
                "comments_count": post.comments,
                "post_url": post_url
            })
            print(f"  -> Оброблено пост {i + 1}: [{post.shortcode}] (Лайків: {post.likes})")

            # 3. Коментарі під постом (спроба прямого збору + резервний без входу)
            collected_for_post = 0
            try:
                for j, comm in enumerate(post.get_comments()):
                    if max_comments is not None and j >= max_comments:
                        break
                    comments.append({
                        "shortcode": post.shortcode,
                        "author": comm.owner.username,
                        "comment_text": clean_xml_text(comm.text)
                    })
                    collected_for_post += 1
            except Exception:
                # Якщо Instagram закрив список коментарів без логіна — пробуємо витягнути прев'ю з вузла
                fallback_comms = extract_public_comments_fallback(post)
                comments.extend(fallback_comms)
                collected_for_post += len(fallback_comms)
                if not closed_comments_warned and collected_for_post == 0:
                    print("  [!] Instagram приховує повний список коментарів без входу (використовуйте пункт 6 для імпорту з файлу).")
                    closed_comments_warned = True

            time.sleep(1.2)

    except Exception as e:
        print(f"[Помилка парсингу]: {e}")

    df_prof = pd.DataFrame(profiles)
    df_posts = pd.DataFrame(posts)
    df_comm = pd.DataFrame(comments)

    save_to_postgres(df_prof, df_posts, df_comm)
    return df_prof, df_posts, df_comm


def import_comments_from_file(df_comm_existing: pd.DataFrame) -> pd.DataFrame:
    """Імпортує коментарі з файлу CSV, Excel (.xlsx) або JSON без входу в акаунт Instagram."""
    print("\n--- ІМПОРТ КОМЕНТАРІВ ІЗ ФАЙЛУ (БЕЗ ВХОДУ В АКАУНТ) ---")
    file_path = input("Введіть шлях до файлу з коментарями (.csv, .xlsx або .json): ").strip().strip('"')

    if not os.path.exists(file_path):
        print("[Помилка] Файл не знайдено. Перевірте правильність шляху.")
        return df_comm_existing

    try:
        if file_path.endswith(".csv"):
            raw_df = pd.read_csv(file_path)
        elif file_path.endswith((".xlsx", ".xls")):
            raw_df = pd.read_excel(file_path)
        elif file_path.endswith(".json"):
            raw_df = pd.read_json(file_path)
        else:
            print("[Помилка] Підтримуються лише формати .csv, .xlsx та .json")
            return df_comm_existing

        if raw_df.empty:
            print("[Увага] Обраний файл порожній.")
            return df_comm_existing

        # Автоматичне розпізнавання колонок (навіть якщо вони з браузерного розширення)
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

        if " shortcode" not in raw_df.columns and "shortcode" not in raw_df.columns:
            default_post = input("Вкажіть код або назву поста для цих коментарів (Enter = Imported_Post): ").strip()
            raw_df["shortcode"] = default_post if default_post else "Imported_Post"
        if "author" not in raw_df.columns:
            raw_df["author"] = "unknown_user"
        if "comment_text" not in raw_df.columns:
            # Беремо останню текстову колонку як текст коментаря
            raw_df["comment_text"] = raw_df.iloc[:, -1].astype(str)

        clean_Imported = raw_df[["shortcode", "author", "comment_text"]].copy()
        clean_Imported["comment_text"] = clean_Imported["comment_text"].apply(clean_xml_text)

        # Зберігаємо імпортовані коментарі одразу в контейнер PostgreSQL
        save_to_postgres(pd.DataFrame(), pd.DataFrame(), clean_Imported)

        updated_comm = pd.concat([df_comm_existing, clean_Imported], ignore_index=True)
        print(f"[OK] Успішно імпортовано {len(clean_Imported)} коментарів!")
        return updated_comm

    except Exception as e:
        print(f"[Помилка імпорту файлу]: {e}")
        return df_comm_existing


def load_demo_data():
    """Тестові дані для швидкої перевірки меню та експорту."""
    df_prof = pd.DataFrame([{
        "username": "coffee_lviv",
        "full_name": "Кав'ярня Львів",
        "bio": "Свіжа кава щодня. Доставка по Україні. Замовлення в Direct.",
        "followers": 14500,
        "posts_count": 120,
        "profile_url": "https://www.instagram.com/coffee_lviv/"
    }])
    df_posts = pd.DataFrame([
        {
            "username": "coffee_lviv",
            "shortcode": "Post_1",
            "post_caption": "Нова арабіка з Ефіопії вже в наявності! Яка ваша улюблена кава?",
            "likes": 430,
            "comments_count": 2,
            "post_url": "https://www.instagram.com/p/Post_1/"
        },
        {
            "username": "coffee_lviv",
            "shortcode": "Post_2",
            "post_caption": "Розіграш пачки кави! Відмічай друга в коментарях.",
            "likes": 890,
            "comments_count": 2,
            "post_url": "https://www.instagram.com/p/Post_2/"
        }
    ])
    df_comm = pd.DataFrame([
        {"shortcode": "Post_1", "author": "anya.tvtv", "comment_text": "Яка ціна за 250 грамів і чи є доставка?"},
        {"shortcode": "Post_2", "author": "katya_123", "comment_text": "Беру участь! @anya.tvtv"}
    ])

    save_to_postgres(df_prof, df_posts, df_comm)
    return df_prof, df_posts, df_comm


def export_data(df_prof, df_posts, df_comm):
    """Охайний експорт у Excel/CSV, Word (.docx) або PDF (.pdf) із вибором теки."""
    print("\n--- ОБЕРІТЬ ФОРМАТ ЕКСПОРТУ ---")
    print("1 - Таблиця Excel (.xlsx) та CSV")
    print("2 - Документ Word (.docx)")
    print("3 - Документ PDF (.pdf)")
    fmt = input("Ваш вибір (1, 2 або 3): ").strip()

    folder = input("Введіть шлях до теки (або натисніть Enter для поточної теки): ").strip().strip('"')
    if not folder:
        folder = "."
    os.makedirs(folder, exist_ok=True)

    if fmt == "1":
        excel_path = os.path.join(folder, "instagram_data.xlsx")
        with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
            df_prof.to_excel(writer, index=False, sheet_name="Профіль")
            df_posts.to_excel(writer, index=False, sheet_name="Пости")
            df_comm.to_excel(writer, index=False, sheet_name="Коментарі")

            # Автоматичне розширення колонок в Excel, щоб текст не обрізався
            for sheet_name in writer.sheets:
                worksheet = writer.sheets[sheet_name]
                for col in worksheet.columns:
                    max_len = max((len(str(cell.value or "")) for cell in col), default=12)
                    col_letter = col[0].column_letter
                    worksheet.column_dimensions[col_letter].width = min(max(max_len + 4, 14), 65)

        df_prof.to_csv(os.path.join(folder, "profiles.csv"), index=False, encoding="utf-8-sig")
        df_posts.to_csv(os.path.join(folder, "posts.csv"), index=False, encoding="utf-8-sig")
        df_comm.to_csv(os.path.join(folder, "comments.csv"), index=False, encoding="utf-8-sig")
        print(f"[OK] Таблиці ідеально збережено у теку: {os.path.abspath(folder)}")

    elif fmt in ("2", "3"):
        docx_path = os.path.join(folder, "instagram_report.docx")
        doc = Document()

        title = doc.add_heading("Звіт зі збору текстових даних з Instagram", level=0)
        title.runs[0].font.color.rgb = RGBColor(30, 58, 138)

        doc.add_heading("1. Дані профілю та опис (Біо)", level=1)
        if df_prof.empty:
            doc.add_paragraph("Дані профілю відсутні.")
        else:
            for _, r in df_prof.iterrows():
                p = doc.add_paragraph()
                p.add_run("Нікнейм: ").bold = True
                p.add_run(f"@{r['username']} ({r['full_name']})\n")
                p.add_run("Підписників: ").bold = True
                p.add_run(f"{r['followers']} | ")
                p.add_run("Усього постів у профілі: ").bold = True
                p.add_run(f"{r['posts_count']}\n")
                p.add_run("Посилання: ").bold = True
                p.add_run(f"{r['profile_url']}\n")
                p.add_run("Опис профілю (Біо):\n").bold = True
                p.add_run(clean_xml_text(r["bio"]) or "(Без опису)")

        doc.add_heading("2. Пости та описи постів", level=1)
        if df_posts.empty:
            doc.add_paragraph("Пости відсутні.")
        else:
            for idx, r in df_posts.iterrows():
                p = doc.add_paragraph()
                head_run = p.add_run(f"Пост #{idx + 1} [{r['shortcode']}] — Лайків: {r['likes']} | Коментарів: {r['comments_count']}\n")
                head_run.bold = True
                head_run.font.size = Pt(11)
                p.add_run("Посилання: ").bold = True
                p.add_run(f"{r['post_url']}\n")
                p.add_run("Текст допису:\n").bold = True
                p.add_run(clean_xml_text(r["post_caption"]) or "(Без тексту)")

        doc.add_heading("3. Коментарі під постами", level=1)
        if df_comm.empty:
            doc.add_paragraph("Коментарі відсутні.")
        else:
            for _, r in df_comm.iterrows():
                item = doc.add_paragraph(style="List Bullet")
                item.add_run(f"[{r['shortcode']}] @{r['author']}: ").bold = True
                item.add_run(clean_xml_text(r["comment_text"]))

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
                print(f"[Увага] Не вдалося конвертувати у PDF ({e}). Збережено готовий Word: {os.path.abspath(docx_path)}")


def ask_and_parse():
    """Допоміжна функція запиту посилання та кількості постів."""
    url = input("Введіть посилання на профіль Instagram: ").strip()
    limit_str = input("Скільки постів завантажити? (Натисніть Enter, щоб зібрати ВСІ доступні): ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    return parse_profile(url, max_posts=max_posts)


def main():
    df_prof = pd.DataFrame()
    df_posts = pd.DataFrame()
    df_comm = pd.DataFrame()

    print("=== КОНСОЛЬНИЙ ПАРСЕР INSTAGRAM ===")
    print("Як завантажити початкові дані?")
    print("1 - Ввести посилання на профіль Instagram")
    print("2 - Завантажити готові тестові дані (без очікування)")
    print("3 - Завантажити раніше збережені дані з контейнера PostgreSQL")
    start_choice = input("Ваш вибір (1, 2 або 3): ").strip()

    if start_choice == "1":
        df_prof, df_posts, df_comm = ask_and_parse()
    elif start_choice == "3":
        df_prof, df_posts, df_comm = load_from_postgres()
    else:
        df_prof, df_posts, df_comm = load_demo_data()

    while True:
        print("\n================ ГОЛОВНЕ МЕНЮ ================")
        print(f"У пам'яті: Профілів ({len(df_prof)}), Постів ({len(df_posts)}), Коментарів ({len(df_comm)})")
        print("1 - Вивести таблицю з коментарями")
        print("2 - Вивести таблицю з даними профілю та описом (біо)")
        print("3 - Вивести таблицю з постами та описами постів")
        print("4 - Експорт у файл (вибір формату та теки)")
        print("5 - Зібрати дані з іншого посилання")
        print("6 - Імпортувати коментарі з файлу (CSV / Excel / JSON) без входу в акаунт")
        print("7 - Підвантажити всі накопичені дані з БД PostgreSQL (Docker)")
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
            export_data(df_prof, df_posts, df_comm)
        elif choice == "5":
            df_prof, df_posts, df_comm = ask_and_parse()
        elif choice == "6":
            df_comm = import_comments_from_file(df_comm)
        elif choice == "7":
            df_prof, df_posts, df_comm = load_from_postgres()
        elif choice == "0":
            print("Роботу завершено.")
            break
        else:
            print("Невірний вибір, спробуйте ще раз.")


if __name__ == "__main__":
    main()