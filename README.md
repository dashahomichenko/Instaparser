Instaparser

Instaparser is a Python console application created for parsing and organizing public information from Instagram, including profile descriptions (bio), post captions, and comments. It automatically stores collected data in a PostgreSQL database (running in Docker) and exports structured reports into .docx, .pdf, .xlsx, and .csv files.

Features

Profile & Post Parsing: Extracts profile metadata (username, full name, bio, followers count) and all available post captions and metrics by profile URL.

Comments Collection & File Import: Fetches available public comments or imports pre-collected comments from .csv, .xlsx, or .json files without requiring an Instagram login.

Threads Support: Collects the text of a Threads profile (bio), its posts and the replies under them, in the same tables and export formats as Instagram. It runs a real browser (Playwright with the installed Microsoft Edge or Google Chrome) and reads the data the page loads, so no Threads API key is needed. Without logging in, Threads shows only the latest few posts; for a full collection choose "Threads login" in the menu, sign in once in the opened browser window (your password is never seen by the program) and the session is kept in the threads_browser_profile/ folder (keep it private, it is git-ignored). Threads data is stored in separate tables (threads_profiles, threads_posts, threads_comments); photos and videos are not downloaded for Threads. Paste a threads.com / threads.net profile link, or a bare username and pick the platform.

Linguistic Analysis (nlp_engine.py): Cleans texts (links, emoji, special characters), extracts @mentions, lemmatizes Ukrainian words with Pymorphy3 (замовила / замовлю -> замовити), removes stop-words, counts the most frequent lemmas and bigrams and draws a word cloud (PNG).

Okapi BM25 Search: Ranks the collected comments by relevance to a search query (lemmatized corpus, BM25 Score column).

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
Batch Mode (queue with per-account export, resumes where it stopped), Text Analysis, BM25 Search and Sign in.
Sign in opens a browser window for Instagram + Threads, or takes an Instagram sessionid; sessions saved by the
console app are picked up too. Mention Graph and the Database page are still "coming soon".

Console app:

py -3.12 main.py


Interactive Console Menu:

1 — Display the comments table in the terminal.

2 — Display the profile & bio table.

3 — Display the posts & captions table.

4 — Export all data to .xlsx / .csv, .docx, or .pdf (with custom folder selection).

5 — Parse data from another Instagram profile URL.

6 — Import comments from an external file (.csv, .xlsx, .json) without logging into Instagram.

7 — Load all previously saved records directly from the PostgreSQL Docker container.

12 — Linguistic analysis: top lemmas, bigrams, @mentions, word cloud.

13 — BM25 search over comments.

0 — Exit the application.