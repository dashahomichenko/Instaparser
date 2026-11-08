import os
import io
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
import matplotlib.pyplot as plt

import database
import nlp_engine
import main as core

# Налаштування сторінки Streamlit
st.set_page_config(
    page_title="Instaparser NLP — Лінгвістичний аналіз Instagram",
    page_icon="🔍",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Ініціалізація session_state
if "df_prof" not in st.session_state:
    st.session_state.df_prof = pd.DataFrame()
if "df_posts" not in st.session_state:
    st.session_state.df_posts = pd.DataFrame()
if "df_comm" not in st.session_state:
    st.session_state.df_comm = pd.DataFrame()

# Завантажуємо тестові дані за замовчуванням при першому відкритті, якщо пам'ять порожня
if st.session_state.df_prof.empty and st.session_state.df_posts.empty:
    p, po, c = core.load_demo_data()
    st.session_state.df_prof = p
    st.session_state.df_posts = po
    st.session_state.df_comm = c

# ======================= БІЧНА ПАНЕЛЬ (SIDEBAR) =======================
with st.sidebar:
    st.title("📱 Instaparser NLP")
    st.caption("Курсовий проєкт: «Лінгвістичний аналіз текстів з Instagram»")
    st.write("---")

    # Статус PostgreSQL
    db_stats = database.get_db_stats()
    if db_stats["connected"]:
        st.success(f"🟢 PostgreSQL активний (порт 5433)")
        st.caption(f"У базі: Профілів: {db_stats['profiles']} | Постів: {db_stats['posts']} | Коментарів: {db_stats['comments']}")
    else:
        st.warning("🟡 PostgreSQL (Docker) офлайн")
        st.caption("Дані зберігаються в оперативній пам'яті (Pandas)")

    st.write("---")
    st.subheader("⚡ Швидкі дії з даними")
    col_sb1, col_sb2 = st.columns(2)
    with col_sb1:
        if st.button("🔄 З бази даних", use_container_width=True):
            p, po, c = database.load_all_from_postgres()
            if not p.empty or not po.empty:
                st.session_state.df_prof = p
                st.session_state.df_posts = po
                st.session_state.df_comm = c
                st.success(f"Завантажено: {len(p)} проф., {len(po)} постів, {len(c)} ком.")
                st.rerun()
            else:
                st.warning("База даних поки що порожня.")
    with col_sb2:
        if st.button("🧪 Демо-дані", use_container_width=True):
            p, po, c = core.load_demo_data()
            st.session_state.df_prof = p
            st.session_state.df_posts = po
            st.session_state.df_comm = c
            st.info("Завантажено тестові дані кав'ярні.")
            st.rerun()

    st.write("---")
    p_cnt = len(st.session_state.df_prof)
    post_cnt = len(st.session_state.df_posts)
    c_cnt = len(st.session_state.df_comm)
    st.metric(label="Профілів у пам'яті", value=p_cnt)
    st.metric(label="Публікацій у пам'яті", value=post_cnt)
    st.metric(label="Коментарів у пам'яті", value=c_cnt)

    if st.button("🗑️ Очистити пам'ять", use_container_width=True):
        st.session_state.df_prof = pd.DataFrame()
        st.session_state.df_posts = pd.DataFrame()
        st.session_state.df_comm = pd.DataFrame()
        st.rerun()


# ======================= ГОЛОВНЕ ВІКНО: 4 ВКЛАДКИ =======================
tab1, tab2, tab3, tab4 = st.tabs([
    "📥 1. Збір даних та База PostgreSQL",
    "📝 2. Лінгвістичний аналіз та Пошук BM25",
    "🕸️ 3. OSINT-аналітика та Граф зв'язків",
    "🎁 4. Рандомайзер розіграшів (Giveaway)"
])

# ----------------------- ВКЛАДКА 1: ЗБІР ТА БАЗА ДАНИХ -----------------------
with tab1:
    st.header("📥 Збір даних та База коментарів (PostgreSQL)")
    st.write(
        "Модуль автоматизованого збору профілів, публікацій та коментарів через Instaloader, "
        "імпорту файлів без авторизації та надійного збереження у нормалізованій СКБД PostgreSQL."
    )

    c1, c2 = st.columns([1, 1], gap="large")

    with c1:
        st.subheader("🌐 Парсинг за посиланням Instagram")
        insta_url = st.text_input("Введіть посилання або нікнейм профілю:", placeholder="https://www.instagram.com/artpalace.lviv/")
        max_p = st.number_input("Максимальна кількість постів (0 = всі доступні):", min_value=0, max_value=200, value=5)

        if st.button("🚀 Зібрати дані з Instagram", type="primary", use_container_width=True):
            if not insta_url.strip():
                st.error("Будь ласка, введіть посилання на профіль.")
            else:
                uname = core.get_username(insta_url)
                # Перевіряємо, чи є в базі
                db_p, db_po, db_c = database.fetch_profile_from_db(uname)
                if not db_p.empty:
                    st.info(f"Профіль @{uname} знайдено у локальній базі даних! Виконуємо свіже оновлення...")

                with st.spinner(f"Збираємо дані для @{uname} через Instaloader..."):
                    limit = int(max_p) if max_p > 0 else None
                    new_prof, new_posts, new_comm = core.parse_profile(insta_url, max_posts=limit)

                    if not new_prof.empty:
                        st.session_state.df_prof = new_prof
                        st.session_state.df_posts = new_posts
                        st.session_state.df_comm = new_comm
                        st.success(f"Успішно зібрано: {len(new_posts)} постів та {len(new_comm)} коментарів!")
                        st.rerun()
                    else:
                        st.warning("Не вдалося завантажити профіль. Перевірте правильність нікнейму або підключення до мережі.")

    with c2:
        st.subheader("📂 Резервний імпорт коментарів із файлу")
        st.caption("Підтримуються файли CSV, Excel (.xlsx) або JSON. Дозволяє завантажувати великі корпуси коментарів без входу в Instagram.")
        uploaded_file = st.file_uploader("Оберіть файл (.csv, .xlsx, .json)", type=["csv", "xlsx", "xls", "json"])

        if uploaded_file is not None:
            if st.button("📥 Завантажити коментарі з файлу", use_container_width=True):
                try:
                    if uploaded_file.name.endswith(".csv"):
                        raw_df = pd.read_csv(uploaded_file)
                    elif uploaded_file.name.endswith((".xlsx", ".xls")):
                        raw_df = pd.read_excel(uploaded_file)
                    else:
                        raw_df = pd.read_json(uploaded_file)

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
                        fallback_sc = str(st.session_state.df_posts["shortcode"].iloc[0]) if not st.session_state.df_posts.empty else "Post_Imported"
                        raw_df["shortcode"] = fallback_sc
                    if "author" not in raw_df.columns:
                        raw_df["author"] = "unknown_user"
                    if "comment_text" not in raw_df.columns:
                        raw_df["comment_text"] = raw_df.iloc[:, -1].astype(str)

                    clean_imported = raw_df[["shortcode", "author", "comment_text"]].copy()
                    for col in ("shortcode", "author", "comment_text"):
                        clean_imported[col] = clean_imported[col].apply(core.clean_xml_text)

                    database.save_to_postgres(pd.DataFrame(), pd.DataFrame(), clean_imported)

                    updated = pd.concat([st.session_state.df_comm, clean_imported], ignore_index=True)
                    st.session_state.df_comm = updated.drop_duplicates(subset=["shortcode", "author", "comment_text"], keep="first")
                    st.success(f"Успішно імпортовано {len(clean_imported)} коментарів!")
                    st.rerun()
                except Exception as e:
                    st.error(f"Помилка читання файлу: {e}")

    st.write("---")
    st.subheader("📊 Перегляд завантажених таблиць")

    sub_t1, sub_t2, sub_t3, sub_t4 = st.tabs(["Коментарі", "Публікації (Пости)", "Дані профілю", "Дерево (Пост ➔ Коментарі)"])
    with sub_t1:
        if not st.session_state.df_comm.empty:
            st.dataframe(st.session_state.df_comm, use_container_width=True)
        else:
            st.info("Коментарі відсутні.")
    with sub_t2:
        if not st.session_state.df_posts.empty:
            st.dataframe(st.session_state.df_posts, use_container_width=True)
        else:
            st.info("Пости відсутні.")
    with sub_t3:
        if not st.session_state.df_prof.empty:
            st.dataframe(st.session_state.df_prof, use_container_width=True)
        else:
            st.info("Дані профілю відсутні.")
    with sub_t4:
        if not st.session_state.df_posts.empty:
            for idx, (_, p_row) in enumerate(st.session_state.df_posts.iterrows(), start=1):
                sc = str(p_row.get("shortcode", ""))
                cap = str(p_row.get("post_caption", "") or "(Без тексту)")
                likes = p_row.get("likes", 0)
                p_comms = (
                    st.session_state.df_comm[st.session_state.df_comm["shortcode"].astype(str) == sc]
                    if not st.session_state.df_comm.empty else pd.DataFrame()
                )
                with st.expander(f"📌 Пост #{idx} [{sc}] — Лайків: {likes} | Коментарів: {len(p_comms)}", expanded=True):
                    st.markdown(f"**Текст допису:** {cap}")
                    if not p_comms.empty:
                        st.markdown("**Коментарі:**")
                        for _, c_row in p_comms.iterrows():
                            st.markdown(f"- **@{c_row.get('author')}:** {c_row.get('comment_text')}")
                    else:
                        st.caption("Коментарі відсутні або приховані.")
        else:
            st.info("Публікації відсутні.")

    st.write("---")
    st.subheader("💾 Експорт зібраних результатів у файли")
    exp_c1, exp_c2, exp_c3 = st.columns(3)

    # 1. Excel
    with exp_c1:
        excel_buffer = io.BytesIO()
        with pd.ExcelWriter(excel_buffer, engine="openpyxl") as writer:
            st.session_state.df_prof.to_excel(writer, index=False, sheet_name="Профіль")
            st.session_state.df_posts.to_excel(writer, index=False, sheet_name="Пости")
            st.session_state.df_comm.to_excel(writer, index=False, sheet_name="Коментарі")
        st.download_button(
            label="📥 Завантажити Excel (.xlsx)",
            data=excel_buffer.getvalue(),
            file_name="instagram_data.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True
        )

    # 2. Word .docx
    with exp_c2:
        try:
            temp_docx = "temp_report.docx"
            core.generate_docx_report(st.session_state.df_prof, st.session_state.df_posts, st.session_state.df_comm, temp_docx)
            if os.path.exists(temp_docx):
                with open(temp_docx, "rb") as f:
                    docx_bytes = f.read()
                st.download_button(
                    label="📥 Завантажити Word (.docx)",
                    data=docx_bytes,
                    file_name="instagram_report.docx",
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    use_container_width=True
                )
        except Exception as e:
            st.warning(f"Не вдалося згенерувати Word: {e}")

    # 3. CSV коментарів
    with exp_c3:
        if not st.session_state.df_comm.empty:
            csv_data = st.session_state.df_comm.to_csv(index=False, encoding="utf-8-sig")
            st.download_button(
                label="📥 Завантажити коментарі (.csv)",
                data=csv_data,
                file_name="comments.csv",
                mime="text/csv",
                use_container_width=True
            )


# ----------------------- ВКЛАДКА 2: ЛІНГВІСТИКА ТА BM25 -----------------------
with tab2:
    st.header("📝 Лінгвістичний аналіз та Інтелектуальний пошук Okapi BM25")
    st.write(
        "Модуль морфологічного аналізу української мови (Pymorphy3), "
        "виявлення топу лем та біграм, генерації Хмари слів (WordCloud) "
        "та ранжованого інформаційного пошуку за формулою Okapi BM25."
    )

    all_texts = []
    if not st.session_state.df_comm.empty:
        all_texts.extend(st.session_state.df_comm["comment_text"].dropna().tolist())
    if not st.session_state.df_posts.empty:
        all_texts.extend(st.session_state.df_posts["post_caption"].dropna().tolist())

    if not all_texts:
        st.warning("Тексти для аналізу відсутні. Будь ласка, завантажте дані на вкладці 1.")
    else:
        # Статистика
        stat1, stat2, stat3, stat4 = st.columns(4)
        stat1.metric("Усього текстових записів", len(all_texts))
        total_tokens = sum(len(nlp_engine.tokenize_and_lemmatize(t, remove_stopwords=False)) for t in all_texts)
        stat2.metric("Усього слів (токенів)", total_tokens)
        lemmas_clean = []
        for t in all_texts:
            lemmas_clean.extend(nlp_engine.tokenize_and_lemmatize(t, remove_stopwords=True))
        stat3.metric("Унікальних лем (без стоп-слів)", len(set(lemmas_clean)))
        avg_len = round(total_tokens / len(all_texts), 1) if all_texts else 0
        stat4.metric("Сер. довжина тексту", f"{avg_len} слів")

        st.write("---")
        nlp_c1, nlp_c2 = st.columns([1, 1], gap="large")

        with nlp_c1:
            st.subheader("📊 Частотний аналіз лем та біграм")
            top_words = nlp_engine.get_word_frequencies(all_texts, top_n=15)
            if top_words:
                wf_df = pd.DataFrame(top_words, columns=["Лема (початкова форма)", "Частота"])
                st.dataframe(wf_df, use_container_width=True)

            top_bi = nlp_engine.get_bigram_frequencies(all_texts, top_n=10)
            if top_bi:
                st.caption("Топ-10 найчастіших словосполучень (біграм):")
                bi_df = pd.DataFrame(top_bi, columns=["Біграма", "Частота"])
                st.dataframe(bi_df, use_container_width=True)

        with nlp_c2:
            st.subheader("☁️ Хмара слів (WordCloud)")
            freq_dict = dict(top_words) if top_words else {}
            if freq_dict:
                wc_img = nlp_engine.generate_wordcloud_image(freq_dict, width=700, height=400)
                if wc_img:
                    st.image(wc_img, use_container_width=True)
            else:
                st.info("Недостатньо слів для генерації хмари слів.")

        st.write("---")
        st.subheader("🔎 Ранжований інформаційний пошук Okapi BM25")
        st.caption("Алгоритм розраховує математичну оцінку релевантності (BM25 Score) з урахуванням ваги IDF та насичення частоти.")

        search_query = st.text_input("Введіть пошуковий запит (наприклад: 'яка ціна доставка' або 'розіграш кави'):", "")
        top_k_slider = st.slider("Кількість результатів (Top-K):", min_value=3, max_value=30, value=10)

        if search_query.strip():
            search_source = st.session_state.df_comm if not st.session_state.df_comm.empty else st.session_state.df_posts
            searcher = nlp_engine.InstagramBM25Search(search_source)
            search_res = searcher.search(search_query, top_k=top_k_slider)

            if not search_res.empty:
                st.success(f"Знайдено {len(search_res)} найбільш релевантних результатів:")
                cols_to_show = [c for c in ["bm25_score", "author", "comment_text", "shortcode"] if c in search_res.columns]
                st.dataframe(
                    search_res[cols_to_show].rename(columns={
                        "bm25_score": "Релевантність (BM25 Score)",
                        "author": "Автор",
                        "comment_text": "Текст",
                        "shortcode": "Код поста"
                    }),
                    use_container_width=True
                )
            else:
                st.warning(f"За запитом «{search_query}» релевантних записів не виявлено.")


# ----------------------- ВКЛАДКА 3: OSINT ТА ГРАФИ -----------------------
with tab3:
    st.header("🕸️ OSINT-аналітика та Інтерактивний граф зв'язків")
    st.write(
        "Побудова інтерактивного графа взаємодій за допомогою NetworkX та PyVis. "
        "Дозволяє виявляти кластери друзів, сітки ботів-призоловів та смислові зв'язки між публікаціями."
    )

    graph_mode = st.radio(
        "Оберіть режим побудови графа:",
        ["Мережа згадок @mentions (хто кого відмічає у коментарях)", "Пости <-> Спільні ключові слова (смислова мапа)"],
        horizontal=True
    )

    mode_val = "mentions" if "mentions" in graph_mode else "keywords"
    G = nlp_engine.build_networkx_graph(st.session_state.df_posts, st.session_state.df_comm, mode=mode_val)

    col_g1, col_g2 = st.columns([3, 1])
    with col_g2:
        st.metric("Кількість вузлів (вершин)", len(G.nodes))
        st.metric("Кількість зв'язків (ребер)", len(G.edges))
        st.caption("🟢 Зелений: Автори\n\n🟣 Фіолетовий: Згадані друзі\n\n🔵 Синій: Публікації\n\n🟡 Жовтий: Ключові леми")

    with col_g1:
        if len(G.nodes) > 0:
            html_content = nlp_engine.generate_pyvis_html(G, height="520px")
            components.html(html_content, height=550)
        else:
            st.info("Немає зв'язків для побудови графа. Додайте коментарі з відмітками @друзів.")

    st.write("---")
    st.subheader("🕵️ Досьє на користувача та Перетин аудиторії")

    dos_c1, dos_c2 = st.columns([1, 1], gap="large")
    with dos_c1:
        st.markdown("**Перетин активної аудиторії між різними постами:**")
        overlap_df = nlp_engine.get_audience_overlap(st.session_state.df_comm)
        if not overlap_df.empty:
            st.dataframe(overlap_df.rename(columns={
                "author": "Користувач",
                "posts_commented": "Кількість різних постів",
                "total_comments": "Усього коментарів"
            }), use_container_width=True)
        else:
            st.info("Немає даних.")

    with dos_c2:
        st.markdown("**Картка «Досьє на користувача»:**")
        authors = sorted(st.session_state.df_comm["author"].dropna().unique().tolist()) if not st.session_state.df_comm.empty else []
        if authors:
            selected_author = st.selectbox("Оберіть користувача:", authors)
            if selected_author:
                u_comms = st.session_state.df_comm[st.session_state.df_comm["author"] == selected_author]
                st.write(f"**Всього коментарів від @{selected_author}:** {len(u_comms)}")
                st.write(f"**Охоплено постів:** {u_comms['shortcode'].nunique()}")

                all_tagged = []
                for txt in u_comms["comment_text"]:
                    all_tagged.extend(nlp_engine.extract_mentions(txt))
                if all_tagged:
                    st.write(f"**Кого відмічав:** {', '.join([f'@{t}' for t in set(all_tagged)])}")

                st.markdown("**Усі коментарі автора:**")
                for _, row in u_comms.iterrows():
                    st.markdown(f"- *[{row.get('shortcode')}]:* {row.get('comment_text')}")
        else:
            st.info("Користувачі для досьє відсутні.")


# ----------------------- ВКЛАДКА 4: РОЗІГРАШІ (GIVEAWAY) -----------------------
with tab4:
    st.header("🎁 Модуль автоматизації розіграшів (Giveaway)")
    st.write(
        "Інструмент для чесного вибору переможця з гнучкою фільтрацією: "
        "видалення дублікатів (1 автор = 1 шанс), обов'язкові відмітки друзів (@) та перевірка кодових слів."
    )

    if st.session_state.df_comm.empty:
        st.warning("Список коментарів порожній. Завантажте коментарі для проведення розіграшу на вкладці 1.")
    else:
        gw_c1, gw_c2 = st.columns([1, 1], gap="large")

        with gw_c1:
            st.subheader("⚙️ Умови та фільтри розіграшу")

            post_options = ["Всі пости"] + sorted(st.session_state.df_comm["shortcode"].dropna().unique().tolist())
            selected_post = st.selectbox("Прив'язка до публікації:", post_options)

            unique_only = st.checkbox("Лише унікальні користувачі (1 автор = 1 шанс)", value=True)
            min_mentions_val = st.slider("Мінімальна кількість згаданих друзів (@):", min_value=0, max_value=5, value=1)
            required_kw = st.text_input("Обов'язкове ключове слово чи фраза (необов'язково):", placeholder="наприклад: беру участь")

            # Фільтрація учасників
            eligible_df = nlp_engine.filter_giveaway_participants(
                st.session_state.df_comm,
                unique_users=unique_only,
                min_mentions=min_mentions_val,
                required_keyword=required_kw,
                target_shortcode=selected_post
            )

            st.write(f"**Допущено до розіграшу:** {len(eligible_df)} учасників")
            if not eligible_df.empty:
                disp_gw = eligible_df[["shortcode", "author", "comment_text", "mentions_count"]].rename(columns={
                    "shortcode": "Пост",
                    "author": "Учасник",
                    "comment_text": "Коментар",
                    "mentions_count": "Відміток @"
                })
                st.dataframe(disp_gw, use_container_width=True, height=220)

        with gw_c2:
            st.subheader("🏆 Визначення переможця")

            if st.button("🎉 Обрати переможця розіграшу!", type="primary", use_container_width=True):
                if eligible_df.empty:
                    st.error("Жоден учасник не відповідає заданим умовам фільтрації!")
                else:
                    winner = nlp_engine.pick_giveaway_winner(eligible_df)
                    st.balloons()

                    st.markdown(f"""
                    <div style="background-color: #1E293B; border: 2px solid #10B981; border-radius: 12px; padding: 20px; text-align: center; margin-top: 15px;">
                        <h2 style="color: #10B981; margin: 0;">🎉 ПЕРЕМОЖЕЦЬ ЗНАЙДЕНИЙ! 🎉</h2>
                        <h3 style="color: #F3F4F6; margin: 10px 0;">@{winner['author']}</h3>
                        <p style="color: #94A3B8; font-size: 15px; font-style: italic;">"{winner['comment_text']}"</p>
                        <p style="color: #CBD5E1; font-size: 13px;">Публікація: <b>[{winner['shortcode']}]</b> | Згадано друзів: <b>{winner['mentions_count']}</b></p>
                        <p style="color: #10B981; font-size: 12px; margin-bottom: 0;">Обрано випадково серед {winner['total_eligible_participants']} допущених учасників</p>
                    </div>
                    """, unsafe_allow_html=True)

            if not eligible_df.empty:
                st.write("---")
                csv_gw = eligible_df.to_csv(index=False, encoding="utf-8-sig")
                st.download_button(
                    label="📥 Завантажити список допущених учасників (.csv)",
                    data=csv_gw,
                    file_name="giveaway_participants.csv",
                    mime="text/csv",
                    use_container_width=True
                )
