"""Pure helpers for the desktop UI: comment languages, activity by month, giveaway draw, URL parsing.

No network or database access here, so everything is easy to unit-test.
"""
import re
from collections import Counter
from datetime import datetime

import pandas as pd

import nlp_engine

_UK_ONLY = set("іїєґІЇЄҐ")
_RU_ONLY = set("ыэъёЫЭЪЁ")
_CYRILLIC = re.compile(r"[а-яА-ЯёЁіІїЇєЄґҐ]")
_LATIN = re.compile(r"[a-zA-Z]")
# Short frequent words that tell Ukrainian and Russian apart when no unique letters are present
_UK_WORDS = {"що", "це", "як", "та", "дуже", "дякую", "так", "ні", "мені", "вже", "коли", "де", "щоб", "бо",
             "або", "теж", "можна", "привіт", "гарно", "клас", "супер", "ваш", "наш"}
_RU_WORDS = {"что", "это", "как", "очень", "спасибо", "нет", "мне", "уже", "когда", "где", "чтобы", "или",
             "тоже", "можно", "привет", "красиво", "ваш", "наш", "его", "она", "они"}


def detect_language(text: str) -> str | None:
    """Rough language of a comment: 'uk', 'ru', 'en', or None when there are no letters (emoji only)."""
    if not text or not isinstance(text, str):
        return None
    letters = set(text)
    if letters & _UK_ONLY:
        return "uk"
    if letters & _RU_ONLY:
        return "ru"
    if _CYRILLIC.search(text):
        words = set(re.findall(r"[а-яА-Яё]+", text.lower()))
        uk, ru = len(words & _UK_WORDS), len(words & _RU_WORDS)
        return "ru" if ru > uk else "uk"
    if _LATIN.search(text):
        return "en"
    return None


def language_shares(texts) -> list[dict]:
    """Share of each language among comments that have letters, largest first: [{'lang','count','percent'}]."""
    counts = Counter(lang for lang in (detect_language(t) for t in texts) if lang)
    total = sum(counts.values())
    if not total:
        return []
    shares = [{"lang": lang, "count": n, "percent": round(100 * n / total)} for lang, n in counts.most_common()]
    return shares


def comments_by_month(df_posts: pd.DataFrame, df_comm: pd.DataFrame, months: int = 12) -> dict:
    """
    Collected comments grouped by the month their post was published (comments have no own date).
    Returns {'bars': [{'month': 'YYYY-MM', 'label': 'Mar', 'count': n}], 'change': int|None}
    for the `months` months that end with the newest post.
    """
    empty = {"bars": [], "change": None}
    if df_posts is None or df_posts.empty or "post_date" not in df_posts.columns:
        return empty
    dates = pd.to_datetime(df_posts["post_date"], errors="coerce", utc=True)
    posts = pd.DataFrame({"shortcode": df_posts["shortcode"].astype(str), "month": dates.dt.strftime("%Y-%m")})
    posts = posts.dropna(subset=["month"])
    if posts.empty:
        return empty
    per_post = Counter()
    if df_comm is not None and not df_comm.empty and "shortcode" in df_comm.columns:
        per_post = Counter(df_comm["shortcode"].astype(str))
    posts["count"] = posts["shortcode"].map(lambda sc: per_post.get(sc, 0))
    by_month = posts.groupby("month")["count"].sum().to_dict()

    last = datetime.strptime(max(by_month), "%Y-%m")
    keys = []
    y, m = last.year, last.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    keys.reverse()
    bars = [{"month": k, "label": datetime.strptime(k, "%Y-%m").strftime("%b"), "count": int(by_month.get(k, 0))}
            for k in keys]
    change = None
    if len(bars) >= 2 and bars[-2]["count"] > 0:
        change = round(100 * (bars[-1]["count"] - bars[-2]["count"]) / bars[-2]["count"])
    return {"bars": bars, "change": change}


def top_lemmas(texts, top_n: int = 6, limit: int = 8000) -> list[dict]:
    """Most frequent lemmas (via nlp_engine) over at most `limit` texts."""
    texts = [t for t in texts if isinstance(t, str) and t.strip()][:limit]
    return [{"lemma": w, "count": int(c)} for w, c in nlp_engine.get_word_frequencies(texts, top_n=top_n)]


def parse_post_url(text: str) -> tuple[str | None, str]:
    """
    Post link or bare shortcode -> (platform, shortcode). platform is None for a bare code.
    Supports instagram.com/p/<code>, /reel/<code>, /tv/<code> and threads.com|net/@user/post/<code>.
    """
    text = (text or "").strip()
    m = re.search(r"threads\.(?:net|com)/(?:@[\w.]+/)?post/([A-Za-z0-9_-]+)", text)
    if m:
        return "threads", m.group(1)
    m = re.search(r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", text)
    if m:
        return "instagram", m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{5,}", text):
        return None, text
    return None, ""


# The giveaway rules and draw live in the shared core (giveaway.py), also used by the console menu
from giveaway import draw_winner, giveaway_pool, looks_like_bot  # noqa: E402,F401


# ---------------------------------------------------------------- sign-in, import, batch, text analysis
def parse_cookie_string(raw: str) -> dict:
    """A bare sessionid or a full Cookie header ("a=1; sessionid=…") -> {name: value}."""
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw:
        return {}
    if ";" not in raw and "=" not in raw:
        return {"sessionid": raw}
    cookies = {}
    for part in raw.split(";"):
        if "=" in part:
            name, value = part.split("=", 1)
            if name.strip():
                cookies[name.strip()] = value.strip().strip('"').strip("'")
    return cookies


_IMPORT_COLUMNS = {
    "shortcode": ("shortcode", "post_shortcode", "post", "post_id", "code", "пост"),
    "author": ("author", "username", "user", "owner", "comment_author", "автор", "нікнейм"),
    "comment_text": ("comment_text", "text", "comment", "body", "коментар", "текст"),
}


def normalize_import_frame(raw: pd.DataFrame, default_shortcode: str) -> pd.DataFrame:
    """
    Maps the columns of an imported comments file to shortcode / author / comment_text
    (same names the console import accepts). Missing post codes get `default_shortcode`.
    """
    if raw is None or raw.empty:
        return pd.DataFrame(columns=["shortcode", "author", "comment_text"])
    rename = {}
    for col in raw.columns:
        low = str(col).lower().strip()
        for target, names in _IMPORT_COLUMNS.items():
            if low in names and target not in rename.values():
                rename[col] = target
    df = raw.rename(columns=rename)
    if "comment_text" not in df.columns:
        df["comment_text"] = raw.iloc[:, -1].astype(str)
    if "shortcode" not in df.columns:
        df["shortcode"] = default_shortcode
    if "author" not in df.columns:
        df["author"] = "unknown_user"
    df = df[["shortcode", "author", "comment_text"]].copy()
    for col in df.columns:
        df[col] = df[col].fillna("").astype(str).str.strip()
    df.loc[df["shortcode"] == "", "shortcode"] = default_shortcode
    return df[df["comment_text"] != ""].drop_duplicates().reset_index(drop=True)


def batch_key(platform: str, username: str) -> str:
    """Key of an account in batch_progress.json (Instagram keeps the plain username, as in the console)."""
    return username if platform == "instagram" else f"{platform}:{username}"


def analyze_texts(texts, top_lemmas: int = 25, top_pairs: int = 15, top_mentions: int = 10,
                  cloud_size: int = 100, progress: dict | None = None) -> dict:
    """
    One pass over the texts: lemma and word-pair (bigram) frequencies and @mentions,
    with the same lemmatizer and stopwords as the console analysis.
    """
    words, mentions = Counter(), Counter()
    pairs = nlp_engine.PhraseCounter()  # counted by lemma, shown as people wrote them
    count = 0
    if progress is not None:
        progress.update(stage="counting", done=0, total=len(texts))
    for i, text in enumerate(texts):
        if progress is not None and i % 5000 == 0:
            progress["done"] = i
        if not isinstance(text, str) or not text.strip():
            continue
        mentions.update(nlp_engine.extract_mentions(text))
        if not nlp_engine.is_stats_language(text):  # words are counted for Ukrainian and English only
            continue
        count += 1
        runs = nlp_engine._word_runs(text)
        words.update(lemma for run in runs for lemma, _ in run)
        pairs.add_runs(runs)
    return {
        "texts": count,
        "unique_lemmas": len(words),
        "pairs_2plus": sum(1 for n in pairs.counts.values() if n >= 2),
        "mentioned_accounts": len(mentions),
        "mentions_total": sum(mentions.values()),
        "lemmas": words.most_common(top_lemmas),
        "pairs": pairs.most_common(top_pairs),
        "mentions": mentions.most_common(top_mentions),
        "cloud": words.most_common(cloud_size),
    }
