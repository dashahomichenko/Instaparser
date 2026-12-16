"""Builds the pages and starts the app in its own desktop window."""
from nicegui import app, ui

# importing the page modules registers their @ui.page routes
from gui import (analysis, audience, batch, database_page, home, mentions, profile_detail, profiles,  # noqa: F401
                 search, settings, signin)
from gui import service


def run():
    app.on_startup(service.start_local_db)
    ui.run(native=True, window_size=(1440, 920), title="Instaparser", dark=True, reload=False,
           show_welcome_message=False, favicon="📊")
