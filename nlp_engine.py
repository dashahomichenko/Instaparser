"""Лінгвістичне ядро (тиждень 2): етап 4 — NLP, етап 5 — пошук Okapi BM25."""
import os
import re
from collections import Counter
from functools import lru_cache

import numpy as np
import pandas as pd

try:
    import pymorphy3
    MORPH = pymorphy3.MorphAnalyzer(lang="uk")
except Exception:
    MORPH = None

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

# Службові слова англійською та російською: у коментарях їх багато, і без цього списку
# «the», «and», «что», «это» потрапляють у топ лем і на мапи тем
ENGLISH_STOPWORDS = {
    "the", "an", "and", "or", "but", "if", "of", "to", "in", "on", "at", "by", "for", "with", "from", "as",
    "is", "are", "was", "were", "be", "been", "being", "am", "it", "its", "it's", "this", "that", "that's",
    "these", "those", "me", "my", "we", "our", "us", "you", "your", "you're", "he", "him", "his", "she",
    "her", "they", "them", "their", "what", "which", "who", "whom", "so", "not", "no", "do", "does", "did",
    "don't", "have", "has", "had", "will", "would", "can", "can't", "could", "just", "all", "any", "there",
    "here", "than", "then", "too", "very", "also", "about", "up", "out", "into", "over", "more", "most",
    "some", "such", "only", "own", "same", "how", "when", "where", "why", "i'm", "im",
}
RUSSIAN_STOPWORDS = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то", "все", "она", "так", "его",
    "но", "да", "ты", "к", "у", "же", "вы", "за", "бы", "по", "только", "ее", "её", "мне", "было", "вот",
    "от", "меня", "еще", "ещё", "нет", "о", "из", "ему", "когда", "даже", "ну", "ли", "если", "уже", "или",
    "ни", "быть", "был", "него", "до", "вас", "уж", "вам", "ведь", "там", "себя", "ей", "они", "тут", "где",
    "есть", "надо", "ней", "для", "мы", "тебя", "их", "чем", "была", "сам", "чтоб", "чтобы", "без", "чего",
    "тоже", "себе", "под", "будет", "ж", "тогда", "кто", "этот", "того", "потому", "этого", "какой", "ним",
    "здесь", "этом", "мой", "тем", "нее", "были", "при", "об", "хоть", "над", "тот", "через", "эти", "нас",
    "про", "них", "какая", "эту", "моя", "этой", "том", "такой", "им", "это", "очень", "вообще", "просто",
}
# Слова-«наповнювачі»: займенники, частки, вигуки, службові дієслова, скорочення адрес тощо.
# Вони майже в кожному тексті й нічого не кажуть про тему, тому не мають бути в статистиці
# ні як окремі слова, ні у словосполученнях. Тут і словоформи, і леми (те, що повертає pymorphy3).
FILLER_WORDS_UK = {
    # займенники та означення
    "свій", "своя", "своє", "свої", "весь", "вся", "все", "всі", "усе", "усі", "увесь", "кожний", "кожен",
    "кожна", "кожне", "такий", "така", "таке", "такі", "інший", "інша", "інше", "інші", "той", "цей", "якийсь",
    "будь-який", "деякий", "жодний", "жоден", "ніякий", "сам", "самий", "себе", "собі", "собою", "мені", "тобі",
    "йому", "їй", "нам", "вам", "їм", "ним", "нею", "ними", "нього", "неї", "них", "мною", "тобою", "вами",
    "нами", "наш", "ваш", "чий", "хтось", "щось", "десь", "якось", "колись", "абищо", "дещо", "ніщо", "нічим",
    # частки, сполучники, прислівники-наповнювачі
    "ж", "же", "би", "б", "аж", "лише", "тільки", "лиш", "навіть", "просто", "взагалі", "мабуть", "напевно",
    "напевне", "справді", "дійсно", "звичайно", "звісно", "зараз", "тепер", "потім", "тому", "тоді", "завжди",
    "ніколи", "інколи", "іноді", "часто", "майже", "зовсім", "досить", "трохи", "більше", "менше", "більш",
    "менш", "найбільше", "скільки", "стільки", "багато", "мало", "після", "перед", "серед", "між", "біля",
    "навколо", "поки", "доки", "поки що", "адже", "проте", "однак", "отже", "тобто", "зокрема", "наприклад",
    "щоб", "аби", "ніж", "наче", "ніби", "немов", "мов", "ну", "от", "ось", "он", "ага", "угу", "еге", "ой",
    "ах", "ох", "ех", "ого", "ха", "хаха", "хахаха", "ахах", "ахаха", "ахахах", "лол", "ок", "окей", "ага",
    "типу", "короче", "блін", "капець", "нехай", "хай", "так", "ні", "нема", "немає", "немати", "також", "тощо", "той",
    "сьогодні", "вчора", "завтра", "тут", "там", "туди", "сюди", "звідси", "всюди", "скрізь", "ніде",
    "один", "одна", "одне", "одні", "два", "дві", "три", "перший", "другий", "раз", "разом", "окремо",
    "саме", "ще", "вже", "уже", "дуже", "майже", "можливо", "мабуть", "певно", "нібито", "начебто",
    "чомусь", "навіщо", "звідки", "куди", "скільки", "наскільки", "оскільки", "тобто", "причому", "втім",
    "особливо", "головне", "загалом", "взагалі-то", "доречі", "до речі", "окрім", "крім", "замість",
    "щодо", "згідно", "внаслідок", "завдяки", "протягом", "впродовж", "вздовж", "попри", "всередині",
    # службові та загальні дієслова
    "бути", "мати", "могти", "можу", "може", "можуть", "стати", "стає", "робити", "зробити", "хотіти",
    "казати", "сказати", "говорити", "знати", "дати", "давати", "йти", "піти", "іти", "прийти", "бачити",
    "побачити", "думати", "вважати", "виходити", "здаватися", "мусити", "слід", "варто", "треба", "потрібно",
    "необхідно", "можна", "не можна", "давай", "давайте",
    # скорочення (адреси, одиниці, дати)
    "вул", "р-н", "обл", "просп", "пров", "буд", "кв", "м", "с", "смт", "р", "рр", "ст", "тис", "млн", "млрд",
    "грн", "год", "хв", "сек", "км", "кг", "див", "тел", "т", "д", "ін", "інш", "пл",
}
FILLER_WORDS_EN = {
    "like", "lol", "omg", "oh", "ohh", "yeah", "yes", "yep", "wow", "ok", "okay", "hey", "hi", "hello", "haha",
    "hahaha", "lmao", "get", "got", "gets", "one", "two", "much", "many", "really", "even", "still", "well",
    "back", "now", "know", "think", "make", "made", "see", "go", "going", "gone", "way", "thing", "things",
    "dont", "cant", "didnt", "doesnt", "isnt", "wasnt", "wont", "ive", "youre", "thats", "theres", "lets",
    "let", "say", "said", "says", "take", "come", "want", "need", "never", "always", "ever", "every", "each",
    "other", "another", "both", "should", "may", "might", "must", "shall", "being", "because", "while",
    "after", "before", "again", "off", "down", "under", "through", "between", "around", "something", "anything",
    "everything", "nothing", "someone", "anyone", "everyone", "today", "yet", "already", "soon", "maybe",
    "actually", "literally", "basically", "probably", "pretty", "quite", "rather", "u", "ur", "pls", "plz",
    "via", "per", "etc", "st", "ave", "mr", "mrs", "ms",
}
FILLER_WORDS_RU = {
    "весь", "всё", "свой", "такой", "который", "мочь", "сказать", "говорить", "знать", "хотеть", "делать",
    "сделать", "стать", "иметь", "один", "два", "можно", "нужно", "ничего", "сейчас", "потом", "всегда",
    "никогда", "типа", "короче", "блин", "ага", "ой", "ах", "ох", "хаха", "лол", "ок", "окей", "наверное",
    "конечно", "действительно", "больше", "меньше", "сколько", "столько", "после", "перед", "между", "среди",
    "кроме", "вместо", "который", "какой-то", "что-то", "кто-то", "где-то", "как-то", "сегодня", "вчера",
    "завтра", "ещё", "лишь", "почти", "совсем", "давай", "давайте", "пожалуйста", "спасибо", "мой", "твой",
}
STOPWORDS = (UKRAINIAN_STOPWORDS | ENGLISH_STOPWORDS | RUSSIAN_STOPWORDS
             | FILLER_WORDS_UK | FILLER_WORDS_EN | FILLER_WORDS_RU)

# Слова, які словник pymorphy3 зводить до хибної леми (війни -> «війнути», люди -> «люда»,
# роки -> «рок», Львова -> «львов»). Тут їхні правильні початкові форми.
LEMMA_FIXES = {
    "війни": "війна", "війні": "війна", "війну": "війна", "війною": "війна", "війн": "війна",
    "люди": "людина", "людей": "людина", "людям": "людина", "людьми": "людина", "людях": "людина",
    "людини": "людина", "людину": "людина", "людиною": "людина", "людині": "людина",
    "роки": "рік", "років": "рік", "року": "рік", "роком": "рік", "роках": "рік", "рокам": "рік",
    "роботи": "робота", "роботу": "робота", "роботі": "робота", "роботою": "робота",
    "львова": "львів", "львові": "львів", "львовом": "львів",
    "дітей": "дитина", "діти": "дитина", "дітям": "дитина", "дітьми": "дитина", "дітях": "дитина",
    "волі": "воля", "волю": "воля", "свободи": "свобода",
    "людина": "людина", "рік": "рік",  # без цього словник давав «людин» і «ріка»
    "герой": "герой", "героя": "герой", "герою": "герой", "героям": "герой", "героїв": "герой",
    "герої": "герой", "героями": "герой", "героєм": "герой", "героях": "герой",
    "щирий": "щирий", "щирі": "щирий", "щире": "щирий", "щиру": "щирий", "щира": "щирий", "щирого": "щирий",
    "щирих": "щирий", "щирим": "щирий", "щирою": "щирий",
    "молодці": "молодець", "молодець": "молодець", "молодцям": "молодець",
    "бажаю": "бажати", "бажаємо": "бажати", "боляче": "боляче",
    "вбивці": "вбивця", "вбивця": "вбивця", "вбивцю": "вбивця", "вбивць": "вбивця", "вбивцям": "вбивця",
    "нато": "нато", "скоріше": "скорий", "скорішого": "скорий", "скорішої": "скорий", "скорішу": "скорий",
    "украина": "украина", "украине": "украина", "украину": "украина", "украины": "украина",
    "украиной": "украина", "нахуй": "нахуй",
}
FILLER_WORDS_UK |= {"тих", "тим", "того", "тому", "тією", "тій", "ту", "хотітися", "хочеться", "хотілося",
                    "хотілось", "значить", "значити", "пусть", "своих", "своим", "своими", "своей", "своего",
                    "своему", "свою", "своё", "свои", "бла", "ля", "лялям"}
STOPWORDS |= FILLER_WORDS_UK

# Версія лематизації: змінюється, коли змінюються правила (за нею перевіряється кеш лем на диску)
LEMMATIZER_VERSION = 5

# ---------------- англійські слова: множина -> однина (pymorphy3 англійської не знає)
_EN_IRREGULAR = {
    "children": "child", "men": "man", "women": "woman", "lives": "life", "wives": "wife", "feet": "foot",
    "teeth": "tooth", "mice": "mouse", "heroes": "hero", "potatoes": "potato", "tomatoes": "tomato",
    "movies": "movie", "cookies": "cookie", "ukraini": "ukraine",  # «slava ukraini» — транслітерація
}
# Слова на -s, які не є множиною
_EN_KEEP_S = {
    "always", "news", "russia", "yes", "his", "its", "this", "thus", "does", "goes", "was", "has", "as", "is",
    "us", "jesus", "texas", "paris", "belarus", "series", "species", "perhaps", "besides", "sometimes",
    "christmas", "politics", "physics", "mathematics", "hamas", "gas", "bias", "alias", "atlas", "canvas",
    "chaos", "lens", "means", "nazis", "status",
}


def _english_lemma(word: str) -> str:
    """Обережна нормалізація: лише відомі форми та множина на -s, щоб не калічити слова."""
    if word in _EN_IRREGULAR:
        return _EN_IRREGULAR[word]
    if word.endswith("'s"):
        word = word[:-2]
    if word == "nazis":
        return "nazi"
    if len(word) < 4 or "'" in word or word in _EN_KEEP_S or not word.endswith("s") or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "shes", "ches", "xes")):
        return word[:-2]
    return word[:-1]


# ---------------- статистика лише для українських та англійських текстів
_RUSSIAN_LETTERS = re.compile("[ыэъё]")
_UKRAINIAN_LETTERS = re.compile("[іїєґ]")
_RUSSIAN_MARKERS = {"что", "это", "как", "они", "она", "если", "когда", "или", "был", "очень", "всех", "кто",
                    "где", "его", "еще", "только", "уже"}
# Службові слова інших мов латиницею (ті, що збігаються з англійськими, сюди не входять)
_FOREIGN_MARKERS = set("""
de la el los las que por para con una es y pero como esta este muy del al lo su sus todo gracias hola
verdad porque cuando nada bien dios contra
le les des est et une dans pour avec pas sur qui merci je tu nous vous cette mais très
der das und ist nicht ein eine mit für auf ich du sie wir auch danke sehr aber
il che non per sono della gli questo grazie anche
não uma com você obrigado muito isso
nie jest się na tak jak dla czy bardzo
het een van niet ik
""".split())
_ENGLISH_MARKERS = ENGLISH_STOPWORDS | {"thank", "thanks", "love", "god", "bless", "glory", "good", "people",
                                        "war", "happy", "support", "stand", "please", "great", "heroes"}
_ANY_WORD = re.compile(r"[^\W\d_]+")


def is_stats_language(text: str) -> bool:
    """
    Чи враховувати текст у статистиці: українська або англійська. Визначення приблизне (без словників
    мов): російська — за літерами й службовими словами, інші латиничні — за службовими словами.
    """
    if not isinstance(text, str):
        return False
    low = re.sub(r"https?://\S+|www\.\S+|@[\w.]+", " ", text).lower()
    words = _ANY_WORD.findall(low)
    if any("а" <= c <= "я" or c in "іїєґё" for c in low):
        if _RUSSIAN_LETTERS.search(low):
            return False
        return bool(_UKRAINIAN_LETTERS.search(low)) or not _RUSSIAN_MARKERS.intersection(words)
    english = sum(w in _ENGLISH_MARKERS for w in words)
    foreign = sum(w in _FOREIGN_MARKERS for w in words)
    accented = any(c.isalpha() and not c.isascii() for w in words for c in w)
    return not (foreign > english or (accented and not english))

# Варіанти апострофа (’ ʼ ‘ ` ´ ′). Словник pymorphy3 знає лише звичайний «'»: з іншими «памʼять»
# розпадалася на «пам» + «ять», а «сім’я» отримувала хибну лему «сім’ь».
_APOSTROPHES = re.compile("[\u2019\u02bc\u2018`\u00b4\u2032]")

# Шрифти з підтримкою кирилиці (стандартний шрифт WordCloud малює квадрати замість літер)
_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

_WORD_RE = re.compile(r"[а-яА-ЯіІїЇєЄґҐa-zA-Z'\-]+")


def extract_mentions(text: str) -> list[str]:
    """Витягує список усіх згаданих через @ нікнеймів (r'@([\\w.]+)')."""
    if not text or not isinstance(text, str):
        return []
    return [m.lower().rstrip(".") for m in re.findall(r"@([\w.]+)", text) if m.strip(".")]


def clean_text(text: str) -> str:
    """Прибирає посилання, @теги, емодзі та спецсимволи, лишає лише літери."""
    if not text or not isinstance(text, str):
        return ""
    t = _APOSTROPHES.sub("'", text)
    t = re.sub(r"https?://\S+|www\.\S+", " ", t)
    t = re.sub(r"@[\w.]+", " ", t)
    t = re.sub(r"[^а-яА-ЯіІїЇєЄґҐa-zA-Z'\s-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@lru_cache(maxsize=500_000)
def lemmatize_word(word: str) -> str:
    """Зводить слово до початкової форми (замовила, замовлю -> замовити)."""
    word = _APOSTROPHES.sub("'", word.strip().lower()).strip("-'")
    if word in LEMMA_FIXES:
        return LEMMA_FIXES[word]
    if word.isascii():
        return _english_lemma(word)
    if not word or MORPH is None:
        return word
    try:
        return MORPH.parse(word)[0].normal_form
    except Exception:
        return word


def lemmatize_text(text: str, remove_stopwords: bool = True, min_len: int = 2) -> list[str]:
    """Очищує текст, розбиває на слова, відкидає стоп-слова і повертає список лем."""
    if not remove_stopwords:
        lemmas = []
        for w in _WORD_RE.findall(clean_text(text)):
            w = w.lower().strip("-'")
            if len(w) >= min_len:
                lemmas.append(lemmatize_word(w))
        return lemmas
    return [lemma for run in lemma_runs(text, min_len) for lemma in run]


def lemma_runs(text: str, min_len: int = 2) -> list[list[str]]:
    """
    Леми змістовних слів, розбиті на відрізки там, де в тексті стояло стоп-слово чи наповнювач.
    Словосполучення беруться лише з одного відрізка, тому «місто, яке ми любимо» не дає пари
    «місто любити»: між цими словами в тексті були інші слова.
    """
    return [[lemma for lemma, _ in run] for run in _word_runs(text, min_len)]


def _word_runs(text: str, min_len: int = 2) -> list[list[tuple[str, str]]]:
    """Як lemma_runs, але кожне слово — пара (лема, слово як у тексті)."""
    runs, run = [], []
    for w in _WORD_RE.findall(clean_text(text)):
        w = w.lower().strip("-'")
        lemma = lemmatize_word(w) if len(w) >= min_len and w not in STOPWORDS else ""
        if not lemma or lemma in STOPWORDS or len(lemma) < min_len:
            if run:
                runs.append(run)
                run = []
            continue
        run.append((lemma, w))
    if run:
        runs.append(run)
    return runs


def text_bigrams(text: str) -> list[str]:
    """Словосполучення з двох сусідніх змістовних лем одного тексту."""
    return [f"{a} {b}" for run in lemma_runs(text) for a, b in zip(run, run[1:])]


class PhraseCounter:
    """
    Рахує словосполучення за лемами (тож «вічна пам'ять» і «вічної пам'яті» — одна пара),
    а показує кожне так, як його найчастіше писали в текстах: «вічна пам'ять», а не «вічний пам'ять».
    """

    def __init__(self):
        self.counts: Counter = Counter()
        self.forms: dict[str, Counter] = {}

    def add_text(self, text: str):
        self.add_runs(_word_runs(text))

    def add_runs(self, runs: list[list[tuple[str, str]]]):
        for run in runs:
            for (la, wa), (lb, wb) in zip(run, run[1:]):
                key = f"{la} {lb}"
                self.counts[key] += 1
                self.forms.setdefault(key, Counter())[f"{wa} {wb}"] += 1

    def most_common(self, top_n: int | None = None) -> list[tuple[str, int]]:
        return [(self.forms[key].most_common(1)[0][0], n) for key, n in self.counts.most_common(top_n)]

    def __len__(self):
        return len(self.counts)


def get_word_frequencies(texts, top_n: int = 25) -> list[tuple[str, int]]:
    """Частотність окремих лем."""
    counter = Counter()
    for t in texts:
        if is_stats_language(t):
            counter.update(lemmatize_text(t))
    return counter.most_common(top_n)


def get_bigram_frequencies(texts, top_n: int = 20) -> list[tuple[str, int]]:
    """
    Частотність словосполучень із двох сусідніх змістовних слів (біграм), без стоп-слів і наповнювачів.
    Рахуються за лемами, а показуються в найчастішій формі з текстів («вічна пам'ять»).
    """
    counter = PhraseCounter()
    for t in texts:
        if is_stats_language(t):
            counter.add_text(t)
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


_KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm", "йцукенгшщзхї", "фівапролджє", "ячсмитьбю")
_KEY_POS = {ch: (r % 3, c) for r, row in enumerate(_KEYBOARD_ROWS) for c, ch in enumerate(row)}


def _far_keys(a: str, b: str) -> int:
    """
    Скільки замінених літер стоять на клавіатурі не поруч (для слів однакової довжини). Помилка
    «wotd» замість «word» — сусідня клавіша, тож «word» імовірніший за «wood», хоч обидва за 1 літеру.
    """
    if len(a) != len(b):
        return 0
    far = 0
    for x, y in zip(a, b):
        if x != y:
            px, py = _KEY_POS.get(x), _KEY_POS.get(y)
            if not px or not py or abs(px[0] - py[0]) > 1 or abs(px[1] - py[1]) > 1:
                far += 1
    return far


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Відстань Дамерау-Левенштейна (з перестановкою сусідніх літер); якщо більша за limit — limit + 1."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1] if prev[-1] <= limit else limit + 1


class BM25Search:
    """
    Ранжований пошук по коментарях (Okapi BM25 над лемами). Формула й параметри ті самі, що в
    rank_bm25.BM25Okapi (k1=1.5, b=0.75, epsilon=0.25), але індекс інвертований: для кожної леми
    зберігаються лише коментарі, де вона є. Тож пошук по сотнях тисяч коментарів (усі профілі бази)
    займає частку секунди й небагато пам'яті. tokens — уже лематизований корпус (той самий порядок,
    що й рядки df), щоб не лематизувати повторно (див. corpus_search.py).
    """
    K1, B, EPSILON = 1.5, 0.75, 0.25

    def __init__(self, df: pd.DataFrame, text_column: str = "comment_text", tokens: list[list[str]] | None = None):
        self.df = df.reset_index(drop=True) if df is not None else pd.DataFrame()
        self.text_column = text_column
        self._ready = False
        if self.df.empty or text_column not in self.df.columns:
            return
        corpus = tokens if tokens is not None else [lemmatize_text(t, remove_stopwords=False)
                                                    for t in self.df[text_column].fillna("").astype(str)]
        if len(corpus) != len(self.df):
            raise ValueError("tokens must have one entry per row of df")
        if any(corpus):
            self._build(corpus)

    def _build(self, corpus: list[list[str]]):
        corpus = [doc or [""] for doc in corpus]  # як у rank_bm25 для порожніх коментарів
        n_docs = len(corpus)
        vocab: dict[str, int] = {}
        flat = np.fromiter((vocab.setdefault(w, len(vocab)) for doc in corpus for w in doc), dtype=np.int64)
        doc_len = np.fromiter((len(doc) for doc in corpus), dtype=np.int64, count=n_docs)
        doc_of_token = np.repeat(np.arange(n_docs, dtype=np.int64), doc_len)
        # пари (лема, коментар) з кількістю повторів; np.unique сортує за лемою, далі за коментарем
        pairs, freqs = np.unique(flat * n_docs + doc_of_token, return_counts=True)
        terms = pairs // n_docs
        self._docs = (pairs % n_docs).astype(np.int32)
        self._freqs = freqs.astype(np.float64)
        docs_with_term = np.bincount(terms, minlength=len(vocab))
        self._starts = np.concatenate(([0], np.cumsum(docs_with_term)))
        idf = np.log(n_docs - docs_with_term + 0.5) - np.log(docs_with_term + 0.5)
        idf[idf < 0] = self.EPSILON * idf.mean()  # правило rank_bm25 для слів із більш ніж половини документів
        self._doc_len = doc_len.astype(np.float64)
        self._idf, self._vocab, self._avgdl = idf, vocab, self._doc_len.mean()
        self._doc_freq = docs_with_term
        self._by_len = None  # словник для пошуку схожих за написанням слів (будується за першим запитом)
        self._ready = True

    def search(self, query: str, top_k: int = 15) -> pd.DataFrame:
        """Коментарі, де є хоч одна лема запиту, за спаданням bm25_score; порожній DataFrame, якщо збігів немає."""
        if not self._ready:
            return pd.DataFrame()
        return self._search_tokens(lemmatize_text(query, remove_stopwords=False), top_k)

    def similar_terms(self, word: str, limit: int = 3) -> list[str]:
        """
        Слова корпусу, схожі на `word` за написанням (1 помилка для коротких слів, до 2 для довших:
        зайва, пропущена, замінена чи переставлена літера). Найближчі й найчастіші — першими.
        """
        if not self._ready or len(word) < 3:
            return []
        if self._by_len is None:
            by_len: dict[int, list[tuple[str, int]]] = {}
            for term, tid in self._vocab.items():
                if term:
                    by_len.setdefault(len(term), []).append((term, tid))
            self._by_len = by_len
        max_dist = 1 if len(word) <= 4 else 2
        letters = set(word)
        found = []
        for length in range(len(word) - max_dist, len(word) + max_dist + 1):
            for term, tid in self._by_len.get(length, ()):
                if term == word or len(letters.symmetric_difference(term)) > 2 * max_dist:
                    continue
                dist = _edit_distance(word, term, max_dist)
                if dist <= max_dist:
                    found.append((dist, _far_keys(word, term), -int(self._doc_freq[tid]), term))
        found.sort()
        best = found[0][0] if found else 0
        return [f[-1] for f in found if f[0] == best][:limit]  # лише найближчі: «wotld» -> world, would (не old)

    def search_with_suggestions(self, query: str, top_k: int = 15) -> tuple[pd.DataFrame, dict[str, list[str]]]:
        """
        Як search(), але слова запиту, яких немає в жодному коментарі (наприклад, з помилкою: «wotd»),
        замінюються схожими за написанням словами корпусу («word»). Повертає (результати,
        {слово запиту: [схожі слова, за якими шукали]}); словник порожній, якщо всі слова знайдено як є.
        """
        if not self._ready:
            return pd.DataFrame(), {}
        tokens = lemmatize_text(query, remove_stopwords=False)
        missing = [t for t in dict.fromkeys(tokens) if t not in self._vocab]
        if not missing:
            return self._search_tokens(tokens, top_k), {}
        typed = {}  # лема -> слово, як його ввели (щоб показати користувачеві саме його)
        for w in _WORD_RE.findall(clean_text(query)):
            w = w.lower().strip("-'")
            typed.setdefault(lemmatize_word(w), w)
        similar, expanded = {}, [t for t in tokens if t in self._vocab]
        for t in missing:
            word = typed.get(t, t)
            options = self.similar_terms(word)  # для слова з помилкою лема буває дивною: спершу саме слово
            options += [x for x in self.similar_terms(t) if x not in options and t != word]
            if options:
                similar[word] = options[:3]
                expanded += options[:3]
        return self._search_tokens(expanded, top_k), similar

    def _search_tokens(self, tokens: list[str], top_k: int) -> pd.DataFrame:
        if not tokens:
            return pd.DataFrame()
        scores = np.zeros(len(self._doc_len))
        matched = np.zeros(len(self._doc_len), dtype=bool)
        for q in tokens:  # повтор слова в запиті підсилює його, як у rank_bm25
            tid = self._vocab.get(q)
            if tid is None:
                continue
            docs = self._docs[self._starts[tid]:self._starts[tid + 1]]
            tf = self._freqs[self._starts[tid]:self._starts[tid + 1]]
            norm = self.K1 * (1 - self.B + self.B * self._doc_len[docs] / self._avgdl)
            scores[docs] += self._idf[tid] * tf * (self.K1 + 1) / (tf + norm)
            matched[docs] = True
        hits = np.nonzero(matched)[0]
        if not len(hits):
            return self.df.iloc[0:0].assign(bm25_score=pd.Series(dtype=float))
        top = hits[np.lexsort((hits, -scores[hits]))][:top_k]  # за балом, при рівних — у порядку корпусу
        res = self.df.iloc[top].copy()
        res["bm25_score"] = scores[top].round(3)
        return res
