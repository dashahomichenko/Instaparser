import os
import re
import pandas as pd
from sqlalchemy import create_engine, text

# За замовчуванням підключення до контейнера PostgreSQL (порт 5433)
DEFAULT_DB_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@localhost:5433/instagram_nlp"
)


_ENGINES: dict = {}
_INITIALIZED: set = set()


def get_engine(db_url: str = DEFAULT_DB_URL, timeout: int = 2):
    """Повертає закешований engine (один на URL), щоб не створювати пул на кожен виклик."""
    engine = _ENGINES.get(db_url)
    if engine is None:
        engine = create_engine(
            db_url,
            connect_args={"connect_timeout": timeout},
            pool_pre_ping=True
        )
        _ENGINES[db_url] = engine
    return engine


def is_postgres_available(db_url: str = DEFAULT_DB_URL) -> bool:
    """Перевіряє, чи активна база даних PostgreSQL."""
    try:
        with get_engine(db_url).connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# Таблиці на платформу: Instagram зберігається як і раніше (profiles/posts/comments),
# Threads — в окремих таблицях тієї ж структури, щоб однакові нікнейми не перезаписували одне одного
PLATFORM_PREFIX = {"instagram": "", "threads": "threads_"}


def _tables(platform: str) -> dict:
    if platform not in PLATFORM_PREFIX:
        raise ValueError(f"Невідома платформа: {platform}")
    pre = PLATFORM_PREFIX[platform]
    return {"profiles": f"{pre}profiles", "posts": f"{pre}posts", "comments": f"{pre}comments",
            "uniq": f"{pre}comments_unique_idx"}


def _profile_url(platform: str, username: str) -> str:
    if platform == "threads":
        return f"https://www.threads.com/@{username}"
    return f"https://www.instagram.com/{username}/"


def _post_url(platform: str, shortcode: str, username: str = "") -> str:
    if platform == "threads":
        return f"https://www.threads.com/@{username}/post/{shortcode}" if username else f"https://www.threads.com/post/{shortcode}"
    return f"https://www.instagram.com/p/{shortcode}/"


def _ddl(platform: str) -> str:
    t = _tables(platform)
    return f"""
    CREATE TABLE IF NOT EXISTS {t['profiles']} (
        username VARCHAR(150) PRIMARY KEY,
        full_name TEXT,
        bio TEXT,
        followers INT DEFAULT 0,
        posts_count INT DEFAULT 0,
        profile_url TEXT
    );

    ALTER TABLE {t['profiles']} ADD COLUMN IF NOT EXISTS posts_count INT DEFAULT 0;

    CREATE TABLE IF NOT EXISTS {t['posts']} (
        shortcode VARCHAR(100) PRIMARY KEY,
        username VARCHAR(150) REFERENCES {t['profiles']}(username) ON DELETE CASCADE,
        post_caption TEXT,
        likes INT DEFAULT 0,
        comments_count INT DEFAULT 0,
        post_url TEXT,
        post_date TIMESTAMP
    );

    ALTER TABLE {t['posts']} ADD COLUMN IF NOT EXISTS post_date TIMESTAMP;

    CREATE TABLE IF NOT EXISTS {t['comments']} (
        id SERIAL PRIMARY KEY,
        shortcode VARCHAR(100) REFERENCES {t['posts']}(shortcode) ON DELETE CASCADE,
        author VARCHAR(150),
        comment_text TEXT,
        CONSTRAINT {t['uniq']} UNIQUE (shortcode, author, comment_text)
    )
    """


def init_db(db_url: str = DEFAULT_DB_URL):
    """Створює необхідні таблиці (Instagram і Threads) з нормалізованою структурою та зовнішніми ключами."""
    if db_url in _INITIALIZED:
        return True
    if not is_postgres_available(db_url):
        return False

    try:
        engine = get_engine(db_url)
        with engine.begin() as conn:
            for platform in PLATFORM_PREFIX:
                for statement in _ddl(platform).strip().split(";"):
                    stmt = statement.strip()
                    if stmt:
                        conn.execute(text(stmt))
        _INITIALIZED.add(db_url)
        return True
    except Exception as e:
        print(f"Помилка ініціалізації БД: {e}")
        return False


def _safe_int(val, default: int = 0) -> int:
    """Безпечно конвертує число (включно з NaN/None/порожнім рядком) у int."""
    if val is None:
        return default
    try:
        if pd.isna(val):
            return default
    except Exception:
        pass
    s = str(val).strip()
    if not s:
        return default
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return default


def save_to_postgres(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame,
                     db_url: str = DEFAULT_DB_URL, platform: str = "instagram"):
    """
    Нормалізоване збереження даних у PostgreSQL з обробкою конфліктів (UPSERT).
    Використовує пакетні запити (executemany). Повертає (ok, повідомлення).
    """
    if not init_db(db_url):
        return False, "PostgreSQL не доступний (робота продовжується в пам'яті)."

    t = _tables(platform)

    prof_rows, post_rows, stub_profiles, comm_rows, stub_posts = [], [], {}, [], {}

    if df_prof is not None and not df_prof.empty:
        for row in df_prof.to_dict("records"):
            u = str(row.get("username", "")).strip()
            if not u:
                continue
            prof_rows.append({
                "u": u,
                "fn": str(row.get("full_name", "") or ""),
                "bio": str(row.get("bio", "") or ""),
                "fol": _safe_int(row.get("followers")),
                "pc": _safe_int(row.get("posts_count")),
                "url": str(row.get("profile_url", "") or _profile_url(platform, u)),
            })

    if df_posts is not None and not df_posts.empty:
        for row in df_posts.to_dict("records"):
            sc = str(row.get("shortcode", "")).strip()
            u = str(row.get("username", "")).strip()
            if not sc:
                continue
            if u:
                stub_profiles[u] = {"u": u, "url": _profile_url(platform, u)}
            pd_raw = row.get("post_date")
            pd_val = None
            if pd_raw is not None and not pd.isna(pd_raw) and str(pd_raw).strip() not in ("", "None", "NaT"):
                pd_val = pd_raw.to_pydatetime() if hasattr(pd_raw, "to_pydatetime") else pd_raw
            post_rows.append({
                "sc": sc, "u": u or None,
                "cap": str(row.get("post_caption", "") or ""),
                "likes": _safe_int(row.get("likes")),
                "cc": _safe_int(row.get("comments_count")),
                "url": str(row.get("post_url", "") or _post_url(platform, sc, u)),
                "pd": pd_val,
            })

    if df_comm is not None and not df_comm.empty:
        for row in df_comm.to_dict("records"):
            sc = str(row.get("shortcode", "")).strip()
            author = str(row.get("author", "")).strip() or "anonymous"
            txt = str(row.get("comment_text", "")).strip()
            if not sc or not txt:
                continue
            stub_posts[sc] = {"sc": sc, "url": _post_url(platform, sc)}
            comm_rows.append({"sc": sc, "author": author, "txt": txt})

    try:
        with get_engine(db_url).begin() as conn:
            if prof_rows:
                conn.execute(text(f"""
                    INSERT INTO {t['profiles']} (username, full_name, bio, followers, posts_count, profile_url)
                    VALUES (:u, :fn, :bio, :fol, :pc, :url)
                    ON CONFLICT (username) DO UPDATE SET
                        full_name = EXCLUDED.full_name,
                        bio = EXCLUDED.bio,
                        followers = EXCLUDED.followers,
                        posts_count = EXCLUDED.posts_count,
                        profile_url = EXCLUDED.profile_url
                """), prof_rows)

            if stub_profiles:
                conn.execute(text(f"""
                    INSERT INTO {t['profiles']} (username, profile_url) VALUES (:u, :url)
                    ON CONFLICT (username) DO NOTHING
                """), list(stub_profiles.values()))

            if post_rows:
                conn.execute(text(f"""
                    INSERT INTO {t['posts']} (shortcode, username, post_caption, likes, comments_count, post_url, post_date)
                    VALUES (:sc, :u, :cap, :likes, :cc, :url, :pd)
                    ON CONFLICT (shortcode) DO UPDATE SET
                        username = COALESCE(EXCLUDED.username, {t['posts']}.username),
                        post_caption = EXCLUDED.post_caption,
                        likes = EXCLUDED.likes,
                        comments_count = EXCLUDED.comments_count,
                        post_url = EXCLUDED.post_url,
                        post_date = COALESCE(EXCLUDED.post_date, {t['posts']}.post_date)
                """), post_rows)

            if comm_rows:
                conn.execute(text(f"""
                    INSERT INTO {t['posts']} (shortcode, post_url) VALUES (:sc, :url)
                    ON CONFLICT (shortcode) DO NOTHING
                """), list(stub_posts.values()))
                conn.execute(text(f"""
                    INSERT INTO {t['comments']} (shortcode, author, comment_text)
                    VALUES (:sc, :author, :txt)
                    ON CONFLICT (shortcode, author, comment_text) DO NOTHING
                """), comm_rows)

        return True, "Дані успішно збережено в PostgreSQL (порт 5433)!"
    except Exception as e:
        return False, f"Помилка запису в PostgreSQL: {e}"


def fetch_profile_from_db(username: str, db_url: str = DEFAULT_DB_URL, platform: str = "instagram"):
    """
    Завантажує повні дані конкретного профілю з PostgreSQL.
    Якщо знайдено — повертає (df_prof, df_posts, df_comm), інакше повертає порожні таблиці.
    """
    if not is_postgres_available(db_url):
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    init_db(db_url)  # створює таблиці, яких ще немає (наприклад, для Threads у вже наявній базі)

    t = _tables(platform)
    clean_u = username.strip().lstrip("@").lower()
    try:
        engine = get_engine(db_url)
        with engine.connect() as conn:
            # Читаємо профіль
            df_prof = pd.read_sql(
                text(f"SELECT * FROM {t['profiles']} WHERE LOWER(username) = :u"),
                conn,
                params={"u": clean_u}
            )
            if df_prof.empty:
                return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

            # Читаємо пости, сортуючи від найновіших до найстаріших
            df_posts = pd.read_sql(
                text(f"SELECT * FROM {t['posts']} WHERE LOWER(username) = :u ORDER BY post_date DESC NULLS LAST, shortcode DESC"),
                conn,
                params={"u": clean_u}
            )

            # Читаємо коментарі
            shortcodes = [str(x) for x in df_posts["shortcode"].dropna().unique()]
            if shortcodes:
                df_comm = pd.read_sql(
                    text(f"SELECT id, shortcode, author, comment_text FROM {t['comments']} WHERE shortcode = ANY(:scs)"),
                    conn,
                    params={"scs": shortcodes}
                )
            else:
                df_comm = pd.DataFrame()

            return df_prof, df_posts, df_comm
    except Exception as e:
        print(f"Помилка читання з БД: {e}")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()


def load_all_from_postgres(platform: str = "instagram", db_url: str = DEFAULT_DB_URL):
    """Завантажує всі наявні дані з БД для instagram, threads або 'all'."""
    if not is_postgres_available(db_url):
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    init_db(db_url)

    platforms = list(PLATFORM_PREFIX.keys()) if platform == "all" else [platform]
    profs, posts, comms = [], [], []
    try:
        engine = get_engine(db_url)
        with engine.connect() as conn:
            for plat in platforms:
                t = _tables(plat)
                df_p = pd.read_sql(f"SELECT * FROM {t['profiles']} ORDER BY username", conn)
                df_ps = pd.read_sql(f"SELECT * FROM {t['posts']} ORDER BY post_date DESC NULLS LAST, shortcode DESC", conn)
                df_c = pd.read_sql(f"SELECT id, shortcode, author, comment_text FROM {t['comments']} ORDER BY id", conn)
                if not df_p.empty:
                    df_p["platform"] = plat
                if not df_ps.empty:
                    df_ps["platform"] = plat
                if not df_c.empty:
                    df_c["platform"] = plat
                profs.append(df_p)
                posts.append(df_ps)
                comms.append(df_c)
        return (
            pd.concat(profs, ignore_index=True) if profs else pd.DataFrame(),
            pd.concat(posts, ignore_index=True) if posts else pd.DataFrame(),
            pd.concat(comms, ignore_index=True) if comms else pd.DataFrame(),
        )
    except Exception as e:
        print(f"Помилка читання всієї БД: {e}")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()


def get_db_stats(db_url: str = DEFAULT_DB_URL):
    """Повертає сумарну та поплатформну статистику по базі даних."""
    empty_plat = {"profiles": 0, "posts": 0, "comments": 0}
    if not is_postgres_available(db_url):
        return {"connected": False, "profiles": 0, "posts": 0, "comments": 0,
                "instagram": dict(empty_plat), "threads": dict(empty_plat)}
    init_db(db_url)
    try:
        engine = get_engine(db_url)
        out = {"connected": True, "profiles": 0, "posts": 0, "comments": 0}
        with engine.connect() as conn:
            for plat in PLATFORM_PREFIX:
                t = _tables(plat)
                p_cnt = int(conn.execute(text(f"SELECT COUNT(*) FROM {t['profiles']}")).scalar() or 0)
                post_cnt = int(conn.execute(text(f"SELECT COUNT(*) FROM {t['posts']}")).scalar() or 0)
                c_cnt = int(conn.execute(text(f"SELECT COUNT(*) FROM {t['comments']}")).scalar() or 0)
                out[plat] = {"profiles": p_cnt, "posts": post_cnt, "comments": c_cnt}
                out["profiles"] += p_cnt
                out["posts"] += post_cnt
                out["comments"] += c_cnt
        return out
    except Exception:
        return {"connected": False, "profiles": 0, "posts": 0, "comments": 0,
                "instagram": dict(empty_plat), "threads": dict(empty_plat)}


def get_db_size(db_url: str = DEFAULT_DB_URL) -> int | None:
    """Розмір бази на диску в байтах (None, якщо PostgreSQL недоступна)."""
    if not is_postgres_available(db_url):
        return None
    try:
        with get_engine(db_url).connect() as conn:
            return int(conn.execute(text("SELECT pg_database_size(current_database())")).scalar() or 0)
    except Exception:
        return None


def list_profiles(platform: str = "all", search: str = "", db_url: str = DEFAULT_DB_URL) -> list[dict]:
    """Повертає перелік збережених профілів із кількістю зібраних постів і коментарів."""
    if not is_postgres_available(db_url):
        return []
    init_db(db_url)

    platforms = list(PLATFORM_PREFIX.keys()) if platform == "all" else [platform]
    q = (search or "").strip().lower()
    items: list[dict] = []
    try:
        engine = get_engine(db_url)
        with engine.connect() as conn:
            for plat in platforms:
                t = _tables(plat)
                sql = f"""
                    SELECT
                        pr.username,
                        pr.full_name,
                        pr.bio,
                        pr.followers,
                        pr.posts_count,
                        pr.profile_url,
                        COALESCE(ps.stored_posts, 0) AS stored_posts,
                        COALESCE(cm.stored_comments, 0) AS stored_comments,
                        ps.latest_post_date
                    FROM {t['profiles']} pr
                    LEFT JOIN (
                        SELECT username, COUNT(*) AS stored_posts, MAX(post_date) AS latest_post_date
                        FROM {t['posts']}
                        GROUP BY username
                    ) ps ON LOWER(ps.username) = LOWER(pr.username)
                    LEFT JOIN (
                        SELECT p.username, COUNT(c.id) AS stored_comments
                        FROM {t['comments']} c
                        JOIN {t['posts']} p ON p.shortcode = c.shortcode
                        GROUP BY p.username
                    ) cm ON LOWER(cm.username) = LOWER(pr.username)
                    ORDER BY pr.username
                """
                rows = conn.execute(text(sql)).mappings().all()
                for r in rows:
                    uname = str(r["username"] or "")
                    fname = str(r["full_name"] or "")
                    if q and q not in uname.lower() and q not in fname.lower():
                        continue
                    lp = r["latest_post_date"]
                    items.append({
                        "username": uname,
                        "platform": plat,
                        "full_name": fname,
                        "bio": str(r["bio"] or ""),
                        "followers": int(r["followers"] or 0),
                        "posts_count": int(r["posts_count"] or 0),
                        "stored_posts": int(r["stored_posts"] or 0),
                        "stored_comments": int(r["stored_comments"] or 0),
                        "latest_post_date": lp.isoformat() if hasattr(lp, "isoformat") else (str(lp) if lp else None),
                        "profile_url": str(r["profile_url"] or _profile_url(plat, uname)),
                    })
        return items
    except Exception as e:
        print(f"Помилка списку профілів БД: {e}")
        return []


def delete_profile(username: str, platform: str = "instagram", db_url: str = DEFAULT_DB_URL) -> tuple[bool, str]:
    """Видаляє профіль (та каскадно його пости й коментарі) з PostgreSQL."""
    if not is_postgres_available(db_url):
        return False, "PostgreSQL недоступний."
    init_db(db_url)
    t = _tables(platform)
    clean_u = (username or "").strip().lstrip("@").lower()
    if not clean_u:
        return False, "Порожній нікнейм."
    try:
        with get_engine(db_url).begin() as conn:
            res = conn.execute(
                text(f"DELETE FROM {t['profiles']} WHERE LOWER(username) = :u"),
                {"u": clean_u},
            )
            if res.rowcount:
                return True, f"Профіль @{clean_u} ({platform}) видалено з БД."
            return False, f"Профіль @{clean_u} ({platform}) не знайдено в БД."
    except Exception as e:
        return False, f"Помилка видалення з БД: {e}"


def check_profiles_in_db(accounts: list[tuple[str, str]], db_url: str = DEFAULT_DB_URL) -> dict[tuple[str, str], dict]:
    """Перевіряє список (platform, username) у БД без повторного скачування."""
    result: dict[tuple[str, str], dict] = {
        (plat, u.strip().lstrip("@").lower()): {"in_db": False, "stored_posts": 0, "stored_comments": 0}
        for plat, u in accounts if u
    }
    if not result or not is_postgres_available(db_url):
        return result
    stored = {(p["platform"], p["username"].lower()): p for p in list_profiles("all", db_url=db_url)}
    for key in list(result.keys()):
        if key in stored:
            p = stored[key]
            result[key] = {
                "in_db": True,
                "stored_posts": p["stored_posts"],
                "stored_comments": p["stored_comments"],
            }
    return result


def find_author_comments(author: str, db_url: str = DEFAULT_DB_URL) -> pd.DataFrame:
    """
    Усі коментарі автора в базі — в усіх зібраних профілях Instagram і Threads (для досьє).
    Колонки: platform, profile, shortcode, post_date, comment_text. Порожня таблиця, якщо БД офлайн.
    """
    cols = ["platform", "profile", "shortcode", "post_date", "comment_text"]
    if not is_postgres_available(db_url):
        return pd.DataFrame(columns=cols)
    init_db(db_url)
    clean_a = author.strip().lstrip("@").lower()
    frames = []
    try:
        with get_engine(db_url).connect() as conn:
            for plat in PLATFORM_PREFIX:
                t = _tables(plat)
                df = pd.read_sql(
                    text(f"SELECT p.username AS profile, c.shortcode, p.post_date, c.comment_text "
                         f"FROM {t['comments']} c JOIN {t['posts']} p ON p.shortcode = c.shortcode "
                         f"WHERE LOWER(c.author) = :a ORDER BY p.post_date DESC NULLS LAST"),
                    conn, params={"a": clean_a})
                if not df.empty:
                    df.insert(0, "platform", plat)
                    frames.append(df)
    except Exception as e:
        print(f"Помилка пошуку автора в БД: {e}")
        return pd.DataFrame(columns=cols)
    return pd.concat(frames, ignore_index=True)[cols] if frames else pd.DataFrame(columns=cols)


def fetch_captions(profiles: list[tuple[str, str]] | None = None, db_url: str = DEFAULT_DB_URL) -> list[str]:
    """Описи постів кількох профілів: profiles — список (платформа, нікнейм), None — усі профілі бази."""
    if not is_postgres_available(db_url):
        return []
    init_db(db_url)
    captions: list[str] = []
    with get_engine(db_url).connect() as conn:
        for plat in PLATFORM_PREFIX:
            sql = f"SELECT post_caption FROM {_tables(plat)['posts']}"
            params = {}
            if profiles is not None:
                users = [u.strip().lstrip("@").lower() for p, u in profiles if p == plat]
                if not users:
                    continue
                sql += " WHERE LOWER(username) = ANY(:users)"
                params["users"] = users
            captions += [c for c in conn.execute(text(sql), params).scalars() if c and c.strip()]
    return captions


def fetch_comments_for_search(profiles: list[tuple[str, str]] | None = None, db_url: str = DEFAULT_DB_URL) -> pd.DataFrame:
    """
    Коментарі для пошуку по кількох профілях: profiles — список (платформа, нікнейм), None — усі профілі бази.
    Колонки: platform, profile, id, shortcode, author, comment_text. Порожня таблиця, якщо БД офлайн.
    """
    cols = ["platform", "profile", "id", "shortcode", "author", "comment_text"]
    if not is_postgres_available(db_url):
        return pd.DataFrame(columns=cols)
    init_db(db_url)
    wanted: dict[str, list[str]] = {}
    for plat, user in profiles or []:
        wanted.setdefault(plat, []).append(user.strip().lstrip("@").lower())
    frames = []
    try:
        with get_engine(db_url).connect() as conn:
            for plat in PLATFORM_PREFIX:
                if profiles is not None and plat not in wanted:
                    continue
                t = _tables(plat)
                sql = (f"SELECT p.username AS profile, c.id, c.shortcode, c.author, c.comment_text "
                       f"FROM {t['comments']} c JOIN {t['posts']} p ON p.shortcode = c.shortcode")
                params = {}
                if profiles is not None:
                    sql += " WHERE LOWER(p.username) = ANY(:users)"
                    params["users"] = wanted[plat]
                df = pd.read_sql(text(sql + " ORDER BY c.id"), conn, params=params)
                if not df.empty:
                    df.insert(0, "platform", plat)
                    frames.append(df)
    except Exception as e:
        print(f"Помилка читання коментарів для пошуку: {e}")
        return pd.DataFrame(columns=cols)
    return pd.concat(frames, ignore_index=True)[cols] if frames else pd.DataFrame(columns=cols)
