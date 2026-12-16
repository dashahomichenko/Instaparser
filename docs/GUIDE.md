# Instaparser: a guide to the code

This guide walks through the whole project: what each folder and file holds, how the parts talk to
each other, and the rules and formulas behind every analysis. It follows the same order as the
course work, so each chapter there has a matching part of the code here.

Links like [core/nlp_engine.py:408](../core/nlp_engine.py#L408) open the exact line.
For building the .exe, see [BUILD.md](BUILD.md) (on the `main` and `app` branches).

---

## 1. What the app does, in one paragraph

Instaparser collects public posts and comments from **Instagram** and **Threads**, saves them in a
**PostgreSQL** database, and analyses the text: top words in their base form, word pairs, @mentions,
languages, a word cloud, BM25 search with typo correction, a mention graph with friend groups,
suspicious accounts, loyal commenters, post topics, a profile of any commenter, and fair giveaways.
Everything can be exported to Excel, CSV, Word or PDF. It is written only in Python and comes in two
versions over the same code: a **desktop app** (NiceGUI, shown in its own window through pywebview)
and a **console version** with a numbered menu.

```powershell
py -3.12 app.py
```
opens the desktop window.

```powershell
py -3.12 console.py
```
starts the console version.

**Branches.** The repository https://github.com/dashahomichenko/Instaparser has three:

| Branch | What's in it | Tests |
|---|---|---|
| `main` (default) | both versions: `app.py` + `gui/` and `console.py` | 126 |
| `app` | only the desktop app | 119 |
| `terminal` | only the console version | 76 |

All three have the same `core/`. New work goes to `main`; `git merge main` brings it into `app` and
`terminal`, and each keeps the other version removed.

---

## 2. Folder map

```
Instaparser/
├── app.py                 starts the desktop app
├── console.py             the console version: a numbered menu over the same core/
├── requirements.txt       every library both versions need
├── README.md              short description and how to run
├── sample_comments.csv    example file for "Import comments" (not in git)
│
├── core/                  THE LOGIC: collecting, database, text analysis. No interface code.
│   ├── paths.py           where the app keeps its files (project folder, or next to the .exe)
│   ├── scraper.py         Instagram collection + Excel/Word/PDF export + made-up sample data
│   ├── threads_parser.py  Threads collection through a real Edge/Chrome window (Playwright)
│   ├── database.py        PostgreSQL: tables, saving (UPSERT), reading, deleting
│   ├── db_launcher.py     one-click database: start Docker, or the portable copy
│   ├── db_portable.py     downloads and runs a small PostgreSQL without Docker
│   ├── nlp_engine.py      text cleaning, lemmas, stop words, word pairs, word cloud, BM25, typos
│   ├── corpus_search.py   BM25 over many profiles, with lemmas cached on disk
│   ├── osint.py           mention graph, friend groups, bot signs, TF-IDF topics, Jaccard, dossier
│   └── giveaway.py        giveaway rules, 6 bot checks, seeded fair draw, Excel tables
│
├── gui/                   THE INTERFACE: one file per screen + shared parts
│   ├── app.py             registers all pages and calls ui.run()
│   ├── service.py         the "middle man" between screens and core/ (background jobs, state, caching)
│   ├── analytics.py       small pure helpers for screens (languages, months, URL parsing, cookies)
│   ├── layout.py          shared look: sidebar, colours, buttons, badges, dialogs, job watcher
│   ├── signin.py          /signin      Instagram + Threads sign-in
│   ├── home.py            /            dashboard, 4 steps, giveaway, live log
│   ├── profiles.py        /profiles    list of saved profiles + side panel
│   ├── profile_detail.py  /profile/... one profile: posts, comments, bio, export, import
│   ├── batch.py           /batch       queue of many accounts
│   ├── analysis.py        /analysis    top words, pairs, mentions, languages, word cloud
│   ├── search.py          /search      BM25 search
│   ├── mentions.py        /mentions    interactive mention graph
│   ├── audience.py        /audience    suspicious, loyal, post topics, dossier
│   ├── database_page.py   /database    database status and table sizes
│   └── settings.py        /settings    accounts and default limits
│
├── tests/                 126 automatic checks (py -3.12 -m unittest)
└── docs/                  this guide and the build guide
```

**Folders the app creates while it runs.** None of them are in git (see `.gitignore`), because they
hold private or large data:

| Folder / file | What is inside | Why it is not in git |
|---|---|---|
| `instagram_session.json` | your Instagram sign-in cookies | private: anyone with it is signed in as you |
| `threads_browser_profile/` | the browser profile with your Threads sign-in | private, same reason |
| `gui_state.json` | app settings, queue, recent tasks, last runs | personal state |
| `batch_progress.json` | which batch accounts are already done | personal state |
| `exports/` | saved reports | large, generated |
| `media/` | downloaded avatars and post photos | large, other people's photos |
| `search_cache/` | lemmas of every comment, one file per profile | large, can be rebuilt |
| `postgres_local/` | the portable PostgreSQL and its data | large, your database |

All of these paths come from one place, [core/paths.py](../core/paths.py). Run from source, that is
the project folder. In the .exe it is the folder of the .exe (see BUILD.md for why).

---

## 3. Architecture

The course work calls it a four-level architecture (section 3.1). In the code it looks like this:

```
 LEVEL 1  PRESENTATION      gui/*.py pages            what you see and click
                │  calls only ▼
 LEVEL 2  SERVICE           gui/service.py            background jobs, state, caching, page-ready data
                │  calls ▼
 LEVEL 3  LOGIC             core/*.py                 collecting, text analysis, search, OSINT, giveaway
                │  reads/writes ▼
 LEVEL 4  DATA              PostgreSQL 16, search_cache/, exports/, media/
```

The console version, [console.py](../console.py), is a second level 1. It asks its questions with
`input()` and calls `core/` directly, because a console needs no background jobs or page state.
Both versions share levels 3 and 4, so a fix in `core/` reaches both.

### The rules the code follows

1. **Pages never touch `core/` directly.** Every page imports `gui/service.py` (and the small helper
   `gui/analytics.py`). Only those two import from `core/`. You can check this yourself:
   `Select-String -Path gui\*.py -Pattern "from core"` finds only `service.py` and `analytics.py`.
2. **`core/` knows nothing about the interface.** No NiceGUI there. That is why `core/` can be tested
   with plain `unittest`, and why the console version uses the same core.
3. **Slow work never runs on the interface thread.** Collecting runs in a background thread
   (`ScrapeJob`, [gui/service.py:337](../gui/service.py#L337)). Heavy analysis runs through
   `run.io_bound(...)` on the pages. The window stays responsive and shows progress.
4. **The app works without the database.** If PostgreSQL is off, collected data stays in memory
   (`_memory` in service.py) and can be saved later with one click (`save_memory_to_db`).
5. **Instagram and Threads are kept apart.** Separate tables (`profiles` / `threads_profiles` …), so
   the same username on both platforms never overwrites itself.
6. **Private files are never committed** (table above).

### How a collection run flows through the levels

Take "Start scraping" on Home for `@some_shop`:

1. **Page** ([gui/home.py](../gui/home.py)) calls `service.start_scrape(accounts, options)`.
2. **Service** creates a `ScrapeJob` and starts `_run_job` ([gui/service.py:459](../gui/service.py#L459))
   in a thread. It redirects `print()` into `LogBuffer` ([gui/service.py:41](../gui/service.py#L41))
   through `_Tee` ([gui/service.py:78](../gui/service.py#L78)). That's how the console messages of
   `core/` appear live in the window's log.
3. **Core** `scraper.get_or_sync_profile` ([core/scraper.py:559](../core/scraper.py#L559)) first
   reads what is already in the database. Then it asks Instagram only for what is new or changed.
4. Every batch of posts is saved with `database.save_to_postgres` (UPSERT, see §4).
5. If it is a batch with an export format, the service exports each account and records progress
   in `batch_progress.json`, so accounts already done are not collected again in a later batch.
   **Stop** ends the run at once (it also cuts pauses and retry waits short, through
   `scraper.STOP_REQUESTED`), drops the accounts that had not started and clears the queue, so you can
   add accounts and change their order before the next start.
6. The **page** polls the job with a `ui.timer` and redraws the progress bar, ETA and log.
   `gui/layout.py`'s `_job_watch` shows the same progress in the sidebar on every page.

---

## 4. Database (course work 2.2)

Defined in `_ddl` at [core/database.py:64](../core/database.py#L64). Default address:
`postgresql+psycopg2://postgres:postgres@localhost:5433/instagram_nlp` (port **5433**, so it does not
clash with another PostgreSQL on the usual 5432). You can point it to another server with the
`DATABASE_URL` environment variable.

```
profiles (username PK, full_name, bio, followers, posts_count, profile_url)
   │ 1
   │ N   ON DELETE CASCADE
posts (shortcode PK, username FK, post_caption, likes, comments_count, post_url, post_date)
   │ 1
   │ N   ON DELETE CASCADE
comments (id SERIAL PK, shortcode FK, author, comment_text,
          UNIQUE (shortcode, author, comment_text))
```

The same three tables exist again with the `threads_` prefix.

**Rules worth knowing:**
- **UPSERT** (`INSERT … ON CONFLICT … DO UPDATE`): collecting a profile again *updates* it (new
  likes, edited caption) instead of making a copy. See `save_to_postgres`,
  [core/database.py:140](../core/database.py#L140).
- **No duplicate comments**: the UNIQUE rule on (post, author, text) means re-collecting never adds
  the same comment twice (`ON CONFLICT DO NOTHING`).
- **Cascade delete**: deleting a profile also deletes its posts and their comments.

**How the one-click connection decides** ([core/db_launcher.py:86](../core/db_launcher.py#L86), `connect`):
1. a database already answers on port 5433 → use it;
2. a portable copy was installed before (`postgres_local/`) → start it;
3. else, Docker is installed → start (or create) the `instagram_postgres` container;
4. else → offer to download the portable PostgreSQL (24 MB, checked by SHA-256 in
   [core/db_portable.py](../core/db_portable.py)). It downloads only after you agree.

Without any of them, the app runs in memory.

---

## 5. Collecting data (course work 2.3, 3.2)

### Instagram: [core/scraper.py](../core/scraper.py)

Uses **instaloader** with your session cookies and Instagram's mobile API.

| Rule | Value | Where |
|---|---|---|
| Ask before a big download | profile with more than **1000** posts and "all posts" chosen → offer 500 / 1000 / all | `LARGE_DOWNLOAD_THRESHOLD`, line 45 |
| Comments per post | **50** by default (changeable in Settings) | `MAX_COMMENTS_PER_POST`, line 53 |
| Long pause | every **200** posts, wait 12–25 s | `BATCH_PAUSE_EVERY`, line 47 |
| Instagram's own limit | about **200 requests per 30 min**; the waits are shown in the log | `VisibleRateController`, line 298 |
| Retries | up to **6** tries, wait 30 s, 60 s, 120 s … (max 600 s); Stop ends the wait at once | `iphone_json_with_retry`, line 212 |
| Stop a batch | after **2** blocked accounts in a row, or at once if the session is invalid | `BATCH_MAX_CONSECUTIVE_BLOCKS`, line 50 |
| Stop early on re-collect | **10** unchanged posts in a row, when the database already has 20+ posts of the profile | line 766 |
| Photos | shrunk so the longer side is **640 px** | `MEDIA_MAX_SIDE`, line 58 |

**Retry wait formula:** `wait = min(30 · 2^i, 600)` seconds for try `i` = 0, 1, 2 … This is
called *exponential backoff*: each failure doubles the wait, so a short network problem passes quickly
and a longer one doesn't hammer Instagram.

**Error types** (`classify_instagram_error`, [core/scraper.py:167](../core/scraper.py#L167)) decide
what to do:

| Type | Instagram's message contains | What the app does |
|---|---|---|
| `checkpoint` | `checkpoint_required`, `challenge_required` | stop: you must confirm the sign-in in a browser |
| `rate_limit` | `wait a few minutes`, `too many requests`, 401/403 | wait, retry, later stop the batch |
| `login` | `login_required` | stop: the session expired, sign in again |

### Threads: [core/threads_parser.py](../core/threads_parser.py)

Threads has no public API. The app opens your **Edge or Chrome** through **Playwright**, scrolls the
profile and *listens to the data the page itself downloads* (GraphQL responses). Pictures and fonts
are blocked to save time (`_block_heavy`, line 201).

| Rule | Value |
|---|---|
| Pause between scrolls | random **0.9–1.7 s** (`SCROLL_PAUSE`) |
| End of the feed | **4** scrolls in a row with nothing new |
| Replies | **3** posts open at the same time (`REPLY_TABS`) |
| Long pause | every **40** posts, wait 10–20 s |

### Export: `export_data`, [core/scraper.py:1100](../core/scraper.py#L1100)

| Format | How | Detail |
|---|---|---|
| Excel + CSV | pandas + openpyxl | 3 sheets: Profile, Posts, Comments. Invisible control characters and time zones are removed first, because Excel files can't hold them (`_sanitize_df_for_excel`, line 1084). **Formula safety:** openpyxl saves any text starting with `=` as a formula, so a comment like `=)) дякую` broke the file. `keep_text_in_excel` (line 1055) turns those cells back into plain text, unchanged. In CSV, text Excel would run as a formula (`=…`, or `+ - @` with a function call like `@SUM(…)`) gets a `'` in front (`protect_csv_formulas`, line 1073); `@anna дякую` and `+380…` stay as they are. The giveaway Excel report uses the same protection |
| Word | python-docx | each post: photo first, then caption, then comments |
| PDF | docx2pdf | makes the Word file, then lets **Microsoft Word** convert it. That's why PDF takes 25–35 s and needs Word installed |

File names: `{platform}_{data|report}_{username}_{date_time}.{ext}`.

---

## 6. Text analysis (course work 1.2, 3.3): [core/nlp_engine.py](../core/nlp_engine.py)

### The pipeline: what happens to one comment

```
"Дуже смачна кава!!! 😍 @anna_k https://t.me/x  Пам’ять"
   │ 1. clean_text: 6 kinds of apostrophe → ' ; remove links, @tags, emoji, digits
   ▼
"Дуже смачна кава Пам'ять"
   │ 2. split into words, lower case
   ▼
["дуже", "смачна", "кава", "пам'ять"]
   │ 3. lemmatize_word: LEMMA_FIXES first, English rules, else pymorphy3
   ▼
["дуже", "смачний", "кава", "пам'ять"]
   │ 4. drop stop words and filler words ("дуже")
   ▼
["смачний", "кава", "пам'ять"]          → counted in "top words"
```

**Step 1, apostrophes** ([line 217](../core/nlp_engine.py#L217)). People type `’ ʼ ‘ \` ´ ′`,
but pymorphy3's dictionary knows only `'`. Without this step «пам’ять» split into «пам» + «ять».

**Step 3, lemmas.** `lemmatize_word` ([line 250](../core/nlp_engine.py#L250)) is cached for 500,000
words (`lru_cache`), because the same words repeat millions of times.
- `LEMMA_FIXES` ([line 115](../core/nlp_engine.py#L115)): words the dictionary gets wrong, fixed by
  hand. Examples: люди → «люда» becomes **людина**, роки → «рок» becomes **рік**, війни → «війнути»
  becomes **війна**, Львова → «львов» becomes **львів**.
- English words get simple plural rules (`_english_lemma`), with exceptions like *news* and *bus*.
- `LEMMATIZER_VERSION = 5` ([line 142](../core/nlp_engine.py#L142)): raise it when you change these
  rules, and the search cache rebuilds itself.

**Which comments are counted** (`is_stats_language`, [line 197](../core/nlp_engine.py#L197)): only
**Ukrainian and English**. A comment is treated as Russian if it has ы э ъ ё, or Russian service
words like «что», «это» and no Ukrainian letters (і ї є ґ). Other Latin-script languages are spotted
by their service words. @mentions are still collected from every comment.

**Word pairs** (bigrams, `_word_runs` [line 286](../core/nlp_engine.py#L286), `PhraseCounter`
[line 308](../core/nlp_engine.py#L308)). A stop word *cuts* the text into pieces, and pairs are only
taken inside one piece. So «місто, яке ми любимо» gives no pair «місто любити», because other words
stood between them. Pairs are counted by lemma («вічна пам'ять» and «вічної пам'яті» are one pair) but
shown the way people wrote them most often.

**Languages chart** (`detect_language`, [gui/analytics.py:24](../gui/analytics.py#L24)): unique
letters first (і ї є ґ → uk, ы э ъ ё → ru), then word lists, Latin → en, no letters (emoji only) → none.

---

## 7. BM25 search (course work 1.3): `BM25Search`, [core/nlp_engine.py:408](../core/nlp_engine.py#L408)

### Formula (1.2)

```
                       f(q, D) · (k1 + 1)
Score(D, Q) =  Σ IDF(q) · ─────────────────────────────────────
              q∈Q        f(q, D) + k1 · (1 − b + b · |D| / avgdl)
```

- `f(q, D)`: how many times lemma `q` occurs in comment `D`
- `|D|`: comment length in lemmas, `avgdl`: average length over all comments
- **k1 = 1.5**: saturation. The 10th repeat of a word adds much less than the 2nd, so spam like
  «кава кава кава кава» doesn't win
- **b = 0.75**: length normalisation. A word in a short comment counts more than in a long one

In the code, this is one line in `_search_tokens` ([line 512](../core/nlp_engine.py#L512)):
```python
norm = self.K1 * (1 - self.B + self.B * self._doc_len[docs] / self._avgdl)
scores[docs] += self._idf[tid] * tf * (self.K1 + 1) / (tf + norm)
```

### IDF, formula (1.3)

```
IDF(q) = ln( (N − n(q) + 0.5) / (n(q) + 0.5) )
```
`N` = number of comments, `n(q)` = comments that contain `q`. Rare words get a high IDF, common words
a low one. If a word is in more than half the comments, this IDF becomes negative. Then it is
replaced by **ε · mean IDF** with **ε = 0.25** (the same rule as the `rank_bm25` library). In the code:
```python
idf = np.log(n_docs - docs_with_term + 0.5) - np.log(docs_with_term + 0.5)
idf[idf < 0] = self.EPSILON * idf.mean()
```
A test ([tests/test_search.py](../tests/test_search.py), `test_matches_rank_bm25`) checks that the
scores equal those of the real `rank_bm25` library.

### Why it is fast: the inverted index (`_build`, [line 431](../core/nlp_engine.py#L431))

Instead of scoring all 617,000 comments, the index stores, for each lemma, **only the comments that
contain it**. A query touches only those. It is built with NumPy in one pass (`np.unique` over
`lemma × N + comment` pairs), with no Python loop per comment.

### Lemma cache on disk ([core/corpus_search.py](../core/corpus_search.py))

Lemmatizing 617k comments takes a minute or two. So each profile's lemmas are saved in
`search_cache/{platform}__{profile}.pkl`, keyed by the comment's database `id`, together with
`LEMMATIZER_VERSION`. Next time only **new** comments are lemmatized (`corpus_tokens`, line 50). If
the version changed, the old cache is ignored and rebuilt.

### Typos: Damerau–Levenshtein, formula (1.4)

If a query word appears in no comment (e.g. «wotd»), `search_with_suggestions` looks for similar
words that do exist (`similar_terms`, [line 459](../core/nlp_engine.py#L459)):

- **Distance** (`_edit_distance`, [line 390](../core/nlp_engine.py#L390)): the fewest edits to turn
  one word into the other. An edit is insert, delete or replace a letter, **or swap two neighbours**
  («wrod» → «word» is 1 edit, not 2). That last one is the "Damerau" part.
- **Allowed distance**: **1** for words up to 4 letters, **2** for longer words.
- **Keyboard tie-break** (`_far_keys`, [line 374](../core/nlp_engine.py#L374)): among words at the
  same distance, the one whose wrong letter is a *neighbouring key* wins. «wotd» → «word» (t is next
  to r) beats «wood». It uses both the English and the Ukrainian layout.
- Then the more common word wins, and at most 3 replacements are shown to the user.
- Speed trick: only words of similar length are compared, and words whose letter sets differ too much
  are skipped before the distance is computed.

---

## 8. OSINT analysis (course work 1.4): [core/osint.py](../core/osint.py)

### Mention graph (`build_mention_graph`, [line 45](../core/osint.py#L45))

A **directed weighted graph** G = (V, E). An edge `u → v` means "commenter u tagged @v". Its
**weight** is the number of comments where u tagged v. Several @v in one comment count once, and
tagging yourself doesn't count. Each node stores its size as `10 + 6·√mentioned`: the square root
keeps one hugely mentioned account from swallowing the picture.

### Friend groups: Louvain, formula (1.5) (`mention_summary`, [line 75](../core/osint.py#L75))

```
Q = 1/(2m) · Σ [ A_ij − k_i·k_j / (2m) ] · δ(c_i, c_j)
```
Modularity **Q** measures how much more tightly people inside a group are linked than random chance
would give. `A_ij` = edge weight, `k_i` = total weight of i's edges, `m` = total weight,
`δ` = 1 if i and j are in the same group. Louvain moves nodes between groups while Q grows. NetworkX
does the work: `nx.community.louvain_communities(U, weight="weight", seed=42)`. The fixed **seed 42**
makes the groups the same on every run. Only groups of **3+** people are shown. It also lists
**mutual tags** (u tagged v and v tagged u).

### Suspicious accounts (`suspicious_accounts`, [line 94](../core/osint.py#L94))

The profile owner is never counted.

| Sign | Rule |
|---|---|
| Tag farm | tags **10+ different** accounts |
| Copy-paste | the same text (lower case, spaces normalised), at least **15** characters, from **3+** accounts. Short texts like «Дякую!» are skipped, because real people write those too |
| Digit names | **5+ digits in a row** in the username (`user482913`) |

### Post topics: TF-IDF, formula (1.6) (`key_lemmas_by_post`, [line 144](../core/osint.py#L144))

```
TF-IDF(t, d) = tf(t, d) · [ ln( (1 + N) / (1 + df(t)) ) + 1 ]
```
Each post's "document" is its caption plus its comments. `tf` = how often lemma t occurs there,
`df` = in how many posts it occurs, `N` = number of posts. A word that is frequent in *this* post but
rare in *others* scores high, so «дякувати», which is everywhere, doesn't fill every post. The top
**6** words per post are kept, for the **40** newest posts.

### Shared audience: Jaccard index, formula (1.7) (`audience_overlap`, [line 236](../core/osint.py#L236))

```
J(A, B) = |A ∩ B| / |A ∪ B| = |A ∩ B| / (|A| + |B| − |A ∩ B|)
```
A and B are the sets of people who commented under two posts (without the owner). The app shows it as
a percent. Speed trick: it doesn't compare all N² pairs of posts. It goes through each person and
counts only pairs of posts that person commented on. Pairs need **2+** shared people to be shown.

### Loyal commenters and the dossier

- **Loyal** (`loyal_commenters`, [line 272](../core/osint.py#L272)): ranked by the number of
  *different posts* commented on, then by total comments.
- **Dossier** (`user_dossier`, [line 194](../core/osint.py#L194)): one person's comments, the posts
  they commented on (newest first), their rank among commenters, who they tag and who tags them,
  their top words, and bot flags. The Audience page also adds their comments under **other** saved
  profiles (`database.find_author_comments`).

---

## 9. Giveaway (course work 3.3, table 3.2): [core/giveaway.py](../core/giveaway.py)

### Screening order (`screen_comments`, [line 93](../core/giveaway.py#L93))

Each comment goes through the checks in this order. The first failed check is its reason, and the
report counts the reasons:

1. no author → out
2. author is excluded (e.g. the organiser) → out
3. required word missing → out
4. fewer @friends tagged than required (tagging yourself doesn't count) → out
5. looks like a bot (see below) → out
6. if "one entry per person": only the first comment of each author stays, the rest count as `repeat`

### The 6 bot checks (`BOT_CHECKS`, [line 37](../core/giveaway.py#L37))

Each can be switched on separately. The default is the first two.

| Key | Rule |
|---|---|
| `digits` | 5+ digits in a row in the username |
| `copies` | the same text from 3+ different accounts |
| `no_letters` | no letter at all after removing @tags (only emoji or tags) |
| `links` | a link: `http`, `www`, `t.me/`, `bit.ly/`, `something.com/` … |
| `promo` | ad phrases: earnings, crypto, casino, «пиши в дірект», «link in bio» … |
| `flood` | 5+ comments by one author under this post |

### A fair draw anyone can repeat (`draw_winners`, [line 163](../core/giveaway.py#L163))

```python
for c in random.Random(seed).sample(candidates, len(candidates)):
```
- The participants are **sorted** first (by author, text), so the list is always in the same order.
- `random.Random(seed)` is a random generator started from the **seed**. You can type the seed, or
  the app uses the date and time of the draw. **The same participants and the same seed always give the
  same winners**, so anyone can check the result.
- The list is shuffled with that seed. Winners are taken from the top, skipping anyone who already
  won, so one person wins at most once even with several entries.
- **Reserve winner** ("Pick again" on Home, [gui/home.py:535](../gui/home.py#L535)): a new draw
  without the current winners, with its own seed made from the first one, e.g.
  `2026-12-15-101500/reserve 1`. So the reserve can be checked the same way.
- **"Must follow" check** (in `service.giveaway`, [gui/service.py:807](../gui/service.py#L807)): a
  drawn person who doesn't follow the account is skipped and the next one is taken. It gives up after
  **10** such people (`MAX_FOLLOW_CHECKS`). This is the only giveaway step that asks Instagram.
- **Save to Excel** writes three sheets: Rules, Winners, Participants (`result_tables`).

---

## 10. The interface (course work 3.4)

Built with **NiceGUI**: you write Python, and it makes the web page (Vue + Quasar underneath). Each
page is a function marked `@ui.page("/path")`. [gui/app.py](../gui/app.py) imports all page modules,
which registers them, then calls `ui.run(native=True, …)`. That opens a desktop window through
**pywebview**, which uses Edge WebView2 on Windows.

Patterns you'll see in every page file:

| Pattern | What it does | Example |
|---|---|---|
| `@ui.page("/audience")` | a screen at this address | top of each page file |
| `page_frame("Audience")` | sidebar + page area (from layout.py) | first line of each page |
| `@ui.refreshable` | a part of the page that can be redrawn alone | tables, charts |
| `await run.io_bound(service.x, …)` | runs slow work in a thread, so the window doesn't freeze | loading data |
| `ui.timer(0.5, check)` | checks something regularly | job progress, live log |
| `ui.echart({...})` | the interactive mention graph (ECharts) | mentions.py |

**One NiceGUI catch found in this project:** a `ui.timer` created *inside* an element that later gets
redrawn is deleted with it and never fires again. So timers are created in a stable "holder" element
(see `self.timers` in [gui/audience.py](../gui/audience.py)).

**State that survives a restart** is kept in `gui_state.json` by `service.STATE` / `save_state()`:
settings, the queue, recent tasks, the last runs, the current profile, the analysis scope.

**Sample data** (`load_demo_data`, [core/scraper.py:974](../core/scraper.py#L974)) is a made-up
coffee shop, @coffee_lviv. It lives only in memory and is never saved to the database. It can't be
scraped and has no Instagram link, because the real account of that name is someone else's.

---

## 11. Tests (course work 4.1): [tests/](../tests)

```powershell
py -3.12 -m unittest
```
runs all **126** checks on `main` in about 5 seconds (119 on `app`, 76 on `terminal`). They never touch Instagram, your database or your
settings: network and database calls are replaced with fakes (`unittest.mock`).

| File | What it checks |
|---|---|
| `test_search.py` | apostrophes, BM25 equals `rank_bm25`, the disk cache, choosing profiles |
| `test_filters_fuzzy.py` | each bot check, filler words, word pairs, typo search, edit distance |
| `test_stats_language.py` | which languages are counted, English plurals |
| `test_osint_giveaway.py` | graph weights, communities, tag farms, Jaccard, TF-IDF, the draw |
| `test_audience.py` | Audience page data, dossier across profiles, several winners, giveaway Excel (formula-like text stays text) |
| `test_gui_analytics.py` | language detection, comments per month, URLs, cookies, file import, other languages left out of the app's word counts |
| `test_instaparser.py` | export (photo before caption, control characters, formula-like text in Excel and CSV), error types, retries, sessions, finding earlier exports |
| `test_db_launcher.py` | Docker / portable database start, asking before download, bad download rejected |
| `test_console.py` | the console menu: batch with blocks and earlier exports, settings reaching `core/`, the big-profile question, HTML graphs |
| `test_app_pages.py` | big-download question, settings, sample data, follow check, Database page, app batch re-exports |

---

## 12. Where the course work and the code differ

Worth fixing in the course work before you hand it in, because the teacher may open the code:

1. **Section 3.1** (console mode with a 16-command menu) and **section 3.3** (HTML graphs with PyVis)
   are true again: `console.py` is back, on the `main` and `terminal` branches. In the desktop app
   the graph is drawn with ECharts and saved as **PNG**; the HTML pages are a console feature.
2. **Section 4.1** says 117 tests. There are now **126** on `main`: two for the formula protection
   that section 3.2 describes (it was missing from the code and is fixed now), and seven for the console.
   The `app` branch has 119 and the `terminal` branch 76, because each runs only its own tests.
3. For the repository link, use https://github.com/dashahomichenko/Instaparser. It opens `main`,
   which has both versions the course work describes. The three branches are listed in §1.
4. Everything else matches: the formulas and constants (k1 = 1.5, b = 0.75, ε = 0.25, edit distance
   1/2, Louvain, TF-IDF, Jaccard), the 6 bot checks, the 1000-post question, the 200-post pause, the
   Threads pauses (0.9–1.7 s, 3 tabs, every 40 posts), the 500,000-word cache, 6 apostrophe kinds,
   the database tables, and the formula protection in Excel and CSV.

---

## 13. How to read the code yourself: a suggested order

1. [app.py](../app.py) → [gui/app.py](../gui/app.py): how the app starts.
2. [gui/layout.py](../gui/layout.py): the shared look, so the pages read easily.
3. [gui/home.py](../gui/home.py) with [gui/service.py](../gui/service.py) side by side: follow one
   button (e.g. "Start scraping") from click to `ScrapeJob` to `core/scraper.py`.
4. [core/database.py](../core/database.py): the three tables and `save_to_postgres`.
5. [core/nlp_engine.py](../core/nlp_engine.py) top to bottom: cleaning → lemmas → pairs → BM25.
6. [core/osint.py](../core/osint.py) and [core/giveaway.py](../core/giveaway.py): short and
   independent, a good place to try changing a rule. Then run the tests and see what breaks.
7. [console.py](../console.py): the same features as a menu. `main()` at the bottom is the menu;
   each `run_...` function above it is one menu item, calling the same `core/` functions as the app.

A good exercise to see the tests at work: in nlp_engine.py change `K1, B, EPSILON = 1.5, 0.75, 0.25`
to `1.2, 0.75, 0.25` and run

```powershell
py -3.12 -m unittest tests.test_search
```

`test_matches_rank_bm25` fails, because the scores no longer equal the real `rank_bm25` library's.
Then change it back and run it again: all pass.
