"""
Пошук Okapi BM25 по коментарях кількох або всіх профілів бази.

Лематизація сотень тисяч коментарів триває хвилину-дві, тому леми кожного коментаря зберігаються
на диску (search_cache/, окремий файл на профіль) і наступні пошуки готуються за секунди:
лематизуються лише нові коментарі. Кеш автоматично перебудовується, коли змінюються правила
лематизації (nlp_engine.LEMMATIZER_VERSION).

Спільне ядро для консолі (main.py, пункт 13) і застосунку (сторінка BM25 Search).
"""
import os
import pickle
import re

import pandas as pd

import database
import nlp_engine

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "search_cache")


def _cache_path(platform: str, profile: str) -> str:
    return os.path.join(CACHE_DIR, f"{platform}__{re.sub(r'[^\w.-]', '_', profile.lower())}.pkl")


def _load_cache(platform: str, profile: str) -> dict[int, list[str]]:
    try:
        with open(_cache_path(platform, profile), "rb") as f:
            data = pickle.load(f)
        if data.get("version") == nlp_engine.LEMMATIZER_VERSION:
            return data["tokens"]
    except (OSError, EOFError, pickle.UnpicklingError, KeyError, AttributeError):
        pass
    return {}


def _save_cache(platform: str, profile: str, tokens: dict[int, list[str]]):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_path(platform, profile) + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump({"version": nlp_engine.LEMMATIZER_VERSION, "tokens": tokens}, f,
                        protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, _cache_path(platform, profile))
    except OSError:
        pass  # без кешу пошук однаково працює, лише довше готується наступного разу


def corpus_tokens(df: pd.DataFrame, progress: dict | None = None) -> list[list[str]]:
    """
    Леми кожного рядка df (колонки platform, profile, id, comment_text) у тому ж порядку.
    Бере їх із кешу на диску; лематизує й дописує в кеш лише нові коментарі.
    progress (необов'язковий словник) оновлюється полями done / total — для шкали прогресу.
    """
    result: list = [None] * len(df)
    if progress is not None:
        progress.update(stage="lemmatizing", done=0, total=len(df))
    done = 0
    ids = df["id"].to_numpy()
    texts = df["comment_text"].to_numpy()
    for (platform, profile), positions in df.groupby(["platform", "profile"], sort=False).indices.items():
        cached = _load_cache(platform, profile)
        fresh: dict[int, list[str]] = {}
        for pos in positions:
            cid = int(ids[pos])
            toks = cached.get(cid)
            if toks is None:
                toks = nlp_engine.lemmatize_text(str(texts[pos] or ""), remove_stopwords=False)
            fresh[cid] = toks
            result[pos] = toks
            done += 1
            if progress is not None and done % 5000 == 0:
                progress["done"] = done
        if fresh.keys() != cached.keys():  # нові або видалені коментарі: оновлюємо файл профілю
            _save_cache(platform, profile, fresh)
    if progress is not None:
        progress["done"] = done
    return result


class CorpusSearch:
    """BM25-пошук по коментарях вибраних профілів (None = усіх профілів бази)."""

    def __init__(self, profiles: list[tuple[str, str]] | None = None, progress: dict | None = None):
        if progress is not None:
            progress.update(stage="loading", done=0, total=0)
        self.df = database.fetch_comments_for_search(profiles)
        tokens = corpus_tokens(self.df, progress)
        if progress is not None:
            progress.update(stage="indexing")
        self.engine = nlp_engine.BM25Search(self.df, tokens=tokens)
        self.profiles = sorted(set(zip(self.df["platform"], self.df["profile"]))) if not self.df.empty else []
        if progress is not None:
            progress.update(stage="ready")

    @property
    def size(self) -> int:
        return len(self.df)

    def search(self, query: str, top_k: int = 15) -> pd.DataFrame:
        return self.engine.search(query, top_k=top_k)

    def search_with_suggestions(self, query: str, top_k: int = 15) -> tuple[pd.DataFrame, dict[str, list[str]]]:
        """Пошук, що для слів із помилкою шукає схожі за написанням (див. BM25Search.search_with_suggestions)."""
        return self.engine.search_with_suggestions(query, top_k=top_k)


def resolve_profiles(names: str, saved: list[dict]) -> tuple[list[tuple[str, str]], list[str]]:
    """
    Нікнейми через кому/пробіл (з @ або посиланням) -> профілі бази. Повертає (знайдені, не знайдені).
    Без явної платформи нікнейм підходить і для Instagram, і для Threads; «threads:нік» — лише Threads.
    """
    found, missing = [], []
    for raw in re.split(r"[,;\s]+", names.strip()):
        if not raw:
            continue
        platform = None
        token = raw
        if token.lower().startswith(("threads:", "instagram:")):
            platform, token = token.split(":", 1)
            platform = platform.lower()
        m = re.search(r"threads\.(?:com|net)/@?([\w.]+)", token)
        if m:
            platform, token = "threads", m.group(1)
        m = re.search(r"instagram\.com/([\w.]+)", token)
        if m:
            platform, token = "instagram", m.group(1)
        name = token.strip().lstrip("@").lower()
        hits = [(p["platform"], p["username"]) for p in saved
                if p["username"].lower() == name and (platform is None or p["platform"] == platform)]
        if hits:
            found += [h for h in hits if h not in found]
        else:
            missing.append(raw)
    return found, missing
