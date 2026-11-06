import os
import re
import time
import pandas as pd
import instaloader
from docx import Document
from sqlalchemy import create_engine

# Підключення до контейнера PostgreSQL (порт 5433)
DB_URL = "postgresql+psycopg2://postgres:postgres@localhost:5433/instagram_nlp"


def get_username(link: str) -> str:
    """Витягує чистий нікнейм із посилання на профіль Instagram."""
    link = link.strip()
    match = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if match:
        return match.group(1)
    return link.lstrip("@").split("/")[0]


def save_to_postgres(df_prof, df_posts, df_comm):
    """Автоматично зберігає всі 3 таблиці в контейнер PostgreSQL."""
    try:
        engine = create_engine(DB_URL)
        if not df_prof.empty:
            df_prof.to_sql("profiles", engine, if_exists="append", index=False)
        if not df_posts.empty:
            df_posts.to_sql("posts", engine, if_exists="append", index=False)
        if not df_comm.empty:
            df_comm.to_sql("comments", engine, if_exists="append", index=False)
        print("[БД] Дані успішно збережено в контейнер PostgreSQL!")
    except Exception as e:
        print(f"[БД Помилка] Не вдалося записати в контейнер: {e}")


def parse_profile(url, max_posts=5, max_comments=20):
    """Збирає профіль, пости та коментарі за посиланням."""
    username = get_username(url)
    L = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        save_metadata=False,
    )

    profiles, posts, comments = [], [], []
    print(f"\nЗбираємо дані для @{username}...")

    try:
        profile = instaloader.Profile.from_username(L.context, username)

        # 1. Дані профілю та опис (біо)
        profiles.append({
            "username": profile.username,
            "full_name": profile.full_name,
            "bio": profile.biography,
            "followers": profile.followers,
            "posts_count": profile.mediacount,
            "profile_url": f"https://www.instagram.com/{profile.username}/"
        })

        # 2. Пости та описи постів
        for i, post in enumerate(profile.get_posts()):
            if i >= max_posts:
                break

            post_url = f"https://www.instagram.com/p/{post.shortcode}/"
            posts.append({
                "username": profile.username,
                "shortcode": post.shortcode,
                "post_caption": post.caption or "",
                "likes": post.likes,
                "comments_count": post.comments,
                "post_url": post_url
            })

            # 3. Коментарі під постом
            try:
                for j, comm in enumerate(post.get_comments()):
                    if j >= max_comments:
                        break
                    comments.append({
                        "shortcode": post.shortcode,
                        "author": comm.owner.username,
                        "comment_text": comm.text
                    })
            except Exception:
                print(f"  [!] Коментарі до поста {post.shortcode} закриті без входу в акаунт.")

            time.sleep(1)

    except Exception as e:
        print(f"[Помилка парсингу]: {e}")

    df_prof = pd.DataFrame(profiles)
    df_posts = pd.DataFrame(posts)
    df_comm = pd.DataFrame(comments)

    save_to_postgres(df_prof, df_posts, df_comm)
    return df_prof, df_posts, df_comm


def load_demo_data():
    """Прості тестові дані для перевірки меню та експорту."""
    df_prof = pd.DataFrame([{
        "username": "coffee_lviv",
        "full_name": "Кав'ярня Львів",
        "bio": "Свіжа кава щодня. Доставка по Україні.",
        "followers": 14500,
        "posts_count": 120,
        "profile_url": "https://www.instagram.com/coffee_lviv/"
    }])
    df_posts = pd.DataFrame([
        {
            "username": "coffee_lviv",
            "shortcode": "Post_1",
            "post_caption": "Нова арабіка з Ефіопії вже в наявності!",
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
        {"shortcode": "Post_1", "author": "anya.tvtv", "comment_text": "Яка ціна за 250 грамів?"},
        {"shortcode": "Post_2", "author": "katya_123", "comment_text": "Беру участь! @anya.tvtv"}
    ])

    save_to_postgres(df_prof, df_posts, df_comm)
    return df_prof, df_posts, df_comm


def export_data(df_prof, df_posts, df_comm):
    """Меню вибору формату та теки для збереження файлу."""
    print("\n--- ОБЕРІТЬ ФОРМАТ ЕКСПОРТУ ---")
    print("1 - Таблиця Excel (.xlsx) та CSV")
    print("2 - Документ Word (.docx)")
    print("3 - Документ PDF (.pdf)")
    fmt = input("Ваш вибір (1, 2 або 3): ").strip()

    folder = input("Введіть шлях до теки (або натисніть Enter для поточної теки): ").strip()
    if not folder:
        folder = "."
    os.makedirs(folder, exist_ok=True)

    if fmt == "1":
        excel_path = os.path.join(folder, "instagram_data.xlsx")
        with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
            df_prof.to_excel(writer, index=False, sheet_name="Профіль")
            df_posts.to_excel(writer, index=False, sheet_name="Пости")
            df_comm.to_excel(writer, index=False, sheet_name="Коментарі")

        df_prof.to_csv(os.path.join(folder, "profiles.csv"), index=False, encoding="utf-8-sig")
        df_posts.to_csv(os.path.join(folder, "posts.csv"), index=False, encoding="utf-8-sig")
        df_comm.to_csv(os.path.join(folder, "comments.csv"), index=False, encoding="utf-8-sig")
        print(f"[OK] Таблиці збережено у теку: {os.path.abspath(folder)}")

    elif fmt in ("2", "3"):
        docx_path = os.path.join(folder, "instagram_report.docx")
        doc = Document()
        doc.add_heading("Зібрані дані з Instagram", level=0)

        doc.add_heading("1. Дані профілю та біо", level=1)
        for _, r in df_prof.iterrows():
            doc.add_paragraph(
                f"Нікнейм: @{r['username']} ({r['full_name']})\n"
                f"Підписників: {r['followers']}\n"
                f"Опис (Біо): {r['bio']}"
            )

        doc.add_heading("2. Пости та описи постів", level=1)
        for _, r in df_posts.iterrows():
            doc.add_paragraph(
                f"Пост [{r['shortcode']}] (Лайків: {r['likes']}):\n"
                f"Опис: {r['post_caption']}"
            )

        doc.add_heading("3. Коментарі постів", level=1)
        for _, r in df_comm.iterrows():
            doc.add_paragraph(
                f"[{r['shortcode']}] @{r['author']}: {r['comment_text']}",
                style="List Bullet"
            )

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
    df_prof = pd.DataFrame()
    df_posts = pd.DataFrame()
    df_comm = pd.DataFrame()

    print("=== ПРОСТИЙ КОНСОЛЬНИЙ ПАРСЕР INSTAGRAM ===")
    print("Як завантажити початкові дані?")
    print("1 - Ввести посилання на профіль Instagram")
    print("2 - Завантажити готові тестові дані (без очікування)")
    start_choice = input("Ваш вибір (1 або 2): ").strip()

    if start_choice == "1":
        url = input("Введіть посилання на профіль: ").strip()
        df_prof, df_posts, df_comm = parse_profile(url)
    else:
        df_prof, df_posts, df_comm = load_demo_data()

    # Головне меню програми
    while True:
        print("\n================ ГОЛОВНЕ МЕНЮ ================")
        print(f"У пам'яті: Профілів ({len(df_prof)}), Постів ({len(df_posts)}), Коментарів ({len(df_comm)})")
        print("1 - Вивести таблицю з коментарями")
        print("2 - Вивести таблицю з даними профілю та описом (біо)")
        print("3 - Вивести таблицю з постами та описами постів")
        print("4 - Експорт у файл (вибір формату та теки)")
        print("5 - Зібрати дані з іншого посилання")
        print("0 - Вихід")

        choice = input("Оберіть дію (0-5): ").strip()

        if choice == "1":
            print("\n--- ТАБЛИЦЯ КОМЕНТАРІВ ---")
            print(df_comm.to_string(index=False) if not df_comm.empty else "Коментарів немає.")
        elif choice == "2":
            print("\n--- ТАБЛИЦЯ ДАНИХ ПРОФІЛЮ ---")
            print(df_prof.to_string(index=False) if not df_prof.empty else "Даних профілю немає.")
        elif choice == "3":
            print("\n--- ТАБЛИЦЯ ПОСТІВ ---")
            print(df_posts.to_string(index=False) if not df_posts.empty else "Постів немає.")
        elif choice == "4":
            export_data(df_prof, df_posts, df_comm)
        elif choice == "5":
            url = input("Введіть нове посилання на профіль: ").strip()
            df_prof, df_posts, df_comm = parse_profile(url)
        elif choice == "0":
            print("Роботу завершено.")
            break
        else:
            print("Невірний вибір, спробуйте ще раз.")


if __name__ == "__main__":
    main()