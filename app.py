"""Instaparser desktop app.

    py -3.12 app.py             opens the app in its own window
    py -3.12 app.py --browser   serves it at http://localhost:8080 instead
"""

if __name__ == "__main__":
    import multiprocessing
    import os
    import sys

    # Needed in the built .exe: the desktop window runs in a child process started from the same file.
    multiprocessing.freeze_support()

    # A windowed .exe has no console, so messages go to a log file next to it instead.
    if getattr(sys, "frozen", False) and sys.stdout is None:
        log = open(os.path.join(os.path.dirname(sys.executable), "instaparser_log.txt"), "w",
                   encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log

    # The desktop window runs in a child process that re-imports this file,
    # so everything heavy stays behind this guard.
    from gui.app import run

    run()
