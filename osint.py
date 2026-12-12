"""
OSINT-аналітика коментарів (NetworkX + PyVis):
  • граф згадок — хто кого відмічає через @, спільноти та підозрілі акаунти;
  • смислова мапа «пости → ключові леми»;
  • досьє на користувача;
  • перетин аудиторії між постами та найвідданіші коментатори.

Спільне ядро для консолі (main.py, пункт 15) і застосунку. Тут немає мережі й бази:
пошук того самого автора в інших профілях бази — у database.find_author_comments.
"""
import html
import math
import re
from collections import Counter, defaultdict
from itertools import combinations

import networkx as nx
import pandas as pd

import nlp_engine

# Кольори вузлів (ті самі тони, що й у застосунку)
COLOR_OWNER = "#b80a7f"
COLOR_TAGGER = "#c6aebd"
COLOR_MENTIONED = "#a6b7c0"
COLOR_POST = "#8a7f99"
COLOR_LEMMA = "#e8c27a"

MIN_COPY_TEXT_LEN = 15  # коротке «Дякую!» чи «🔥🔥» пишуть і справжні люди — такі тексти не вважаємо копіпастом


def _user(name) -> str:
    return str(name or "").strip().lstrip("@").lower()


def _comments(df_comm: pd.DataFrame) -> list[tuple[str, str, str]]:
    """(автор, текст, shortcode) для кожного коментаря з автором."""
    if df_comm is None or df_comm.empty:
        return []
    sc = df_comm["shortcode"].astype(str) if "shortcode" in df_comm else [""] * len(df_comm)
    return [(_user(a), str(t or ""), str(s)) for a, t, s in zip(df_comm["author"], df_comm["comment_text"], sc)
            if _user(a)]


# ---------------------------------------------------------------- граф згадок
def build_mention_graph(df_comm: pd.DataFrame, owner: str = "") -> nx.DiGraph:
    """
    Орієнтований граф «автор коментаря -> відмічений акаунт». Вага ребра — кількість коментарів,
    у яких автор відмітив цей акаунт (кілька однакових @ в одному коментарі рахуються один раз).
    """
    G = nx.DiGraph()
    owner = _user(owner)
    for author, text, _ in _comments(df_comm):
        mentions = set(nlp_engine.extract_mentions(text)) - {author}
        if not mentions:
            continue
        G.add_node(author)
        G.nodes[author]["tagging_comments"] = G.nodes[author].get("tagging_comments", 0) + 1
        for m in mentions:
            if G.has_edge(author, m):
                G[author][m]["weight"] += 1
            else:
                G.add_edge(author, m, weight=1)
    for n in G:
        mentioned = int(G.in_degree(n, weight="weight"))
        tags = G.out_degree(n)
        G.nodes[n].update(
            label=f"@{n}", mentioned=mentioned,
            color=COLOR_OWNER if n == owner else (COLOR_TAGGER if tags else COLOR_MENTIONED),
            size=round(10 + 6 * math.sqrt(mentioned), 1),
            title=f"@{n}\nвідмічали: {mentioned} раз(и)\nвідмічає: {tags} акаунт(ів)",
        )
    return G


def mention_summary(G: nx.DiGraph, top: int = 10) -> dict:
    """Головні показники графа згадок: хабі, найактивніші, спільноти, взаємні відмітки."""
    if G.number_of_edges() == 0:
        return {"nodes": G.number_of_nodes(), "edges": 0, "tags": 0, "most_mentioned": [], "top_taggers": [],
                "communities": [], "mutual": []}
    most_mentioned = sorted(((n, int(G.in_degree(n, weight="weight"))) for n in G if G.in_degree(n)),
                            key=lambda x: (-x[1], x[0]))[:top]
    top_taggers = sorted(((n, G.out_degree(n), int(G.out_degree(n, weight="weight"))) for n in G if G.out_degree(n)),
                         key=lambda x: (-x[1], -x[2], x[0]))[:top]
    U = G.to_undirected()
    communities = [sorted(c, key=lambda n: (-G.degree(n, weight="weight"), n))
                   for c in nx.community.louvain_communities(U, weight="weight", seed=42) if len(c) >= 3]
    communities.sort(key=lambda c: (-len(c), c[0]))
    mutual = sorted((a, b) for a, b in G.edges if a < b and G.has_edge(b, a))
    return {"nodes": G.number_of_nodes(), "edges": G.number_of_edges(), "tags": int(G.size(weight="weight")),
            "most_mentioned": most_mentioned, "top_taggers": top_taggers, "communities": communities,
            "mutual": mutual}


def suspicious_accounts(df_comm: pd.DataFrame, G: nx.DiGraph | None = None, owner: str = "",
                        min_distinct_tags: int = 10, min_copy_accounts: int = 3, top: int = 10) -> dict:
    """
    Ознаки накруток і бот-мереж (власник профілю, який відповідає на коментарі, сюди не потрапляє):
      tag_farms   — акаунти, що відмічають дуже багато різних людей (типово для розіграшів і спаму);
      copy_paste  — однаковий довгий текст від кількох різних акаунтів;
      digit_names — нікнейми з 5+ цифрами підряд серед коментаторів.
    """
    owner = _user(owner)
    G = G if G is not None else build_mention_graph(df_comm)
    tag_farms = sorted(((n, G.out_degree(n), int(G.out_degree(n, weight="weight"))) for n in G
                        if n != owner and G.out_degree(n) >= min_distinct_tags), key=lambda x: (-x[1], x[0]))[:top]
    by_text: dict[str, set] = defaultdict(set)
    authors = set()
    for author, text, _ in _comments(df_comm):
        if author == owner:
            continue
        authors.add(author)
        key = re.sub(r"\s+", " ", text.strip().lower())
        if len(key) >= MIN_COPY_TEXT_LEN:
            by_text[key].add(author)
    copy_paste = sorted(((t, sorted(a)) for t, a in by_text.items() if len(a) >= min_copy_accounts),
                        key=lambda x: (-len(x[1]), x[0]))[:top]
    digit_names = sorted(a for a in authors if re.search(r"\d{5,}", a))
    return {"tag_farms": tag_farms, "copy_paste": copy_paste, "digit_names": digit_names}


# ---------------------------------------------------------------- мапа «пости -> ключові леми»
def post_documents(df_posts: pd.DataFrame, df_comm: pd.DataFrame, max_posts: int | None = None) -> dict[str, list[str]]:
    """
    Леми кожного поста: його опис + коментарі під ним. max_posts — лише стільки найновіших постів
    (для великих профілів: лематизація всього займає десятки секунд, а на мапі видно лише найновіші).
    """
    docs: dict[str, list[str]] = defaultdict(list)
    keep = None
    if df_posts is not None and not df_posts.empty:
        df = df_posts
        if max_posts and len(df) > max_posts:
            d = pd.to_datetime(df["post_date"], errors="coerce") if "post_date" in df else None
            df = df.assign(_d=d).sort_values("_d", ascending=False, na_position="last").head(max_posts) \
                if d is not None else df.head(max_posts)
            keep = set(df["shortcode"].astype(str))
        for sc, cap in zip(df["shortcode"].astype(str), df["post_caption"]):
            docs[sc] += nlp_engine.lemmatize_text(str(cap or ""))
    for _, text, sc in _comments(df_comm):
        if sc and (keep is None or sc in keep):
            docs[sc] += nlp_engine.lemmatize_text(text)
    return {sc: toks for sc, toks in docs.items() if toks}


def key_lemmas_by_post(docs: dict[str, list[str]], top_k: int = 6) -> dict[str, list[tuple[str, float]]]:
    """
    Ключові леми поста за TF-IDF: часті в цьому пості, але рідкісні в інших,
    тож загальні слова на кшталт «дякувати» не забивають усю мапу.
    """
    n_docs = len(docs)
    doc_freq: Counter = Counter()
    for toks in docs.values():
        doc_freq.update(set(toks))
    result = {}
    for sc, toks in docs.items():
        tf = Counter(toks)
        scores = {w: c * (math.log((1 + n_docs) / (1 + doc_freq[w])) + 1) for w, c in tf.items()}
        result[sc] = sorted(scores.items(), key=lambda x: (-x[1], x[0]))[:top_k]
    return result


def build_keyword_graph(df_posts: pd.DataFrame, key_lemmas: dict[str, list[tuple[str, float]]],
                        max_posts: int = 40) -> nx.Graph:
    """Двочастковий граф: вузли-пости (найновіші max_posts) і вузли-леми; ребро = лема ключова для поста."""
    G = nx.Graph()
    info = {}
    order = list(key_lemmas)
    if df_posts is not None and not df_posts.empty:
        df = df_posts.copy()
        df["_d"] = pd.to_datetime(df["post_date"], errors="coerce") if "post_date" in df else pd.NaT
        df = df.sort_values("_d", ascending=False, na_position="last")
        order = [sc for sc in df["shortcode"].astype(str) if sc in key_lemmas] or order
        info = {str(r["shortcode"]): r for r in df.to_dict("records")}
    for sc in order[:max_posts]:
        r = info.get(sc, {})
        date = "" if pd.isna(r.get("_d", pd.NaT)) else r["_d"].strftime("%d.%m.%Y")
        caption = re.sub(r"\s+", " ", str(r.get("post_caption") or "")).strip()
        node = f"post:{sc}"
        G.add_node(node, label=date or sc, color=COLOR_POST, shape="box", size=18,
                   title=f"{sc} {date}\n{caption[:160]}")
        for lemma, score in key_lemmas[sc]:
            ln = f"lemma:{lemma}"
            if ln not in G:
                G.add_node(ln, label=lemma, color=COLOR_LEMMA, posts=0)
            G.nodes[ln]["posts"] += 1
            G.add_edge(node, ln, weight=round(score, 2))
    for n, d in G.nodes(data=True):
        if n.startswith("lemma:"):
            d["size"] = 10 + 5 * d["posts"]
            d["title"] = f"{d['label']}\nключова для {d['posts']} пост(ів)"
    return G


# ---------------------------------------------------------------- досьє та перетин аудиторії
def user_dossier(username: str, df_posts: pd.DataFrame, df_comm: pd.DataFrame, top: int = 10) -> dict | None:
    """Що відомо про користувача в цьому профілі: активність, згадки, лексика, ознаки бота."""
    u = _user(username)
    comments = _comments(df_comm)
    mine = [(t, sc) for a, t, sc in comments if a == u]
    mentioned_by = Counter(a for a, t, _ in comments if a != u and u in nlp_engine.extract_mentions(t))
    if not mine and not mentioned_by:
        return None
    per_author = Counter(a for a, _, _ in comments)
    rank = sorted(per_author.values(), reverse=True).index(per_author[u]) + 1 if u in per_author else None

    dates, captions = {}, {}
    if df_posts is not None and not df_posts.empty:
        d = pd.to_datetime(df_posts["post_date"], errors="coerce") if "post_date" in df_posts else None
        for i, sc in enumerate(df_posts["shortcode"].astype(str)):
            dates[sc] = None if d is None or pd.isna(d.iloc[i]) else d.iloc[i]
            captions[sc] = re.sub(r"\s+", " ", str(df_posts["post_caption"].iloc[i] or "")).strip()
    per_post = Counter(sc for _, sc in mine)
    posts = [{"shortcode": sc, "comments": n, "date": dates.get(sc), "caption": captions.get(sc, "")}
             for sc, n in per_post.items()]
    # найновіші спершу; .value (наносекунди) порівнюється однаково для дат із часовим поясом і без
    posts.sort(key=lambda p: (p["date"] is not None, p["date"].value if p["date"] is not None else 0), reverse=True)

    texts = [t for t, _ in mine]
    by_text: dict[str, set] = defaultdict(set)
    for a, t, _ in comments:
        by_text[re.sub(r"\s+", " ", t.strip().lower())].add(a)
    copied = sum(1 for t in texts if len(t.strip()) >= MIN_COPY_TEXT_LEN
                 and len(by_text[re.sub(r"\s+", " ", t.strip().lower())]) >= 3)
    total_posts = len(dates) or len({sc for _, _, sc in comments})
    return {
        "username": u, "comments": len(mine), "posts": posts, "posts_total": total_posts,
        "rank": rank, "commenters": len(per_author),
        "mentions_made": Counter(m for t in texts for m in set(nlp_engine.extract_mentions(t)) if m != u).most_common(top),
        "mentioned_by": mentioned_by.most_common(top),
        "lemmas": nlp_engine.get_word_frequencies(texts, top_n=top) if texts else [],
        "samples": sorted(set(texts), key=len, reverse=True)[:5],
        "flags": [f for f, ok in (("5+ цифр поспіль у нікнеймі", bool(re.search(r"\d{5,}", u))),
                                  (f"{copied} коментар(ів) слово в слово як у 3+ інших акаунтів", copied > 0)) if ok],
    }


def audience_overlap(df_comm: pd.DataFrame, df_posts: pd.DataFrame | None = None, owner: str = "",
                     top: int = 15, min_shared: int = 2) -> pd.DataFrame:
    """
    Пари постів зі спільними коментаторами: скільки людей прокоментували обидва пости
    та індекс Жаккара (частка спільних від усіх, хто коментував хоч один із двох).
    Відповіді власника профілю не рахуються — це не аудиторія.
    """
    owner = _user(owner)
    audiences: dict[str, set] = defaultdict(set)
    by_author: dict[str, set] = defaultdict(set)
    for author, _, sc in _comments(df_comm):
        if sc and author != owner:
            audiences[sc].add(author)
            by_author[author].add(sc)
    # рахуємо лише пари постів, що справді мають спільного коментатора (а не всі N² пар)
    shared_counts: Counter = Counter()
    for posts in by_author.values():
        if len(posts) > 1:
            shared_counts.update(combinations(sorted(posts), 2))
    dates = {}
    if df_posts is not None and not df_posts.empty and "post_date" in df_posts:
        d = pd.to_datetime(df_posts["post_date"], errors="coerce")
        dates = {sc: ("" if pd.isna(v) else v.strftime("%d.%m.%Y")) for sc, v in zip(df_posts["shortcode"].astype(str), d)}
    rows = []
    for (a, b), shared in shared_counts.items():
        if shared >= min_shared:
            union = len(audiences[a]) + len(audiences[b]) - shared
            rows.append({"post_a": a, "date_a": dates.get(a, ""), "post_b": b, "date_b": dates.get(b, ""),
                         "commenters_a": len(audiences[a]), "commenters_b": len(audiences[b]),
                         "shared": shared, "jaccard_%": round(100 * shared / union, 1)})
    cols = ["post_a", "date_a", "post_b", "date_b", "commenters_a", "commenters_b", "shared", "jaccard_%"]
    df = pd.DataFrame(rows, columns=cols)
    return df.sort_values(["shared", "jaccard_%", "post_a", "post_b"], ascending=[False, False, True, True]).head(
        top).reset_index(drop=True)


def loyal_commenters(df_comm: pd.DataFrame, owner: str = "", top: int = 15) -> pd.DataFrame:
    """Хто коментує під найбільшою кількістю різних постів (ядро аудиторії, без власника профілю)."""
    owner = _user(owner)
    posts, total = defaultdict(set), Counter()
    for author, _, sc in _comments(df_comm):
        if author == owner:
            continue
        posts[author].add(sc)
        total[author] += 1
    rows = [{"author": f"@{a}", "posts": len(p), "comments": total[a]} for a, p in posts.items()]
    df = pd.DataFrame(rows, columns=["author", "posts", "comments"])
    return df.sort_values(["posts", "comments", "author"], ascending=[False, False, True]).head(top).reset_index(drop=True)


# ---------------------------------------------------------------- інтерактивний HTML (PyVis)
def save_graph_html(G: nx.Graph, path: str, title: str = "", max_nodes: int = 300) -> tuple[str, int]:
    """
    Зберігає граф як інтерактивну сторінку (vis.js вбудовано, працює без інтернету).
    Якщо вузлів забагато, лишає max_nodes найзв'язаніших. Повертає (шлях, скільки вузлів показано).
    """
    from pyvis.network import Network

    H = G
    if G.number_of_nodes() > max_nodes:
        keep = sorted(G.nodes, key=lambda n: (-G.degree(n, weight="weight"), str(n)))[:max_nodes]
        H = G.subgraph(keep).copy()
    net = Network(height="92vh", width="100%", directed=H.is_directed(), bgcolor="#201c25",
                  font_color="#d5d3d6", cdn_resources="in_line")
    for n, d in H.nodes(data=True):
        net.add_node(str(n), label=d.get("label", str(n)), title=d.get("title", str(n)), color=d.get("color"),
                     size=d.get("size", 12), shape=d.get("shape", "dot"))
    for a, b, d in H.edges(data=True):
        w = d.get("weight", 1)
        net.add_edge(str(a), str(b), value=w, title=str(w), color="#5d5566")
    net.barnes_hut(gravity=-6000, spring_length=140)
    page = net.generate_html(notebook=False)
    if title:  # заголовок сторінки та підпис над графом
        safe = html.escape(title)
        page = page.replace("<head>", f"<head>\n<title>{safe}</title>", 1).replace(
            "<body>", f'<body style="margin:0;background:#201c25;font-family:sans-serif">\n'
                      f'<div style="color:#d5d3d6;padding:10px 14px;font-size:15px">{safe}</div>', 1)
    with open(path, "w", encoding="utf-8") as f:  # pyvis.write_html пише в кодуванні Windows і падає на кирилиці
        f.write(page)
    return path, H.number_of_nodes()
