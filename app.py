"""Instaparser desktop app.

    py -3.12 app.py             opens the app in its own window
    py -3.12 app.py --browser   serves it at http://localhost:8080 instead

The console version is still available: py -3.12 main.py
"""

if __name__ == "__main__":
    # The desktop window runs in a child process that re-imports this file,
    # so everything heavy stays behind this guard.
    from gui.app import run

    run()
