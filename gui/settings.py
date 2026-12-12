"""Settings (Figma: "Settings"): Instagram and Threads sessions, and the defaults for every new scrape and batch."""
import os
from datetime import datetime

from nicegui import run, ui

from gui import service, signin
from gui.layout import badge, btn, label_caps, page_frame, page_header

IG_METHODS = {"browser": "Browser login", "sessionid": "Signed in with sessionid", "file": "Session file"}


@ui.page("/settings", title="Instaparser · Settings")
def settings_page():
    with page_frame("Settings"):
        SettingsView()


def verified(info: dict) -> str:
    try:
        return datetime.fromisoformat(info["verified"]).strftime("verified %b %d, %H:%M")
    except (KeyError, TypeError, ValueError):
        return ""


def field(title: str, icon: str, number: bool = True, **props):
    label_caps(title)
    box = (ui.number(precision=0, min=0, **props) if number else ui.input(**props)).props(
        "outlined dark color=accent").classes("w-full")
    with box.add_slot("prepend"):
        ui.icon(icon, size="18px")
    return box


class SettingsView:
    def __init__(self):
        page_header("My profile / Settings", "Sessions and collection settings",
                    "Settings apply to every new scrape and batch.")
        with ui.row().classes("w-full gap-6 no-wrap items-start"):
            with ui.column().classes("w-[430px] shrink-0 gap-3.5 p-6 rounded bg-[#28232e]"):
                ui.label("Accounts").classes("text-lg font-semibold")
                self.accounts()
                upload = ui.upload(auto_upload=True, on_upload=self.session_file).classes("hidden")
                btn("Load session file", "upload_file", "secondary", lambda: upload.run_method("pickFiles")).classes(
                    "w-full")
            with ui.column().classes("flex-1 min-w-0 gap-3.5 p-6 rounded bg-[#28232e]"):
                ui.label("Collection defaults").classes("text-lg font-semibold")
                self.defaults_form(service.collection_settings())

    # ------------------------------------------------------------------ accounts
    @ui.refreshable_method
    def accounts(self):
        auth = service.auth_status()
        ig, th = auth["instagram"], auth["threads"]
        ig_name = f" · @{ig['username']}" if ig.get("username") else ""
        th_name = f" · @{ig['username']}" if th["logged_in"] and th.get("via") == "browser" and ig.get("username") else ""
        self.account_box(f"Instagram{ig_name}", ig["logged_in"],
                         ", ".join(p for p in (IG_METHODS.get(ig.get("method"), "Saved login"), verified(ig)) if p),
                         "Unconfirmed" if ig["logged_in"] and ig.get("confirmed") is False else None,
                         self.sign_out_instagram)
        self.account_box(f"Threads{th_name}", th["logged_in"],
                         ", ".join(p for p in ("Saved in the browser profile", verified(th)) if p),
                         None, self.sign_out_threads)

    def account_box(self, title: str, connected: bool, how: str, warning: str | None, sign_out):
        with ui.column().classes("w-full gap-2 px-4 py-3.5 bg-[#302a37]"):
            ui.label(title).classes("text-[15px] font-medium")
            ui.label(how if connected else "Not signed in").classes("text-[13px] text-[#aaa7ae]")
            if warning:
                badge(warning, "warning")
            else:
                badge("Connected" if connected else "Not connected", "positive" if connected else "negative")
            with ui.row().classes("gap-2 no-wrap"):
                btn("Sign in again" if connected else "Sign in", "sync", "secondary", lambda: ui.navigate.to("/signin"))
                if connected:
                    btn("Sign out", "close", "ghost", sign_out)

    async def sign_out_instagram(self):
        if await signin.sign_out_instagram():
            self.accounts.refresh()

    async def sign_out_threads(self):
        if await signin.sign_out_threads():
            self.accounts.refresh()

    async def session_file(self, e):
        await signin.load_session_file(e)
        self.accounts.refresh()

    # ------------------------------------------------------------------ collection defaults
    @ui.refreshable_method
    def defaults_form(self, s: dict):
        self.posts = field("Posts per profile, 0 = all", "filter_alt", value=s["max_posts"], step=10)
        self.comments = field("Comments per post", "title", value=s["comments_per_post"], step=10, max=5000)
        self.large = field("Ask before downloading more than", "info", value=s["large_threshold"], step=100,
                           suffix="posts")
        ui.label("0 = never ask. Batches never ask.").classes("text-[13px] text-[#aaa7ae] -mt-2")
        self.folder = field("Reports folder", "download", number=False, value=s["export_folder"])
        self.photos = ui.switch("Download avatars and post photos", value=s["save_photos"]).props("color=accent")
        self.videos = ui.switch("Download full videos, large and slow", value=s["save_videos"]).props("color=accent")
        self.skip = ui.switch("Skip profiles already in database", value=s["skip_in_db"]).props("color=accent")
        self.warn = ui.switch("Warn before scraping without signing in", value=s["warn_anon"]).props("color=accent")
        with ui.row().classes("gap-3 pt-1"):
            btn("Save settings", "check", "primary", self.save)
            btn("Reset", "refresh", "ghost", self.reset)

    async def save(self):
        folder = (self.folder.value or "").strip()
        if folder:
            try:
                await run.io_bound(os.makedirs, folder, exist_ok=True)
            except OSError as e:
                ui.notify(f"Can't use that folder: {e}", type="negative", multi_line=True)
                return
        service.save_settings({
            "max_posts": int(self.posts.value or 0), "comments_per_post": int(self.comments.value or 50),
            "large_threshold": int(self.large.value or 0), "export_folder": folder,
            "save_photos": self.photos.value, "save_videos": self.videos.value,
            "skip_in_db": self.skip.value, "warn_anon": self.warn.value})
        ui.notify("Settings saved.", type="positive")

    def reset(self):
        self.defaults_form.refresh(service.reset_settings())
        ui.notify("Settings reset.", type="info")
