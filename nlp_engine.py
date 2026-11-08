import re
import random
from collections import Counter
import pandas as pd
import networkx as nx
from pyvis.network import Network

try:
    import pymorphy3
    MORPH = pymorphy3.MorphAnalyzer(lang="uk")
except Exception:
    MORPH = None

try:
    from rank_bm25 import BM25Okapi
except Exception:
    BM25Okapi = None

try:
    from wordcloud import WordCloud
except Exception:
    WordCloud = None


UKRAINIAN_STOPWORDS = {
    "і", "й", "та", "в", "у", "на", "з", "із", "зі", "по", "до", "від", "для", "про", "через",
    "за", "під", "над", "при", "без", "як", "що", "це", "чи", "не", "ні", "так", "але", "або",
    "то", "бо", "хоч", "якщо", "коли", "де", "куди", "звідки", "чому", "навіщо", "ми", "ви",
    "він", "вона", "воно", "вони", "я", "ти", "мене", "тебе", "його", "її", "нас", "вас", "їх",
    "мій", "моє", "моя", "мої", "твій", "твоя", "ваше", "ваш", "наш", "наша", "наше", "їхній",
    "цей", "ця", "це", "ці", "той", "та", "те", "ті", "сам", "сама", "саме", "самі", "вже",
    "ще", "дуже", "там", "тут", "ось", "отож", "був", "була", "було", "були", "бути", "є",
    "буде", "будуть", "теж", "також", "який", "яка", "яке", "які", "якого", "якій", "яким",
    "хто", "чого", "чому", "чим", "щось", "хтось", "нічого", "ніхто", "може", "можна", "треба",
    "потрібно", "ок", "добре", "дякую", "будь", "ласка", "privat", "direct", "дірект", "post"
}


def extract_mentions(text: str) -> list[str]:
    """Витягує список усіх згаданих через @ нікнеймів у тексті."""
    if not text or not isinstance(text, str):
        return []
    matches = re.findall(r"@([A-Za-z0-9_.]+)", text)
    return [m.lower().rstrip(".") for m in matches if m]


def clean_text(text: str) -> str:
    """Видаляє посилання, емодзі та нелітерні символи з тексту."""
    if not text or not isinstance(text, str):
        return ""
    # Видалення посилань
    t = re.sub(r"https?://\S+", " ", text)
    # Видалення тегів згадок (щоб не плутати зі словами)
    t = re.sub(r"@([A-Za-z0-9_.]+)", " ", t)
    # Залишаємо українські/латинські літери та дефіси
    t = re.sub(r"[^а-яА-Яa-zA-ZіІїЇєЄґҐ’'\s-]", " ", t)
    # Забираємо зайві пробіли
    t = re.sub(r"\s+", " ", t).strip()
    return t


def lemmatize_word(word: str) -> str:
    """Зводить окреме слово до початкової форми (леми) за словником pymorphy3."""
    word = word.strip().lower()
    if not word:
        return ""
    if MORPH:
        try:
            parsed = MORPH.parse(word)
            if parsed:
                return parsed[0].normal_form
        except Exception:
            pass
    return word


def tokenize_and_lemmatize(text: str, remove_stopwords: bool = True, min_len: int = 3) -> list[str]:
    """Розбиває очищений текст на леми з відсіканням стоп-слів."""
    cleaned = clean_text(text)
    words = re.findall(r"[а-яА-Яa-zA-ZіІїЇєЄґҐ’']+", cleaned)
    lemmas = []
    for w in words:
        w_low = w.lower()
        if len(w_low) < min_len:
            continue
        lemma = lemmatize_word(w_low)
        if remove_stopwords and (lemma in UKRAINIAN_STOPWORDS or w_low in UKRAINIAN_STOPWORDS):
            continue
        lemmas.append(lemma)
    return lemmas


def get_word_frequencies(texts: list[str], top_n: int = 25) -> list[tuple[str, int]]:
    """Рахує частотність окремих слів (лем)."""
    counter = Counter()
    for t in texts:
        counter.update(tokenize_and_lemmatize(t))
    return counter.most_common(top_n)


def get_bigram_frequencies(texts: list[str], top_n: int = 20) -> list[tuple[str, int]]:
    """Рахує частотність словосполучень з двох слів (біграм)."""
    counter = Counter()
    for t in texts:
        lemmas = tokenize_and_lemmatize(t)
        if len(lemmas) >= 2:
            bigrams = [f"{lemmas[i]} {lemmas[i+1]}" for i in range(len(lemmas) - 1)]
            counter.update(bigrams)
    return counter.most_common(top_n)


def generate_wordcloud_image(word_freqs: dict, width: int = 800, height: int = 400, bg_color: str = "white"):
    """Генерує візуальне зображення хмари слів."""
    if not WordCloud or not word_freqs:
        return None
    try:
        wc = WordCloud(
            width=width,
            height=height,
            background_color=bg_color,
            colormap="viridis",
            max_words=100
        ).generate_from_frequencies(word_freqs)
        return wc.to_image()
    except Exception:
        return None


class InstagramBM25Search:
    """Пошуковий рушій інформаційного пошуку на базі ймовірнісного алгоритму Okapi BM25."""

    def __init__(self, df: pd.DataFrame, text_column: str = "comment_text"):
        self.df = df.copy() if df is not None and not df.empty else pd.DataFrame()
        self.text_column = text_column
        self.tokenized_corpus = []
        self.bm25 = None

        if not self.df.empty and self.text_column in self.df.columns:
            for txt in self.df[self.text_column].fillna("").astype(str):
                self.tokenized_corpus.append(tokenize_and_lemmatize(txt, remove_stopwords=False))
            if BM25Okapi and self.tokenized_corpus:
                self.bm25 = BM25Okapi(self.tokenized_corpus)

    def search(self, query: str, top_k: int = 15) -> pd.DataFrame:
        """Повертає коментарі, відсортовані за балом релевантності Okapi BM25."""
        if not query or not query.strip() or self.bm25 is None or self.df.empty:
            return pd.DataFrame()

        query_tokens = tokenize_and_lemmatize(query, remove_stopwords=False)
        if not query_tokens:
            return pd.DataFrame()

        scores = self.bm25.get_scores(query_tokens)

        # Резервна перевірка входження підрядка, якщо корпус маленький і IDF дав 0
        if max(scores, default=0) == 0:
            for idx, doc_tokens in enumerate(self.tokenized_corpus):
                matched = sum(1 for q in query_tokens if q in doc_tokens)
                if matched > 0:
                    scores[idx] = float(matched)

        results_df = self.df.copy()
        results_df["bm25_score"] = scores
        filtered = results_df[results_df["bm25_score"] > 0].copy()
        filtered = filtered.sort_values(by="bm25_score", ascending=False).head(top_k)
        filtered["bm25_score"] = filtered["bm25_score"].round(3)
        return filtered


def build_networkx_graph(df_posts: pd.DataFrame, df_comm: pd.DataFrame, mode: str = "mentions") -> nx.Graph:
    """
    Створює математичний граф у NetworkX.
    mode='mentions': вузли — автори та згадані @юзери; ребра — теги.
    mode='keywords': вузли — пости та ключові слова (леми); ребра — наявність слова в пості.
    """
    G = nx.Graph()

    if mode == "mentions":
        if df_comm is not None and not df_comm.empty:
            for _, r in df_comm.iterrows():
                author = str(r.get("author", "")).strip().lstrip("@")
                txt = str(r.get("comment_text", ""))
                mentions = extract_mentions(txt)

                if author:
                    G.add_node(f"@{author}", label=f"@{author}", type="author", color="#10B981", size=18)

                for m in mentions:
                    if m and m != author:
                        G.add_node(f"@{m}", label=f"@{m}", type="mentioned", color="#8B5CF6", size=14)
                        if G.has_edge(f"@{author}", f"@{m}"):
                            G[f"@{author}"][f"@{m}"]["weight"] += 1
                        else:
                            G.add_edge(f"@{author}", f"@{m}", weight=1)

    elif mode == "keywords":
        if df_posts is not None and not df_posts.empty:
            for _, r in df_posts.iterrows():
                sc = str(r.get("shortcode", "")).strip()
                caption = str(r.get("post_caption", ""))
                if not sc:
                    continue

                post_label = f"Пост [{sc}]"
                G.add_node(post_label, label=post_label, type="post", color="#3B82F6", size=24)

                # Топ-слова цього поста
                lemmas = tokenize_and_lemmatize(caption, remove_stopwords=True)
                top_words = [w for w, _ in Counter(lemmas).most_common(7)]
                for w in top_words:
                    word_label = f"#{w}"
                    G.add_node(word_label, label=word_label, type="word", color="#F59E0B", size=14)
                    G.add_edge(post_label, word_label)

    return G


def generate_pyvis_html(G: nx.Graph, height: str = "550px", width: str = "100%") -> str:
    """Генерує інтерактивну фізичну візуалізацію через PyVis."""
    if G is None or len(G.nodes) == 0:
        return "<div style='color: gray; text-align: center; padding: 20px;'>Немає зв'язків для відображення у графі.</div>"

    net = Network(height=height, width=width, bgcolor="#111827", font_color="#F3F4F6", directed=False)
    net.from_nx(G)
    net.set_options("""
    var options = {
      "nodes": {
        "borderWidth": 2,
        "font": { "size": 14, "color": "#F3F4F6" }
      },
      "edges": {
        "color": { "inherit": true },
        "smooth": false
      },
      "physics": {
        "forceAtlas2Based": {
          "gravitationalConstant": -50,
          "centralGravity": 0.01,
          "springLength": 100,
          "springConstant": 0.08
        },
        "maxVelocity": 50,
        "solver": "forceAtlas2Based",
        "timestep": 0.35,
        "stabilization": { "iterations": 150 }
      }
    }
    """)
    return net.generate_html()


def get_audience_overlap(df_comm: pd.DataFrame) -> pd.DataFrame:
    """Рахує, які користувачі коментували найбільше різних постів."""
    if df_comm is None or df_comm.empty:
        return pd.DataFrame(columns=["author", "posts_commented", "total_comments"])

    grouped = df_comm.groupby("author").agg(
        posts_commented=("shortcode", "nunique"),
        total_comments=("shortcode", "count")
    ).reset_index()

    overlap = grouped.sort_values(by=["posts_commented", "total_comments"], ascending=False)
    return overlap


def filter_giveaway_participants(
    df_comm: pd.DataFrame,
    unique_users: bool = True,
    min_mentions: int = 0,
    required_keyword: str = "",
    target_shortcode: str = ""
) -> pd.DataFrame:
    """Гнучка фільтрація учасників для чесного розіграшу (Giveaway)."""
    if df_comm is None or df_comm.empty:
        return pd.DataFrame()

    df = df_comm.copy()
    if target_shortcode and target_shortcode.strip() != "Всі пости":
        df = df[df["shortcode"].astype(str) == target_shortcode.strip()]

    # Підрахунок згаданих друзів
    df["mentions_list"] = df["comment_text"].apply(extract_mentions)
    df["mentions_count"] = df["mentions_list"].apply(len)

    # Фільтр за мінімальною кількістю тегів
    if min_mentions > 0:
        df = df[df["mentions_count"] >= min_mentions]

    # Фільтр за обов'язковим ключовим словом
    if required_keyword and required_keyword.strip():
        kw = required_keyword.strip().lower()
        df = df[df["comment_text"].str.lower().str.contains(kw, na=False)]

    # Залишаємо лише унікальних користувачів (1 людина = 1 шанс)
    if unique_users:
        df = df.drop_duplicates(subset=["author"], keep="first")

    return df.reset_index(drop=True)


def pick_giveaway_winner(filtered_df: pd.DataFrame) -> dict | None:
    """Випадково обирає переможця розіграшу."""
    if filtered_df is None or filtered_df.empty:
        return None
    sample = filtered_df.sample(n=1).iloc[0]
    return {
        "author": sample.get("author", "unknown"),
        "comment_text": sample.get("comment_text", ""),
        "shortcode": sample.get("shortcode", ""),
        "mentions_count": sample.get("mentions_count", 0),
        "total_eligible_participants": len(filtered_df)
    }
