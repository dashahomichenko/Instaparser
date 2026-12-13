"""Builds the pages and starts the app: a native desktop window by default, or a browser tab with --browser."""
import argparse

from nicegui import app, ui

# importing the page modules registers their @ui.page routes
from gui import (analysis, audience, batch, database_page, home, mentions, profile_detail, profiles,  # noqa: F401
                 search, settings, signin)
from gui import service


def run(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Instaparser desktop app")
    parser.add_argument("--browser", action="store_true", help="serve in the browser instead of a desktop window")
    parser.add_argument("--port", type=int, default=8080, help="port for --browser mode")
    args = parser.parse_args(argv)

    app.on_startup(service.start_local_db)
    options = dict(title="Instaparser", dark=True, reload=False, show_welcome_message=False, favicon="📊")
    if args.browser:
        ui.run(port=args.port, show=False, **options)
    else:
        ui.run(native=True, window_size=(1440, 920), **options)
