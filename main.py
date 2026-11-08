import os
import sys
import re
import time
import subprocess
import pandas as pd
import instaloader
from docx import Document
from docx.shared import Pt, RGBColor

# Забезпечення стабільного виводу українських літер та спецсимволів у термінал Windows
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
import nlp_engine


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
    """Безпечно перетворює будь-яке значення у чистий текст без некоректних XML-символів."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    text_val = str(val)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text_val).strip()


def print_clean_table(df: pd.DataFrame, max_col_width: int = 40):
    """
    Виводить красиву вирівняну таблицю з рамками.
    Гарантовано безпечний для будь-яких типів даних (числа, float, NaN, None, текст).
    """
    if df is None or df.empty:
        print("\n[Дані відсутні або таблиця порожня]\n")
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

    # Розрахунок оптимальної ширини колонок
    col_widths = [len(c) for c in cols]
    for row in formatted_rows:
        for idx, cell in enumerate(row):
            if len(cell) > col_widths[idx]:
                col_widths[idx] = len(cell)

    sep_top = "+-" + "-+-".join("-" * w for w in col_widths) + "-+"
    header_line = "| " + " | ".join(cols[i].ljust(col_widths[i]) for i in range(len(cols))) + " |"
    sep_mid = "+=" + "=+=".join("=" * w for w in col_widths) + "=+"
    sep_bot = "+-" + "-+-".join("-" * w for w in col_widths) + "-+"

    print(sep_top)
    print(header_line)
    print(sep_mid)
    for row in formatted_rows:
        print("| " + " | ".join(row[i].ljust(col_widths[i]) for i in range(len(cols))) + " |")
    print(sep_bot)
    print(f"Усього записів: {len(df)}")


def print_post_comment_tree(df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Виводить деревовидну структуру: пост і безпосередньо під ним усі його коментарі."""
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
        caption = clean_xml_text(post_row.get("post_caption", "") or "(Без опису)")

        # Коментарі до цього поста
        post_comments = (
            df_comm[df_comm["shortcode"].astype(str) == sc]
            if df_comm is not None and not df_comm.empty else pd.DataFrame()
        )

        print(f"\n[ПОСТ #{idx}] Код: [{sc}] | Лайків: {likes} | Коментарів за даними Instagram: {c_count}")
        print(f"  Опис: {caption[:110]}..." if len(caption) > 110 else f"  Опис: {caption}")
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
    """Витягує доступні прев'ю-коментарі з GraphQL-вузла без входу в обліковий запис."""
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


def parse_profile(url: str, max_posts=None, max_comments=None):
    """
    Збирає профіль, публікації та коментарі за допомогою Instaloader.
    Підтримує безпечний fallback прев'ю-коментарів і одразу зберігає в БД.
    """
    username = get_username(url)
    L = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        save_metadata=False,
        quiet=True
    )

    profiles, posts, comments = [], [], []
    print(f"\n[Парсинг] Збираємо свіжі дані з Instagram для @{username}...")

    try:
        profile = instaloader.Profile.from_username(L.context, username)
        followers = profile.followers or 0
        bio = clean_xml_text(profile.biography)
        full_name = clean_xml_text(profile.full_name)

        # Безпечне отримання кількості постів без None у логах
        raw_mediacount = getattr(profile, "mediacount", None)

        print(f"[OK] Профіль @{profile.username} знайдено! Підписників: {followers}")
        closed_comments_warned = False

        for i, post in enumerate(profile.get_posts()):
            if max_posts is not None and i >= max_posts:
                break

            post_url = f"https://www.instagram.com/p/{post.shortcode}/"
            caption = clean_xml_text(post.caption or "")
            likes = post.likes if post.likes is not None else 0
            comm_cnt = post.comments if post.comments is not None else 0

            posts.append({
                "username": profile.username,
                "shortcode": post.shortcode,
                "post_caption": caption,
                "likes": likes,
                "comments_count": comm_cnt,
                "post_url": post_url
            })
            print(f"  -> Оброблено пост {i + 1}: [{post.shortcode}] (Лайків: {likes}, Коментарів: {comm_cnt})")

            # Збір коментарів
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
                fallback_comms = extract_public_comments_fallback(post)
                comments.extend(fallback_comms)
                collected_for_post += len(fallback_comms)
                if not closed_comments_warned and collected_for_post == 0:
                    print("  [!] Instagram приховує повний список коментарів без входу (доступний імпорт із файлу).")
                    closed_comments_warned = True

            time.sleep(1.0)

        final_posts_count = raw_mediacount if (raw_mediacount is not None and raw_mediacount > 0) else len(posts)

        profiles.append({
            "username": profile.username,
            "full_name": full_name,
            "bio": bio,
            "followers": followers,
            "posts_count": final_posts_count,
            "profile_url": f"https://www.instagram.com/{profile.username}/"
        })

    except Exception as e:
        print(f"[Помилка парсингу Instagram]: {e}")

    df_prof = pd.DataFrame(profiles)
    df_posts = pd.DataFrame(posts)
    df_comm = pd.DataFrame(comments)

    # Збереження в PostgreSQL
    saved, msg = database.save_to_postgres(df_prof, df_posts, df_comm)
    if saved:
        print(f"[БД] {msg}")

    return df_prof, df_posts, df_comm


def import_comments_from_file(df_comm_existing: pd.DataFrame, df_posts_existing: pd.DataFrame) -> pd.DataFrame:
    """Імпортує коментарі з файлу CSV, Excel (.xlsx) або JSON без входу в Instagram."""
    print("\n--- ІМПОРТ КОМЕНТАРІВ ІЗ ФАЙЛУ ---")
    file_path = input("Введіть шлях до файлу (.csv, .xlsx або .json): ").strip().strip('"')

    if not os.path.exists(file_path):
        print("[Помилка] Файл не знайдено за вказаним шляхом.")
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

        # Нормалізація колонок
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

        # Збереження імпортованих коментарів у БД
        database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), clean_imported)

        updated_comm = pd.concat([df_comm_existing, clean_imported], ignore_index=True)
        updated_comm = updated_comm.drop_duplicates(subset=["shortcode", "author", "comment_text"], keep="first")
        print(f"[OK] Успішно імпортовано {len(clean_imported)} коментарів!")
        return updated_comm

    except Exception as e:
        print(f"[Помилка імпорту файлу]: {e}")
        return df_comm_existing


def load_demo_data():
    """Тестові дані кав'ярні для миттєвої перевірки функцій без парсингу."""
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


def generate_docx_report(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame, docx_path: str = "instagram_report.docx") -> str:
    """Генерує документ Word (.docx), де коментарі розміщуються безпосередньо під своїм постом."""
    doc = Document()

    title = doc.add_heading("Звіт зі збору текстових даних з Instagram", level=0)
    title.runs[0].font.color.rgb = RGBColor(30, 58, 138)

    # Блок 1. Профіль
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
            p.add_run("Кількість публікацій: ").bold = True
            p.add_run(f"{r.get('posts_count', 0)}\n")
            p.add_run("Посилання на профіль: ").bold = True
            p.add_run(f"{r.get('profile_url', '')}\n")
            p.add_run("Опис профілю (Біо):\n").bold = True
            p.add_run(clean_xml_text(r.get("bio", "")) or "(Без опису)")

    # Блок 2. Пости та коментарі під ними
    doc.add_heading("2. Публікації та коментарі під ними", level=1)
    if df_posts is None or df_posts.empty:
        doc.add_paragraph("Публікації відсутні.")
    else:
        for idx, r in enumerate(df_posts.to_dict("records"), start=1):
            sc = str(r.get("shortcode", ""))
            p = doc.add_paragraph()
            head_run = p.add_run(
                f"Пост #{idx} [{sc}] — Лайків: {r.get('likes', 0)} | Коментарів: {r.get('comments_count', 0)}\n"
            )
            head_run.bold = True
            head_run.font.size = Pt(11)
            p.add_run("Посилання: ").bold = True
            p.add_run(f"{r.get('post_url', '')}\n")
            p.add_run("Текст допису:\n").bold = True
            p.add_run(clean_xml_text(r.get("post_caption", "")) or "(Без тексту)")

            # Коментарі під цим постом
            post_comms = (
                df_comm[df_comm["shortcode"].astype(str) == sc]
                if df_comm is not None and not df_comm.empty else pd.DataFrame()
            )
            c_head = doc.add_paragraph()
            c_head.add_run(f"Коментарі під постом [{sc}] ({len(post_comms)} шт.):").bold = True

            if post_comms.empty:
                doc.add_paragraph("Коментарі відсутні або приховані Instagram.", style="List Bullet")
            else:
                for _, c_row in post_comms.iterrows():
                    item = doc.add_paragraph(style="List Bullet")
                    item.add_run(f"@{c_row.get('author', 'unknown')}: ").bold = True
                    item.add_run(clean_xml_text(c_row.get("comment_text", "")))

    doc.save(docx_path)
    return os.path.abspath(docx_path)


def generate_excel_report(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame, excel_path: str = "instagram_data.xlsx") -> str:
    """Генерує файл Excel (.xlsx з 3 аркушами) з автоматичною шириною колонок."""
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
    return os.path.abspath(excel_path)


def export_data(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """
    Інтерактивний консольний експорт у 4 формати:
    1 - Excel (.xlsx з 3 аркушами) та CSV
    2 - Документ Word (.docx) — коментарі розміщуються під кожним постом
    3 - Документ PDF (.pdf)
    """
    print("\n--- ОБЕРІТЬ ФОРМАТ ЕКСПОРТУ ---")
    print("1 - Таблиця Excel (.xlsx) та 3 файли CSV")
    print("2 - Документ Word (.docx) з коментарями під кожним постом")
    print("3 - Документ PDF (.pdf)")
    fmt = input("Ваш вибір (1, 2 або 3): ").strip()

    folder = input("Введіть шлях до теки для збереження (Enter = поточна тека): ").strip().strip('"')
    if not folder:
        folder = "."
    os.makedirs(folder, exist_ok=True)

    if fmt == "1":
        excel_path = os.path.join(folder, "instagram_data.xlsx")
        generate_excel_report(df_prof, df_posts, df_comm, excel_path)

        (df_prof if df_prof is not None else pd.DataFrame()).to_csv(os.path.join(folder, "profiles.csv"), index=False, encoding="utf-8-sig")
        (df_posts if df_posts is not None else pd.DataFrame()).to_csv(os.path.join(folder, "posts.csv"), index=False, encoding="utf-8-sig")
        (df_comm if df_comm is not None else pd.DataFrame()).to_csv(os.path.join(folder, "comments.csv"), index=False, encoding="utf-8-sig")
        print(f"[OK] Успішно експортовано Excel та CSV у: {os.path.abspath(folder)}")

    elif fmt in ("2", "3"):
        docx_path = os.path.join(folder, "instagram_report.docx")
        generate_docx_report(df_prof, df_posts, df_comm, docx_path)

        if fmt == "2":
            print(f"[OK] Документ Word успішно створено: {os.path.abspath(docx_path)}")
        else:
            pdf_path = os.path.join(folder, "instagram_report.pdf")
            try:
                from docx2pdf import convert
                convert(docx_path, pdf_path)
                print(f"[OK] Документ PDF успішно створено: {os.path.abspath(pdf_path)}")
            except Exception as e:
                print(f"[Увага] Не вдалося автоматично конвертувати у PDF ({e}). Документ Word збережено: {os.path.abspath(docx_path)}")


def run_linguistic_analysis(df_posts: pd.DataFrame, df_comm: pd.DataFrame):
    """Консольний модуль лінгвістичного аналізу та пошуку Okapi BM25."""
    print("\n" + "=" * 55)
    print("      ЛІНГВІСТИЧНИЙ АНАЛІЗ ТА ПОШУК OKAPI BM25")
    print("=" * 55)

    all_texts = []
    if df_comm is not None and not df_comm.empty:
        all_texts.extend(df_comm["comment_text"].dropna().tolist())
    if df_posts is not None and not df_posts.empty:
        all_texts.extend(df_posts["post_caption"].dropna().tolist())

    if not all_texts:
        print("[Увага] Немає текстів для аналізу. Спочатку збережіть або завантажте дані.")
        return

    # 1. Частотний аналіз
    top_words = nlp_engine.get_word_frequencies(all_texts, top_n=15)
    print("\n--- Топ-15 найчастіших лем (базових слів української мови) ---")
    for rank, (word, count) in enumerate(top_words, start=1):
        print(f" {rank:2d}. {word.ljust(18)} : {count} разів")

    top_bigrams = nlp_engine.get_bigram_frequencies(all_texts, top_n=8)
    if top_bigrams:
        print("\n--- Топ найчастіших словосполучень (біграм) ---")
        for rank, (bi, count) in enumerate(top_bigrams, start=1):
            print(f" {rank:2d}. {bi.ljust(25)} : {count} разів")

    # 2. Пошук Okapi BM25
    print("\n--- Інтелектуальний пошук за алгоритмом Okapi BM25 ---")
    query = input("Введіть пошуковий запит (наприклад, 'ціна доставка' або Enter для виходу): ").strip()
    if query:
        searcher = nlp_engine.InstagramBM25Search(df_comm if not df_comm.empty else df_posts)
        results = searcher.search(query, top_k=10)
        if results.empty:
            print(f"[Пошук] За запитом '{query}' релевантних коментарів не знайдено.")
        else:
            print(f"\nЗнайдено релевантних результатів: {len(results)}")
            disp_cols = [c for c in ["shortcode", "author", "comment_text", "bm25_score"] if c in results.columns]
            print_clean_table(results[disp_cols])


def run_giveaway_console(df_comm: pd.DataFrame):
    """Консольний модуль розіграшу (Giveaway)."""
    print("\n" + "=" * 55)
    print("           МОДУЛЬ РОЗІГРАШУ (GIVEAWAY)")
    print("=" * 55)

    if df_comm is None or df_comm.empty:
        print("[Увага] Список коментарів порожній. Немає з кого обирати переможця.")
        return

    uniq_input = input("Враховувати лише унікальних користувачів? (1 юзер = 1 шанс) [Т/н, Enter = Т]: ").strip().lower()
    unique_users = uniq_input != "н"

    min_tag_str = input("Мінімальна кількість відмічених друзів @user (Enter = 0): ").strip()
    min_mentions = int(min_tag_str) if min_tag_str.isdigit() else 0

    req_kw = input("Обов'язкове слово чи фраза (наприклад, 'беру участь', або Enter = без фільтра): ").strip()

    filtered = nlp_engine.filter_giveaway_participants(
        df_comm,
        unique_users=unique_users,
        min_mentions=min_mentions,
        required_keyword=req_kw
    )

    print(f"\n[Критерії фільтрації застосовано] Допущено до розіграшу: {len(filtered)} учасників.")
    if filtered.empty:
        print("[Увага] Жоден коментар не відповідає заданим умовам.")
        return

    input("\nНатисніть Enter, щоб провести рандомний розіграш і визначити переможця! ")
    winner = nlp_engine.pick_giveaway_winner(filtered)

    print("\n🎉🎉🎉 ПЕРЕМОЖЕЦЬ РОЗІГРАШУ 🎉🎉🎉")
    print(f"  Нікнейм автора: @{winner['author']}")
    print(f"  Коментар:      \"{winner['comment_text']}\"")
    print(f"  Код поста:     [{winner['shortcode']}]")
    print(f"  Згадано друзів: {winner['mentions_count']}")
    print(f"  (Обрано випадково з-поміж {winner['total_eligible_participants']} допущених учасників)\n")


def ask_and_get_profile():
    """Перевіряє наявність профілю в PostgreSQL. Якщо є — пропонує взяти з БД або провести свіжий парсинг."""
    url = input("Введіть посилання або нікнейм профілю Instagram: ").strip()
    username = get_username(url)

    db_prof, db_posts, db_comm = database.fetch_profile_from_db(username)
    if db_prof is not None and not db_prof.empty:
        print(f"\n[БД] Профіль @{username} вже є в базі даних PostgreSQL! (Постів: {len(db_posts)}, Коментарів: {len(db_comm)})")
        act = input("Натисніть Enter, щоб миттєво підвантажити дані з БД, або введіть '1' для свіжого парсингу з Instagram: ").strip()
        if act != "1":
            return db_prof, db_posts, db_comm

    limit_str = input("Скільки постів завантажити? (Enter = ВСІ доступні): ").strip()
    max_posts = int(limit_str) if limit_str.isdigit() and int(limit_str) > 0 else None
    return parse_profile(url, max_posts=max_posts)


def start_streamlit_app():
    """Запускає веб-інтерфейс Streamlit (app.py) у фоновому процесі та відкриває браузер."""
    print("\n[Веб-інтерфейс] Запускаємо веб-дашборд Streamlit...")
    try:
        app_path = os.path.join(os.path.dirname(__file__), "app.py")
        subprocess.Popen(["py", "-3.12", "-m", "streamlit", "run", app_path])
        print("[OK] Сервер Streamlit запущено! Застосунок відкривається у вашому браузері.")
    except Exception as e:
        print(f"[Помилка запуску Streamlit]: {e}\nВи можете запустити його вручну: py -3.12 -m streamlit run app.py")


def main():
    print("=" * 60)
    print("       INSTAPARSER: КУРСОВИЙ ПРОЄКТ (PostgreSQL + NLP)")
    print("  «Лінгвістичний аналіз текстів, отриманих з Instagram»")
    print("=" * 60)

    # Перевірка статусу PostgreSQL
    db_stats = database.get_db_stats()
    if db_stats["connected"]:
        print(f"[БД Статус] PostgreSQL активний! (Профілів: {db_stats['profiles']}, Постів: {db_stats['posts']}, Коментарів: {db_stats['comments']})")
    else:
        print("[БД Статус] Контейнер Docker не підключено — працюємо в автономному режимі пам'яті (Pandas).")

    print("\nЯк завантажити початкові дані?")
    print("1 - Ввести посилання на профіль Instagram (або взяти з БД)")
    print("2 - Завантажити готові тестові дані (кав'ярня, без очікування)")
    print("3 - Підвантажити всі збережені раніше записи з PostgreSQL")
    start_choice = input("Ваш вибір (1, 2 або 3): ").strip()

    if start_choice == "1":
        df_prof, df_posts, df_comm = ask_and_get_profile()
    elif start_choice == "3":
        df_prof, df_posts, df_comm = database.load_all_from_postgres()
        if df_prof.empty and df_posts.empty:
            print("[Увага] База даних порожня або не підключена. Завантажуємо тестові дані.")
            df_prof, df_posts, df_comm = load_demo_data()
        else:
            print(f"[OK] Завантажено з БД: Профілів ({len(df_prof)}), Постів ({len(df_posts)}), Коментарів ({len(df_comm)})")
    else:
        df_prof, df_posts, df_comm = load_demo_data()

    while True:
        p_len = len(df_prof) if df_prof is not None else 0
        posts_len = len(df_posts) if df_posts is not None else 0
        comm_len = len(df_comm) if df_comm is not None else 0

        print("\n======================= ГОЛОВНЕ МЕНЮ =======================")
        print(f"Поточний стан: Профілів ({p_len}), Публікацій ({posts_len}), Коментарів ({comm_len})")
        print(" 1 - Таблиця коментарів")
        print(" 2 - Таблиця профілю")
        print(" 3 - Таблиця публікацій (постів)")
        print(" 4 - Структурований вивід (Пост -> Коментарі під ним)")
        print(" 5 - Лінгвістичний аналіз та ранжований пошук Okapi BM25")
        print(" 6 - Модуль розіграшів (Giveaway)")
        print(" 7 - Експорт у файл (Excel, Word, PDF, CSV)")
        print(" 8 - Зібрати новий профіль або знайти в БД")
        print(" 9 - Імпортувати коментарі з файлу (.csv, .xlsx, .json)")
        print("10 - Запустити веб-дашборд у браузері (Streamlit)")
        print(" 0 - Вихід")
        print("============================================================")

        choice = input("Оберіть дію (0-10): ").strip()

        if choice == "1":
            print("\n--- ТАБЛИЦЯ КОМЕНТАРІВ ---")
            print_clean_table(df_comm)
        elif choice == "2":
            print("\n--- ТАБЛИЦЯ ДАНИХ ПРОФІЛЮ ---")
            print_clean_table(df_prof)
        elif choice == "3":
            print("\n--- ТАБЛИЦЯ ПУБЛІКАЦІЙ ---")
            print_clean_table(df_posts)
        elif choice == "4":
            print_post_comment_tree(df_posts, df_comm)
        elif choice == "5":
            run_linguistic_analysis(df_posts, df_comm)
        elif choice == "6":
            run_giveaway_console(df_comm)
        elif choice == "7":
            export_data(df_prof, df_posts, df_comm)
        elif choice == "8":
            new_prof, new_posts, new_comm = ask_and_get_profile()
            if not new_prof.empty:
                df_prof = new_prof
                df_posts = new_posts
                df_comm = new_comm
        elif choice == "9":
            df_comm = import_comments_from_file(df_comm, df_posts)
        elif choice == "10":
            start_streamlit_app()
        elif choice == "0":
            print("\nРоботу завершено. Дякуємо за використання!")
            break
        else:
            print("[Помилка] Невірний номер команди, спробуйте ще раз.")


if __name__ == "__main__":
    main()
