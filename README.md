Instaparser

Instaparser is a Python console application created for parsing and organizing public information from Instagram, including profile descriptions (bio), post captions, and comments. It automatically stores collected data in a PostgreSQL database (running in Docker) and exports structured reports into .docx, .pdf, .xlsx, and .csv files.

Features

Profile & Post Parsing: Extracts profile metadata (username, full name, bio, followers count) and all available post captions and metrics by profile URL.

Comments Collection & File Import: Fetches available public comments or imports pre-collected comments from .csv, .xlsx, or .json files without requiring an Instagram login.

Multi-Format Export: Exports structured data into Word (.docx), PDF (.pdf), Excel (.xlsx with 3 separate sheets), and CSV (.csv) into any chosen folder.

PostgreSQL Integration (Optional): Automatically saves profiles, posts, and comments tables to a PostgreSQL Docker container on port 5433.

Standalone Mode: Works smoothly on any device even without a database connection (all tables remain accessible in memory for viewing and file export).

1. Prerequisites & Installation

Make sure you have Python 3.12 installed on your computer.

Open your terminal (Command Prompt, PowerShell, or VS Code Terminal) and install the required libraries using the following command:

py -3.12 -m pip install pandas instaloader sqlalchemy psycopg2-binary openpyxl python-docx docx2pdf


(Optional: If you also run the web dashboard version, add streamlit to the command above).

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

Navigate to your project folder in the terminal and run the script:

py -3.12 simple_app.py


Interactive Console Menu:

1 — Display the comments table in the terminal.

2 — Display the profile & bio table.

3 — Display the posts & captions table.

4 — Export all data to .xlsx / .csv, .docx, or .pdf (with custom folder selection).

5 — Parse data from another Instagram profile URL.

6 — Import comments from an external file (.csv, .xlsx, .json) without logging into Instagram.

7 — Load all previously saved records directly from the PostgreSQL Docker container.

0 — Exit the application.

🇺🇦 Опис українською (Ukrainian Version)

Instaparser — це консольний застосунок на Python для збору, групування та збереження текстових даних з Instagram: описів профілів (біо), текстів публікацій та коментарів. Програма автоматично зберігає зібрані таблиці у СКБД PostgreSQL (через Docker-контейнер) та експортує звіти у формати .docx, .pdf, .xlsx та .csv.

1. Встановлення бібліотек

Для роботи програми потрібен Python 3.12. Встановіть усі необхідні пакети однією командою в терміналі:

py -3.12 -m pip install pandas instaloader sqlalchemy psycopg2-binary openpyxl python-docx docx2pdf


2. Запуск бази даних PostgreSQL (Docker)

Програма налаштована на роботу з контейнером PostgreSQL на зовнішньому порту 5433 (база даних instagram_nlp).

Створення та перший запуск контейнера:

docker run --name instagram_postgres -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=instagram_nlp -p 5433:5432 -v instagram_pgdata:/var/lib/postgresql/data -d postgres:16


Повторний запуск існуючого контейнера:

docker start instagram_postgres


Робота без БД: Якщо запустити програму на іншому комп'ютері без Docker та PostgreSQL, парсинг, перегляд таблиць у консолі та експорт у файли працюватимуть у штатному режимі через оперативну пам'ять (Pandas).

3. Запуск програми

Перейдіть у папку з проєктом у терміналі та виконайте команду:

py -3.12 simple_app.py
