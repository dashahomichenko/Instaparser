"""Sign in (Figma: "Sign in"): browser login for Instagram + Threads, or an Instagram sessionid / session file."""
import os
import re
import tempfile

from nicegui import run, ui

from gui import analytics, service
from gui.layout import badge, btn, db_status, notice, platform_tag, setup_theme

IG_METHODS = {
    "browser": "Signed in with the browser",
    "sessionid": "Signed in with sessionid",
    "file": "Signed in with a session file",
}


@ui.page("/signin", title="Instaparser · Sign in")
def signin_page():
    setup_theme()
    ui.query("body").classes("bg-[#201c25] text-[#d5d3d6]")
    service.SIGNIN_SHOWN = True  # shown once per launch, then Home opens normally
    SignInView()


async def load_session_file(e):
    """ui.upload handler for an Instaloader session file (Figma dialog "Load session file")."""
    data = await e.file.read()
    guess = re.sub(r"^session-", "", os.path.basename(e.file.name or ""))
    fields = {}

    def username_field():
        ui.label("Username").classes("text-[13px] text-[#aaa7ae]")
        fields["name"] = ui.input(value=guess).props("outlined dark color=accent").classes("w-full")
        with fields["name"].add_slot("prepend"):
            ui.icon("person_outline", size="18px")

    dialog = notice("Sign in", "Load an Instaloader session file",
                    "Use a session file you already have instead of signing in through the browser.",
                    content=username_field, actions=[("Load session", "person_outline", "primary", "load")],
                    cancel="Cancel")
    if await dialog != "load" or not fields["name"].value.strip().lstrip("@"):
        return
    username = fields["name"].value.strip().lstrip("@")
    fd, path = tempfile.mkstemp(prefix="session-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        msg = await run.io_bound(service.load_instagram_session_file, username, path)
        ui.notify(msg, type="positive")
    except Exception as ex:
        ui.notify(f"Could not load the session file: {ex}", type="negative", multi_line=True)
    finally:
        os.remove(path)


async def confirm_sign_out(title: str, text: str) -> bool:
    with ui.dialog() as dialog, ui.card().classes("bg-[#28232e] gap-4 p-6 w-[440px]"):
        ui.label(title).classes("text-lg font-semibold")
        ui.label(text).classes("text-[13px] text-[#aaa7ae]")
        with ui.row().classes("w-full justify-end gap-2"):
            btn("Cancel", None, "ghost", lambda: dialog.submit(False))
            btn("Sign out", "logout", "danger", lambda: dialog.submit(True))
    return bool(await dialog)


async def sign_out_instagram() -> bool:
    if not await confirm_sign_out("Sign out of Instagram?", "Your saved Instagram login will be deleted."):
        return False
    await run.io_bound(service.sign_out_instagram)
    ui.notify("Signed out of Instagram.", type="info")
    return True


async def sign_out_threads() -> bool:
    if not await confirm_sign_out("Sign out of Threads?", "Your saved Threads login will be deleted."):
        return False
    try:
        ok = await run.io_bound(service.sign_out_threads)
    except RuntimeError as e:
        ui.notify(str(e), type="warning")
        return False
    ui.notify("Signed out of Threads." if ok else "Could not sign out. Close the browser and try again.",
              type="info" if ok else "negative")
    return True


def _steps(lines: list[str]):
    with ui.column().classes("w-full gap-2.5"):
        for i, text in enumerate(lines, 1):
            with ui.row().classes("w-full gap-3 no-wrap items-start"):
                ui.label(str(i)).classes("w-6 h-6 shrink-0 flex items-center justify-center text-[13px] font-bold "
                                         "bg-[#332d3b]")
                ui.label(text).classes("text-[13px] text-[#d5d3d6]")


class SignInView:
    def __init__(self):
        self.auth = service.auth_status()
        self.login_status = None
        with ui.column().classes("w-full max-w-[1064px] mx-auto px-6 py-14 gap-8"):
            with ui.row().classes("w-full justify-center items-center gap-2.5"):
                ui.icon("grid_view", size="18px")
                ui.label("instaparser").classes("text-lg font-semibold")
            self.content()
            with ui.row().classes("w-full items-center justify-between"):
                db_status("Database")
                self.footer_action()
        ui.timer(1.0, self.watch_login)

    def refresh(self):
        self.auth = service.auth_status()
        self.content.refresh()
        self.footer_action.refresh()

    @ui.refreshable_method
    def footer_action(self):
        if self.auth["any"]:
            btn("Continue to collection", "play_arrow", "primary", lambda: ui.navigate.to("/"))
        else:
            btn("Skip and continue anonymously", "person_outline", "ghost", lambda: ui.navigate.to("/"))

    # ------------------------------------------------------------------ page states
    @ui.refreshable_method
    def content(self):
        a = self.auth
        if a["both"]:
            step, title, text = ("READY", "All connected", "You can start collecting.")
        elif a["any"]:
            step, title, text = ("ALMOST THERE", "One more account", "Connect the other one, or continue.")
        else:
            step, title, text = ("SIGN IN", "Connect your accounts", "The app never sees your password.")
        with ui.column().classes("w-full items-center gap-2.5 text-center"):
            ui.label(f"STEP 1 OF 2 · {step}").classes("text-[13px] font-bold text-[#c6aebd]")
            ui.label(title).classes("text-[44px] leading-[52px] font-bold")
            ui.label(text).classes("text-base text-[#aaa7ae] max-w-[620px]")
        with ui.row().classes("w-full gap-6 no-wrap items-stretch"):
            if a["any"]:
                self.instagram_card()
                self.threads_card()
            else:
                self.browser_method_card()
                self.sessionid_method_card()

    def card(self):
        return ui.column().classes("flex-1 min-w-0 gap-5 p-6 rounded bg-[#28232e]")

    # ------------------------------------------------------------------ nothing connected yet
    def browser_method_card(self):
        with self.card():
            ui.label("METHOD 1").classes("text-[13px] font-bold text-[#aaa7ae]")
            with ui.row().classes("w-full items-center gap-3.5 no-wrap"):
                platform_tag("instagram")
                platform_tag("threads")
                with ui.column().classes("flex-1 gap-0"):
                    ui.label("Browser sign-in").classes("text-[22px] font-semibold")
                    ui.label("One login for both Instagram and Threads").classes("text-[13px] text-[#aaa7ae]")
                badge("Recommended", "positive")
            ui.label("HOW IT WORKS").classes("text-[13px] font-bold text-[#aaa7ae]")
            _steps(['Click "Open login window".',
                    "Log in to Instagram.",
                    "Threads opens next. Click \"Continue\" if it asks.",
                    "The window closes by itself when you're done."])
            self.login_controls("both")

    def sessionid_method_card(self):
        with self.card():
            ui.label("METHOD 2").classes("text-[13px] font-bold text-[#aaa7ae]")
            with ui.row().classes("w-full items-center gap-3.5 no-wrap"):
                platform_tag("instagram")
                with ui.column().classes("flex-1 gap-0"):
                    ui.label("Via sessionid").classes("text-[22px] font-semibold")
                    ui.label("No browser window needed. Instagram only.").classes("text-[13px] text-[#aaa7ae]")
                badge("Instagram only", "neutral")
            self.sessionid_form()

    def sessionid_form(self, on_done=None):
        ui.label("HOW TO FIND YOUR SESSIONID").classes("text-[13px] font-bold text-[#aaa7ae]")
        _steps(["Open instagram.com where you're logged in.",
                "Press F12 and open Application → Cookies.",
                "Copy the sessionid value."])
        field = ui.input(placeholder="Paste sessionid…", password=True,
                         password_toggle_button=True).props("outlined dark color=accent").classes("w-full")
        with field.add_slot("prepend"):
            ui.icon("key", size="18px")

        async def connect():
            cookies = analytics.parse_cookie_string(field.value)
            if not cookies.get("sessionid"):
                ui.notify("Paste the sessionid value or the whole Cookie header first.", type="warning")
                return
            connect_btn.props("loading")
            try:
                status, msg = await run.io_bound(service.connect_instagram, cookies, "sessionid")
            except Exception as e:
                status, msg = "error", str(e)
            connect_btn.props(remove="loading")
            ui.notify(msg, type={"ok": "positive", "warning": "warning"}.get(status, "negative"), multi_line=True)
            if status != "error":
                field.set_value("")
                if on_done:
                    on_done()
                self.refresh()

        upload = ui.upload(auto_upload=True, on_upload=self.session_file_uploaded).classes("hidden")
        with ui.row().classes("w-full items-center gap-2.5 no-wrap"):
            connect_btn = btn("Connect", "check", "secondary", connect).classes("flex-1")
            btn("Session file", "upload_file", "ghost", lambda: upload.run_method("pickFiles"))

    # ------------------------------------------------------------------ browser login window
    def login_controls(self, target: str):
        login = service.LOGIN
        running = bool(login and login.active and login.target == target)
        with ui.row().classes("w-full gap-2.5 no-wrap"):
            open_btn = btn("Open login window", "open_in_new", "primary", lambda: self.open_login(target)).classes(
                "flex-1")
            done_btn = btn("I'm signed in", "check", "secondary", self.finish_login)
            open_btn.set_enabled(not running)
            done_btn.set_enabled(running)
        if running:
            self.login_status = ui.label(self.login_text(login)).classes("text-[13px] text-[#a6b7c0]")

    @staticmethod
    def login_text(login) -> str:
        if login.status == "starting":
            return "Opening the browser…"
        if login.target == "both" and not login.instagram_seen:
            return "Waiting for you to log in to Instagram in the browser window…"
        if not login.threads_seen:
            return "Instagram ✓ · now finish on Threads (click \"Continue as …\" if it asks)…" \
                if login.target == "both" else "Waiting for you to log in to Threads in the browser window…"
        return "Signed in ✓ · saving the sessions…"

    def open_login(self, target: str):
        try:
            service.start_browser_login(target)
        except RuntimeError as e:
            ui.notify(str(e), type="warning")
            return
        ui.notify("A browser window is opening. Log in there.", type="info")
        self.content.refresh()

    def finish_login(self):
        if service.LOGIN and service.LOGIN.active:
            service.LOGIN.finish()

    def watch_login(self):
        login = service.LOGIN
        if not login:
            return
        if login.active:
            if self.login_status is not None and not self.login_status.is_deleted:
                self.login_status.set_text(self.login_text(login))
            return
        if not getattr(login, "_reported", False):
            login._reported = True
            ok = login.status == "done" and "error" not in login.result.values()
            ui.notify(login.message or "Login window closed.", type="positive" if ok else "warning", multi_line=True)
            self.login_status = None
            self.refresh()

    # ------------------------------------------------------------------ connected
    def instagram_card(self):
        ig = self.auth["instagram"]
        with self.card():
            with ui.row().classes("w-full items-center gap-3.5 no-wrap"):
                platform_tag("instagram")
                with ui.column().classes("flex-1 gap-0"):
                    ui.label("Instagram").classes("text-[22px] font-semibold")
                    ui.label(IG_METHODS.get(ig.get("method"), "Signed in") if ig["logged_in"]
                             else "Needed to get all comments").classes(
                        "text-[13px] text-[#aaa7ae]")
                if not ig["logged_in"]:
                    badge("Not connected", "negative")
                elif ig.get("confirmed") is False:
                    badge("Unconfirmed", "warning")
                else:
                    badge("Connected", "positive")
            if ig["logged_in"]:
                self.account_box(f"@{ig['username']}" if ig.get("username") else "Unknown account",
                                 {"browser": "signed in via browser with Threads", "sessionid": "signed in with sessionid",
                                  "file": "loaded from a session file"}.get(ig.get("method"), "saved login"))
                upload = ui.upload(auto_upload=True, on_upload=self.session_file_uploaded).classes("hidden")
                with ui.row().classes("gap-2.5"):
                    btn("Use sessionid", "key", "secondary", self.sessionid_dialog)
                    btn("Load session file", "upload_file", "ghost", lambda: upload.run_method("pickFiles"))
                btn("Sign out", "logout", "ghost", self.sign_out_instagram).classes("self-start")
            else:
                ui.label("Sign in with the browser or paste a sessionid.").classes(
                    "text-[13px] text-[#aaa7ae]")
                self.login_controls("both")
                btn("Use sessionid", "key", "secondary", self.sessionid_dialog).classes("self-start")

    def threads_card(self):
        th = self.auth["threads"]
        with self.card():
            with ui.row().classes("w-full items-center gap-3.5 no-wrap"):
                platform_tag("threads")
                with ui.column().classes("flex-1 gap-0"):
                    ui.label("Threads").classes("text-[22px] font-semibold")
                    ui.label("Signed in" if th["logged_in"]
                             else "Needed to get all posts and replies").classes(
                        "text-[13px] text-[#aaa7ae]")
                badge("Connected" if th["logged_in"] else "Not connected", "positive" if th["logged_in"] else "negative")
            if th["logged_in"]:
                ig_name = self.auth["instagram"].get("username")
                self.account_box(f"@{ig_name}" if ig_name and th.get("via") == "browser" else "Signed in",
                                 "signed in via Instagram in the browser" if th.get("via") == "browser"
                                 else "saved login")
                login = service.LOGIN
                if login and login.active and login.target == "threads":
                    self.login_controls("threads")
                else:
                    btn("Sign in again", "refresh", "secondary", lambda: self.open_login("threads")).classes(
                        "self-start")
                btn("Sign out", "logout", "ghost", self.sign_out_threads).classes("self-start")
            else:
                ui.label("Log in with your Instagram account.").classes(
                    "text-[13px] text-[#aaa7ae]")
                self.login_controls("threads")

    def account_box(self, name: str, sub: str):
        with ui.row().classes("w-full items-center gap-3 px-4 py-3.5 bg-[#332d3b] no-wrap"):
            with ui.column().classes("flex-1 gap-0"):
                ui.label(name).classes("text-lg font-medium")
                ui.label(sub).classes("text-[13px] text-[#aaa7ae]")
            ui.icon("check", size="18px")

    # ------------------------------------------------------------------ actions
    def sessionid_dialog(self):
        with ui.dialog() as dialog, ui.card().classes("bg-[#28232e] gap-4 p-6 w-[560px] max-w-[560px]"):
            ui.label("Use a sessionid").classes("text-[22px] font-semibold")
            self.sessionid_form(on_done=dialog.close)
            btn("Cancel", None, "ghost", dialog.close).classes("self-end")
        dialog.open()

    async def session_file_uploaded(self, e):
        await load_session_file(e)
        self.refresh()

    async def sign_out_instagram(self):
        if await sign_out_instagram():
            self.refresh()

    async def sign_out_threads(self):
        if await sign_out_threads():
            self.refresh()
