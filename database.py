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


def init_db(db_url: str = DEFAULT_DB_URL):
    """Створює необхідні таблиці з нормалізованою структурою та зовнішніми ключами."""
    if db_url in _INITIALIZED:
        return True
    if not is_postgres_available(db_url):
        return False

    ddl = """
    CREATE TABLE IF NOT EXISTS profiles (
        username VARCHAR(150) PRIMARY KEY,
        full_name TEXT,
        bio TEXT,
        followers INT DEFAULT 0,
        posts_count INT DEFAULT 0,
        profile_url TEXT
    );

    -- Додати колонку posts_count, якщо таблиця вже існувала без неї
    ALTER TABLE profiles ADD COLUMN IF NOT EXISTS posts_count INT DEFAULT 0;

    CREATE TABLE IF NOT EXISTS posts (
        shortcode VARCHAR(100) PRIMARY KEY,
        username VARCHAR(150) REFERENCES profiles(username) ON DELETE CASCADE,
        post_caption TEXT,
        likes INT DEFAULT 0,
        comments_count INT DEFAULT 0,
        post_url TEXT,
        post_date TIMESTAMP
    );

    -- Додати колонку post_date для сортування за часом публікації
    ALTER TABLE posts ADD COLUMN IF NOT EXISTS post_date TIMESTAMP;

    CREATE TABLE IF NOT EXISTS comments (
        id SERIAL PRIMARY KEY,
        shortcode VARCHAR(100) REFERENCES posts(shortcode) ON DELETE CASCADE,
        author VARCHAR(150),
        comment_text TEXT,
        CONSTRAINT comments_unique_idx UNIQUE (shortcode, author, comment_text)
    );
    """
    try:
        engine = get_engine(db_url)
        with engine.begin() as conn:
            for statement in ddl.strip().split(";"):
                stmt = statement.strip()
                if stmt:
                    conn.execute(text(stmt))
        _INITIALIZED.add(db_url)
        return True
    except Exception as e:
        print(f"[Помилка ініціалізації БД]: {e}")
        return False


def save_to_postgres(df_prof: pd.DataFrame, df_posts: pd.DataFrame, df_comm: pd.DataFrame, db_url: str = DEFAULT_DB_URL):
    """
    Нормалізоване збереження даних у PostgreSQL з обробкою конфліктів (UPSERT).
    Використовує пакетні запити (executemany). Повертає (ok, повідомлення).
    """
    if not init_db(db_url):
        return False, "PostgreSQL не доступний (робота продовжується в пам'яті)."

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
                "fol": int(row.get("followers", 0) or 0),
                "pc": int(row.get("posts_count", 0) or 0),
                "url": str(row.get("profile_url", "") or f"https://www.instagram.com/{u}/"),
            })

    if df_posts is not None and not df_posts.empty:
        for row in df_posts.to_dict("records"):
            sc = str(row.get("shortcode", "")).strip()
            u = str(row.get("username", "")).strip()
            if not sc:
                continue
            if u:
                stub_profiles[u] = {"u": u, "url": f"https://www.instagram.com/{u}/"}
            pd_raw = row.get("post_date")
            pd_val = None
            if pd_raw is not None and not pd.isna(pd_raw) and str(pd_raw).strip() not in ("", "None", "NaT"):
                pd_val = pd_raw
            post_rows.append({
                "sc": sc, "u": u or None,
                "cap": str(row.get("post_caption", "") or ""),
                "likes": int(row.get("likes", 0) or 0),
                "cc": int(row.get("comments_count", 0) or 0),
                "url": str(row.get("post_url", "") or f"https://www.instagram.com/p/{sc}/"),
                "pd": pd_val,
            })

    if df_comm is not None and not df_comm.empty:
        for row in df_comm.to_dict("records"):
            sc = str(row.get("shortcode", "")).strip()
            author = str(row.get("author", "")).strip() or "anonymous"
            txt = str(row.get("comment_text", "")).strip()
            if not sc or not txt:
                continue
            stub_posts[sc] = {"sc": sc, "url": f"https://www.instagram.com/p/{sc}/"}
            comm_rows.append({"sc": sc, "author": author, "txt": txt})

    try:
        with get_engine(db_url).begin() as conn:
            if prof_rows:
                conn.execute(text("""
                    INSERT INTO profiles (username, full_name, bio, followers, posts_count, profile_url)
                    VALUES (:u, :fn, :bio, :fol, :pc, :url)
                    ON CONFLICT (username) DO UPDATE SET
                        full_name = EXCLUDED.full_name,
                        bio = EXCLUDED.bio,
                        followers = EXCLUDED.followers,
                        posts_count = EXCLUDED.posts_count,
                        profile_url = EXCLUDED.profile_url
                """), prof_rows)

            if stub_profiles:
                conn.execute(text("""
                    INSERT INTO profiles (username, profile_url) VALUES (:u, :url)
                    ON CONFLICT (username) DO NOTHING
                """), list(stub_profiles.values()))

            if post_rows:
                conn.execute(text("""
                    INSERT INTO posts (shortcode, username, post_caption, likes, comments_count, post_url, post_date)
                    VALUES (:sc, :u, :cap, :likes, :cc, :url, :pd)
                    ON CONFLICT (shortcode) DO UPDATE SET
                        username = COALESCE(EXCLUDED.username, posts.username),
                        post_caption = EXCLUDED.post_caption,
                        likes = EXCLUDED.likes,
                        comments_count = EXCLUDED.comments_count,
                        post_url = EXCLUDED.post_url,
                        post_date = COALESCE(EXCLUDED.post_date, posts.post_date)
                """), post_rows)

            if comm_rows:
                conn.execute(text("""
                    INSERT INTO posts (shortcode, post_url) VALUES (:sc, :url)
                    ON CONFLICT (shortcode) DO NOTHING
                """), list(stub_posts.values()))
                conn.execute(text("""
                    INSERT INTO comments (shortcode, author, comment_text)
                    VALUES (:sc, :author, :txt)
                    ON CONFLICT (shortcode, author, comment_text) DO NOTHING
                """), comm_rows)

        return True, "Дані успішно збережено в PostgreSQL (порт 5433)!"
    except Exception as e:
        return False, f"Помилка запису в PostgreSQL: {e}"


def fetch_profile_from_db(username: str, db_url: str = DEFAULT_DB_URL):
    """
    Завантажує повні дані конкретного профілю з PostgreSQL.
    Якщо знайдено — повертає (df_prof, df_posts, df_comm), інакше повертає порожні таблиці.
    """
    if not is_postgres_available(db_url):
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    clean_u = username.strip().lstrip("@").lower()
    try:
        engine = get_engine(db_url)
        with engine.connect() as conn:
            # Читаємо профіль
            df_prof = pd.read_sql(
                text("SELECT * FROM profiles WHERE LOWER(username) = :u"),
                conn,
                params={"u": clean_u}
            )
            if df_prof.empty:
                return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

            # Читаємо пости, сортуючи від найновіших до найстаріших
            df_posts = pd.read_sql(
                text("SELECT * FROM posts WHERE LOWER(username) = :u ORDER BY post_date DESC NULLS LAST, shortcode DESC"),
                conn,
                params={"u": clean_u}
            )

            # Читаємо коментарі
            shortcodes = [str(x) for x in df_posts["shortcode"].dropna().unique()]
            if shortcodes:
                df_comm = pd.read_sql(
                    text("SELECT id, shortcode, author, comment_text FROM comments WHERE shortcode = ANY(:scs)"),
                    conn,
                    params={"scs": shortcodes}
                )
            else:
                df_comm = pd.DataFrame()

            return df_prof, df_posts, df_comm
    except Exception as e:
        print(f"[Помилка читання з БД]: {e}")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()


def load_all_from_postgres(db_url: str = DEFAULT_DB_URL):
    """Завантажує всі наявні дані з БД (усі профілі, пости та коментарі)."""
    if not is_postgres_available(db_url):
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    try:
        engine = get_engine(db_url)
        with engine.connect() as conn:
            df_prof = pd.read_sql("SELECT * FROM profiles ORDER BY username", conn)
            df_posts = pd.read_sql("SELECT * FROM posts ORDER BY post_date DESC NULLS LAST, shortcode DESC", conn)
            df_comm = pd.read_sql("SELECT id, shortcode, author, comment_text FROM comments ORDER BY id", conn)
            return df_prof, df_posts, df_comm
    except Exception as e:
        print(f"[Помилка читання всієї БД]: {e}")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()


def get_db_stats(db_url: str = DEFAULT_DB_URL):
    """Повертає статистику по базі даних."""
    if not is_postgres_available(db_url):
        return {"connected": False, "profiles": 0, "posts": 0, "comments": 0}
    try:
        engine = get_engine(db_url)
        with engine.connect() as conn:
            p_cnt = conn.execute(text("SELECT COUNT(*) FROM profiles")).scalar() or 0
            post_cnt = conn.execute(text("SELECT COUNT(*) FROM posts")).scalar() or 0
            c_cnt = conn.execute(text("SELECT COUNT(*) FROM comments")).scalar() or 0
        return {"connected": True, "profiles": p_cnt, "posts": post_cnt, "comments": c_cnt}
    except Exception:
        return {"connected": False, "profiles": 0, "posts": 0, "comments": 0}
