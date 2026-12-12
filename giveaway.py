"""
Розіграші (Giveaway): відбір учасників серед коментарів за правилами та чесний вибір переможців.

Спільне ядро для консолі (main.py, пункт 16) і настільного застосунку (gui/). Без мережі та бази,
тому все легко перевірити тестами. Жеребкування відтворюване: той самий список учасників і те саме
«зерно» завжди дають тих самих переможців, тож результат можна показати й перевірити.
"""
import random
import re
from collections import Counter
from datetime import datetime

import pandas as pd

import nlp_engine

# Причини, з яких коментар не допущено до розіграшу (ключ -> текст для звіту)
REJECT_REASONS = {
    "no_author": "без автора",
    "excluded": "виключені акаунти (організатор тощо)",
    "word": "немає обов'язкового слова",
    "tags": "замало відмічених друзів @",
    "bot": "схожі на ботів",
    "repeat": "повторні коментарі того самого автора",
}


def _norm_text(text) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _norm_user(name) -> str:
    return str(name or "").strip().lstrip("@").lower()


# Ознаки бота, які можна вмикати окремо (ключ -> опис для інтерфейсу та звіту)
BOT_CHECKS = {
    "digits": "5+ цифр підряд у нікнеймі (user482913)",
    "copies": "той самий текст від 3+ різних акаунтів",
    "no_letters": "коментар без жодної літери (лише емодзі чи @теги)",
    "links": "посилання в коментарі (http, www, t.me)",
    "promo": "рекламні фрази (заробіток, крипта, «пиши в дірект»…)",
    "flood": "5+ коментарів від одного автора під цим постом",
}
DEFAULT_BOT_CHECKS = ("digits", "copies")  # як було раніше, коли фільтр був однією галочкою

_LINK_RE = re.compile(r"https?://|www\.|\bt\.me/|\bbit\.ly/|\w+\.(?:com|ru|ua|net|io|xyz|top|shop)/", re.I)
_PROMO_RE = re.compile(
    r"заробі?т|заробля|дохід|доход|пасивн\w* дох|крипт|crypto|bitcoin|біткоїн|forex|форекс|інвестиц|инвестиц|"
    r"казино|casino|ставк\w* на спорт|пиши\w* в (?:дірект|директ|лс|особист)|пиши\w* в dm|check (?:my|out my) "
    r"(?:profile|bio)|dm me|link in (?:my )?bio|посилання (?:в|у) (?:моєму )?(?:профілі|біо)|"
    r"підпишись на мене|подпишись на меня|follow me|onlyfans|розкрутк|накрутк|раскрутк|promo ?code|промокод",
    re.I)
_LETTER_RE = re.compile(r"[^\W\d_]")


def bot_checks(filter_bots) -> tuple[str, ...]:
    """filter_bots: True (звичайні ознаки), False/None (без фільтра) або перелік ключів із BOT_CHECKS."""
    if filter_bots is True:
        return DEFAULT_BOT_CHECKS
    if not filter_bots:
        return ()
    return tuple(k for k in filter_bots if k in BOT_CHECKS)


def bot_reason(author: str, text: str, text_authors: dict, checks=DEFAULT_BOT_CHECKS,
               author_counts: dict | None = None) -> str | None:
    """Перша ознака бота з `checks`, яку має коментар (ключ із BOT_CHECKS), або None."""
    text = str(text or "")
    for check in checks:
        if check == "digits" and re.search(r"\d{5,}", author or ""):
            return check
        if check == "copies":
            key = _norm_text(text)
            if key and len(text_authors.get(key, ())) >= 3:
                return check
        if check == "no_letters" and not _LETTER_RE.search(re.sub(r"@[\w.]+", " ", text)):
            return check
        if check == "links" and _LINK_RE.search(text):
            return check
        if check == "promo" and _PROMO_RE.search(text):
            return check
        if check == "flood" and author_counts and author_counts.get((author or "").lower(), 0) >= 5:
            return check
    return None


def looks_like_bot(author: str, text: str, text_authors: dict, checks=DEFAULT_BOT_CHECKS) -> bool:
    """Чи схожий автор коментаря на бота за вибраними ознаками (за замовчуванням: цифри в нікнеймі, копії)."""
    return bot_reason(author, text, text_authors, checks) is not None


def screen_comments(comments: list[dict], required_word: str = "", min_tags: int = 0, one_per_user: bool = True,
                    filter_bots=True, exclude=None, bot_details: Counter | None = None) -> tuple[list[dict], Counter]:
    """
    Відбирає коментарі, що відповідають правилам. Кожен коментар: {'author', 'comment_text'[, 'shortcode']}.
    filter_bots: True (звичайні ознаки), False або перелік ознак із BOT_CHECKS.
    Повертає (учасники у сталому порядку, Counter відсіяних за причинами з REJECT_REASONS).
    bot_details (необов'язковий Counter) отримує кількість відсіяних ботів за кожною ознакою.
    """
    checks = bot_checks(filter_bots)
    text_authors: dict[str, set] = {}
    author_counts: Counter = Counter()
    for c in comments:
        text_authors.setdefault(_norm_text(c.get("comment_text")), set()).add(str(c.get("author", "")))
        author_counts[str(c.get("author", "") or "").strip().lstrip("@").lower()] += 1

    word = (required_word or "").strip().lower()
    excluded = {_norm_user(e) for e in (exclude or ()) if _norm_user(e)}
    rejected: Counter = Counter()
    pool = []
    for c in comments:
        author = str(c.get("author", "") or "").strip().lstrip("@")
        text = str(c.get("comment_text", "") or "")
        if not author:
            rejected["no_author"] += 1
        elif author.lower() in excluded:
            rejected["excluded"] += 1
        elif word and word not in text.lower():
            rejected["word"] += 1
        elif min_tags and len(set(nlp_engine.extract_mentions(text)) - {author.lower()}) < min_tags:
            rejected["tags"] += 1
        elif checks and (reason := bot_reason(author, text, text_authors, checks, author_counts)):
            rejected["bot"] += 1
            if bot_details is not None:
                bot_details[reason] += 1
        else:
            entry = {"author": author, "comment_text": text}
            if c.get("shortcode"):
                entry["shortcode"] = str(c["shortcode"])
            pool.append(entry)

    pool.sort(key=lambda c: (c["author"].lower(), c["comment_text"], c.get("shortcode", "")))
    if one_per_user:
        seen, unique = set(), []
        for c in pool:
            if c["author"].lower() in seen:
                rejected["repeat"] += 1
            else:
                seen.add(c["author"].lower())
                unique.append(c)
        pool = unique
    return pool, rejected


def giveaway_pool(comments: list[dict], required_word: str = "", min_tags: int = 0,
                  one_per_user: bool = True, filter_bots=True) -> list[dict]:
    """Лише список учасників (без статистики відсіяних)."""
    return screen_comments(comments, required_word, min_tags, one_per_user, filter_bots)[0]


def _candidates(pool: list[dict], exclude) -> list[dict]:
    excluded = {_norm_user(e) for e in (exclude or ())}
    return [c for c in pool if c["author"].lower() not in excluded]


def draw_winner(pool: list[dict], seed: str, exclude: set[str] | None = None) -> dict | None:
    """Один переможець: той самий список учасників і зерно завжди дають того самого переможця."""
    candidates = _candidates(pool, exclude)
    return random.Random(seed).choice(candidates) if candidates else None


def draw_winners(pool: list[dict], seed: str, count: int = 1, exclude=None) -> list[dict]:
    """
    Кілька різних переможців, відтворювано за зерном. Якщо автору дозволено кілька шансів
    (кілька коментарів), шанси більші, але виграти він може лише раз.
    """
    candidates = _candidates(pool, exclude)
    winners, seen = [], set()
    for c in random.Random(seed).sample(candidates, len(candidates)):
        if c["author"].lower() not in seen:
            seen.add(c["author"].lower())
            winners.append(c)
            if len(winners) >= count:
                break
    return winners


def make_seed() -> str:
    """Зерно за замовчуванням: поточні дата й час (показуються разом із результатом)."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def result_tables(pool: list[dict], winners: list[dict], rules: dict) -> dict[str, pd.DataFrame]:
    """Таблиці для звіту: правила, переможці, усі допущені учасники (з позначкою переможця)."""
    won = {w["author"].lower(): i for i, w in enumerate(winners, 1)}
    cols = ["author", "comment_text"] + (["shortcode"] if any("shortcode" in c for c in pool) else [])
    participants = pd.DataFrame([{k: c.get(k, "") for k in cols} for c in pool], columns=cols)
    participants.insert(0, "№", range(1, len(participants) + 1))
    participants["winner"] = [f"#{won[a.lower()]}" if a.lower() in won else "" for a in participants["author"]]
    winners_df = pd.DataFrame([{"place": i, **{k: w.get(k, "") for k in cols}} for i, w in enumerate(winners, 1)],
                              columns=["place"] + cols)
    rules_df = pd.DataFrame({"rule": list(rules.keys()), "value": [str(v) for v in rules.values()]})
    return {"Rules": rules_df, "Winners": winners_df, "Participants": participants}
