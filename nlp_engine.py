"""Лінгвістичне ядро (тиждень 2): етап 4 — NLP, етап 5 — пошук Okapi BM25."""
import os
import re
from collections import Counter
from functools import lru_cache

import pandas as pd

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
    "цей", "ця", "ці", "той", "те", "ті", "сам", "сама", "саме", "самі", "вже",
    "ще", "дуже", "там", "тут", "ось", "отож", "був", "була", "було", "були", "бути", "є",
    "буде", "будуть", "теж", "також", "який", "яка", "яке", "які", "якого", "якій", "яким",
    "хто", "чого", "чим", "щось", "хтось", "нічого", "ніхто", "може", "можна", "треба",
    "потрібно", "ок", "будь", "ласка",
}

# Шрифти з підтримкою кирилиці (стандартний шрифт WordCloud малює квадрати замість літер)
_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

_WORD_RE = re.compile(r"[а-яА-ЯіІїЇєЄґҐa-zA-Z’'\-]+")


def extract_mentions(text: str) -> list[str]:
    """Витягує список усіх згаданих через @ нікнеймів (r'@([\\w.]+)')."""
    if not text or not isinstance(text, str):
        return []
    return [m.lower().rstrip(".") for m in re.findall(r"@([\w.]+)", text) if m.strip(".")]


def clean_text(text: str) -> str:
    """Прибирає посилання, @теги, емодзі та спецсимволи, лишає лише літери."""
    if not text or not isinstance(text, str):
        return ""
    t = re.sub(r"https?://\S+|www\.\S+", " ", text)
    t = re.sub(r"@[\w.]+", " ", t)
    t = re.sub(r"[^а-яА-ЯіІїЇєЄґҐa-zA-Z’'\s-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@lru_cache(maxsize=100_000)
def lemmatize_word(word: str) -> str:
    """Зводить слово до початкової форми (замовила, замовлю -> замовити)."""
    word = word.strip().lower().strip("-'’")
    if not word or MORPH is None:
        return word
    try:
        return MORPH.parse(word)[0].normal_form
    except Exception:
        return word


def lemmatize_text(text: str, remove_stopwords: bool = True, min_len: int = 2) -> list[str]:
    """Очищує текст, розбиває на слова, відкидає стоп-слова і повертає список лем."""
    lemmas = []
    for w in _WORD_RE.findall(clean_text(text)):
        w = w.lower().strip("-'’")
        if len(w) < min_len:
            continue
        if remove_stopwords and w in UKRAINIAN_STOPWORDS:
            continue
        lemma = lemmatize_word(w)
        if remove_stopwords and lemma in UKRAINIAN_STOPWORDS:
            continue
        lemmas.append(lemma)
    return lemmas


def get_word_frequencies(texts, top_n: int = 25) -> list[tuple[str, int]]:
    """Частотність окремих лем."""
    counter = Counter()
    for t in texts:
        counter.update(lemmatize_text(t))
    return counter.most_common(top_n)


def get_bigram_frequencies(texts, top_n: int = 20) -> list[tuple[str, int]]:
    """Частотність словосполучень із двох сусідніх лем (біграм)."""
    counter = Counter()
    for t in texts:
        lemmas = lemmatize_text(t)
        counter.update(f"{a} {b}" for a, b in zip(lemmas, lemmas[1:]))
    return counter.most_common(top_n)


def generate_wordcloud(word_freqs: dict, out_path: str, width: int = 1000, height: int = 500) -> str | None:
    """Зберігає хмару слів у PNG. Повертає шлях або None, якщо не вдалося."""
    if WordCloud is None or not word_freqs:
        return None
    font = next((f for f in _FONT_CANDIDATES if os.path.exists(f)), None)
    try:
        wc = WordCloud(width=width, height=height, background_color="white", colormap="viridis",
                       max_words=100, font_path=font).generate_from_frequencies(word_freqs)
        wc.to_file(out_path)
        return out_path
    except Exception:
        return None


class BM25Search:
    """Ранжований пошук по коментарях (Okapi BM25 над лемами)."""

    def __init__(self, df: pd.DataFrame, text_column: str = "comment_text"):
        self.df = df.reset_index(drop=True) if df is not None else pd.DataFrame()
        self.text_column = text_column
        self.corpus: list[list[str]] = []
        self.bm25 = None
        if not self.df.empty and text_column in self.df.columns:
            self.corpus = [lemmatize_text(t, remove_stopwords=False)
                           for t in self.df[text_column].fillna("").astype(str)]
            if BM25Okapi and any(self.corpus):
                self.bm25 = BM25Okapi([doc or [""] for doc in self.corpus])

    def search(self, query: str, top_k: int = 15) -> pd.DataFrame:
        """Коментарі за спаданням bm25_score; порожній DataFrame, якщо збігів немає."""
        if self.bm25 is None:
            return pd.DataFrame()
        tokens = lemmatize_text(query, remove_stopwords=False)
        if not tokens:
            return pd.DataFrame()
        scores = self.bm25.get_scores(tokens)
        res = self.df.copy()
        res["bm25_score"] = scores
        # BM25 дає IDF <= 0 для слів, що є у понад половині документів у малому корпусі;
        # тому відбираємо за фактичним збігом лем, а не за score > 0.
        qset = set(tokens)
        res = res[[bool(qset & set(doc)) for doc in self.corpus]]
        res = res.sort_values("bm25_score", ascending=False).head(top_k)
        res["bm25_score"] = res["bm25_score"].round(3)
        return res
