Instaparser

Instaparser collects public information from Instagram and Threads: profile bio, post captions and comments.
It saves everything to a PostgreSQL database, analyses the text and exports reports to .docx, .pdf, .xlsx and .csv.
It comes in two versions that share the same core/: a desktop app (NiceGUI, in Python only) and a console
version with a numbered menu.

Branches

main        both versions: app.py (desktop app) and console.py (console menu)
app         only the desktop app
terminal    only the console version

New work goes to main first. To bring it into the other two branches: git checkout app, then git merge main
(the same for terminal). Each of them keeps the other version removed.

Features

Profile & post parsing: username, name, bio, followers, post captions, likes and comments, by link or username.

Threads support: uses a real browser (Playwright with Microsoft Edge or Google Chrome), so no API key is needed.
Sign in once in the browser window; the session stays in threads_browser_profile/ (private, git-ignored).

Comment import: load comments from a .csv, .xlsx or .json file without signing in.

Batch mode: several accounts in one queue, with export for each account. Progress is saved, so a stopped batch
continues where it stopped.

Text analysis: top lemmas (Ukrainian words in their base form, with Pymorphy3), word pairs, @mentions and a word cloud.

BM25 search: finds comments by words in any word form, in one profile, several profiles or all of them.

Mention graph: who @mentions whom in the comments, friend groups that tag each other, saved as PNG.

Audience: accounts that look like bots (tag many people, same text from several accounts, usernames with many
digits), loyal commenters, posts with the same commenters, key words of each post, and a dossier on any commenter
(their comments, tags, top words and the other saved profiles they comment on).

Giveaway: picks one or more winners among the comments of a post, with rules (required word, tagged friends,
bot filter). The same seed always gives the same winners, so the draw can be checked. Reserve winners can be added,
and the rules, winners and all entries are saved to Excel. It can also check that the winners follow an account
(needs Instagram sign-in).

Export: Word, PDF, Excel (3 sheets) and CSV.

Database: profiles, posts and comments are saved to PostgreSQL. Without the database the app still works,
the data stays in memory.

1. Installation

You need Python 3.12. Install the libraries:

py -3.12 -m pip install -r requirements.txt

2. Database (optional)

The app uses a PostgreSQL database named instagram_nlp on port 5433. The easiest way: click the database status
in the bottom left corner of the app. It starts Docker Desktop and the container (and creates it the first time).
Without Docker (Windows) it offers to download PostgreSQL (about 24 MB) into postgres_local/.

Or create the Docker container yourself:

docker run --name instagram_postgres -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=instagram_nlp -p 5433:5432 -v instagram_pgdata:/var/lib/postgresql/data -d postgres:16

and later start it with:

docker start instagram_postgres

3. Start the app

py -3.12 app.py

It opens in its own window. To use it in a browser tab instead: py -3.12 app.py --browser and open http://localhost:8080.

Or start the console version:

py -3.12 console.py

It has the same collecting and analysis in a numbered menu (16 actions), and can also save the mention graph
and the post topic map as interactive HTML pages (PyVis) that open in the browser.

Screens: Home (scraping and the giveaway), Profiles, profile page, Batch mode, Text analysis, BM25 search,
Mention graph, Audience, Database, Settings and Sign in. "Sample data" on Home loads a made-up profile to try the app
without scraping.

4. Tests

py -3.12 -m unittest

They take a few seconds and never touch Instagram, the database or your settings. Each branch runs its own
set: 126 tests on main, 119 on app (core + app), 76 on terminal (core + console).

5. Project structure

app.py          starts the desktop app
console.py      the console version (menu)
gui/            app screens (one file per page) and service.py, which connects them to core/
core/           everything that is not the interface:
  scraper.py         Instagram scraping, sign-in session, export
  threads_parser.py  Threads scraping
  database.py        PostgreSQL tables
  db_launcher.py     starts the database (Docker or the local copy)
  db_portable.py     downloads and runs the local PostgreSQL copy
  nlp_engine.py      text cleaning, lemmas, word pairs, word cloud
  corpus_search.py   BM25 search over many profiles
  osint.py           mention graph and other comment analytics
  giveaway.py        giveaway rules and draw
tests/          unit tests

Created while running (all git-ignored): gui_state.json, instagram_session.json, threads_browser_profile/,
media/, exports/, search_cache/, batch_progress.json, postgres_local/.

More detail: docs/GUIDE.md explains every folder, rule and formula in the code,
and docs/BUILD.md shows how to build Instaparser.exe.
