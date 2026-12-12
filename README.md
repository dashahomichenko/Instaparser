Instaparser

Instaparser is a Python console application created for parsing and organizing public information from Instagram, including profile descriptions (bio), post captions, and comments. It automatically stores collected data in a PostgreSQL database (running in Docker) and exports structured reports into .docx, .pdf, .xlsx, and .csv files.

Features

Profile & Post Parsing: Extracts profile metadata (username, full name, bio, followers count) and all available post captions and metrics by profile URL.

Comments Collection & File Import: Fetches available public comments or imports pre-collected comments from .csv, .xlsx, or .json files without requiring an Instagram login.

Threads Support: Collects the text of a Threads profile (bio), its posts and the replies under them, in the same tables and export formats as Instagram. It runs a real browser (Playwright with the installed Microsoft Edge or Google Chrome) and reads the data the page loads, so no Threads API key is needed. Without logging in, Threads shows only the latest few posts; for a full collection choose "Threads login" in the menu, sign in once in the opened browser window (your password is never seen by the program) and the session is kept in the threads_browser_profile/ folder (keep it private, it is git-ignored). Threads data is stored in separate tables (threads_profiles, threads_posts, threads_comments); photos and videos are not downloaded for Threads. Paste a threads.com / threads.net profile link, or a bare username and pick the platform.

Linguistic Analysis (nlp_engine.py): Cleans texts (links, emoji, special characters), extracts @mentions, lemmatizes Ukrainian words with Pymorphy3 (замовила / замовлю -> замовити), removes stop-words, counts the most frequent lemmas and bigrams and draws a word cloud (PNG).

Okapi BM25 Search: Ranks the collected comments by relevance to a search query (lemmatized corpus, BM25 Score column). Search the open profile, several chosen profiles, or every profile in the database at once. Lemmas are cached on disk in `search_cache/`, so only the first search over many profiles takes a minute; later ones are ready in seconds.

OSINT Analytics (osint.py, NetworkX + PyVis): a mention graph of who tags whom in the comments, with the most tagged accounts, communities, mutual tags and suspicious signs (accounts tagging 10+ people, the same long text from several accounts, usernames with long digit runs); a "posts → key lemmas" map (TF-IDF); a dossier on any commenter (activity, posts, mentions, favourite words, and the other saved profiles they comment on); and the audience overlap between posts. Graphs are saved as interactive HTML pages that work offline.

Giveaway (giveaway.py): picks winners among the comments of one post or of the whole profile. Rules: a required word, a minimum number of tagged friends, one chance per person, a bot filter and excluded accounts (the profile owner is excluded automatically). The draw is reproducible from its seed, so the result can be checked; reserve winners can be drawn, and the rules, winners and participant list are saved to Excel.

Multi-Format Export: Exports structured data into Word (.docx), PDF (.pdf), Excel (.xlsx with 3 separate sheets), and CSV (.csv) into any chosen folder.

PostgreSQL Integration (Optional): Automatically saves profiles, posts, and comments tables to a PostgreSQL Docker container on port 5433.

Standalone Mode: Works smoothly on any device even without a database connection (all tables remain accessible in memory for viewing and file export).

1. Prerequisites & Installation

Make sure you have Python 3.12 installed on your computer.

Open your terminal (Command Prompt, PowerShell, or VS Code Terminal) and install the required libraries using the following command:

py -3.12 -m pip install -r requirements.txt


2. Database Setup (PostgreSQL in Docker)

The application connects to a PostgreSQL database named instagram_nlp running on port 5433.

First-time setup (create and start the container):

Make sure Docker Desktop is running, then execute this command in your terminal:

docker run --name instagram_postgres -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=instagram_nlp -p 5433:5432 -v instagram_pgdata:/var/lib/postgresql/data -d postgres:16


Starting an existing container:

If you have already created the container earlier, simply start it via Docker Desktop or run:

docker start instagram_postgres


Note: Running the database is optional. If Docker is not installed or the container is stopped, the app will still work normally in standalone mode and allow you to view tables and export .docx, .pdf, .xlsx, and .csv files.

3. How to Start the App

Desktop app:

py -3.12 app.py

It opens in its own window. To use it in a browser tab instead, run py -3.12 app.py --browser and open http://localhost:8080.
The database status in the bottom left corner is a button while the database is offline: it starts Docker Desktop and the
container (creating it the first time, so step 2 above is optional), then saves what was collected while offline.
Without Docker (Windows), it offers to download PostgreSQL (about 24 MB) into postgres_local/ and runs it from there;
the app starts it again on later launches. That database is separate from the Docker one.
Screens: Home (scraping and the Giveaway picker), Profiles, profile pages (posts with comments, export, comment import),
Batch Mode (queue with per-account export, resumes where it stopped), Text Analysis, BM25 Search, Mention Graph
(who @mentions whom, saved as PNG), Database (table sizes and recent runs), Settings and Sign in.
Sign in opens a browser window for Instagram + Threads, or takes an Instagram sessionid; sessions saved by the
console app are picked up too. Settings opens from the account card at the bottom of the sidebar.
The giveaway can require the winner to follow an account: this needs Instagram sign-in and checks each drawn person.
"Sample data" on Home loads a made-up profile kept in memory only, to try the app without scraping.

Console app:

py -3.12 main.py


Interactive Console Menu (after a profile is loaded):

1 — Display the comments table.

2 — Display the profile & bio table.

3 — Display the posts & captions table.

4 — Display posts together with their comments.

5 — Export to .xlsx / .csv, .docx or .pdf (with folder selection).

6 — Collect another profile (checks the database first).

7 — Import comments from a file (.csv, .xlsx, .json) without logging in.

8 — Instagram login via cookies (sessionid) or a session file.

9 — Batch mode: several accounts in one queue.

10 — Collection settings (comment limit, photos/videos).

11 — Threads login (opens a browser window).

12 — Linguistic analysis: top lemmas, bigrams, @mentions, word cloud.

13 — BM25 search over comments: in the open profile, in all profiles (`a`) or in profiles listed by name.

14 — Open a profile from the PostgreSQL database.

15 — OSINT analytics: mention graph, posts → key lemmas map, user dossier, audience overlap.

16 — Giveaway: draw winners among the comments.

0 — Exit.